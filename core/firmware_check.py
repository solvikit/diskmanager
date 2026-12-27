"""core/firmware_check.py — проверка обновлений прошивки накопителя через fwupd (LVFS).

Только чтение, без root и без установки: fwupdmgr get-devices / get-remotes /
get-updates --json. Установку прошивки не выполняем намеренно (риск потери диска).
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from core.i18n import _

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

_CRITICAL_URGENCY = {"high", "critical"}


@dataclass
class FirmwareRelease:
    version: str
    urgency: str = ""
    summary: str = ""
    description: str = ""
    issues: List[str] = field(default_factory=list)   # CVE/идентификаторы исправленных проблем
    remote: str = ""

    @property
    def critical(self) -> bool:
        return self.urgency.lower() in _CRITICAL_URGENCY or bool(self.issues)


@dataclass
class FirmwareStatus:
    # no_fwupd | no_device | not_updatable | remote_disabled | no_releases | up_to_date | update_available | error
    state: str
    device_name: str = ""
    vendor: str = ""
    current_version: str = ""
    requires_ac: bool = False
    needs_reboot: bool = False
    releases: List[FirmwareRelease] = field(default_factory=list)
    detail: str = ""


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _fwupd_json(run: Runner, args: List[str], timeout: int = 60) -> Optional[Dict[str, Any]]:
    # rc 2 = «нет обновлений», при этом JSON валиден; другие коды — ошибка
    proc = run(["fwupdmgr", *args, "--json"], capture_output=True, text=True, timeout=timeout, check=False)
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _match_device(devices: List[dict], serial: str, model: str) -> Optional[dict]:
    serial, model = (serial or "").strip().lower(), (model or "").strip().lower()
    for d in devices:
        if serial and str(d.get("Serial", "")).strip().lower() == serial:
            return d
    for d in devices:
        if model and str(d.get("Name", "")).strip().lower() == model:
            return d
    return None


def _parse_release(rel: dict) -> FirmwareRelease:
    issues = rel.get("Issues") or []
    return FirmwareRelease(
        version=str(rel.get("Version", "")),
        urgency=str(rel.get("Urgency", "")),
        summary=_strip_html(rel.get("Summary", "")),
        description=_strip_html(rel.get("Description", "")),
        issues=[str(i) for i in issues] if isinstance(issues, list) else [],
        remote=str(rel.get("RemoteId", "")),
    )


def check_firmware(serial: str, model: str, run: Runner = subprocess.run) -> FirmwareStatus:
    if shutil.which("fwupdmgr") is None and run is subprocess.run:
        return FirmwareStatus("no_fwupd", detail=_("fwupdmgr не установлен (пакет fwupd)"))
    try:
        devs = _fwupd_json(run, ["get-devices"], 30)
        if devs is None:
            return FirmwareStatus("error", detail=_("fwupd не вернул список устройств"))
        dev = _match_device(devs.get("Devices", []), serial, model)
        if dev is None:
            return FirmwareStatus("no_device", detail=_("Диск не поддерживается fwupd/LVFS"))
        flags = dev.get("Flags") or []
        base = dict(device_name=str(dev.get("Name", "")), vendor=str(dev.get("Vendor", "")),
                    current_version=str(dev.get("Version", "")),
                    requires_ac="require-ac" in flags, needs_reboot="needs-reboot" in flags)
        if "updatable" not in flags:
            return FirmwareStatus("not_updatable", **base)
        remotes = (_fwupd_json(run, ["get-remotes"], 30) or {}).get("Remotes", [])
        if not any(r.get("Enabled") and r.get("Id") == "lvfs" for r in remotes):
            return FirmwareStatus("remote_disabled", **base,
                                  detail=_("Источник прошивок LVFS отключён — «обновлений нет» нельзя утверждать"))
        upd = _fwupd_json(run, ["get-updates", str(dev.get("DeviceId", ""))], 60) or {}
        releases: List[FirmwareRelease] = []
        for d in upd.get("Devices", []):
            releases += [_parse_release(r) for r in d.get("Releases", [])]
        if releases:
            return FirmwareStatus("update_available", releases=releases, **base)
        # Пусто: либо стоит последняя прошивка, либо LVFS вообще не знает эту модель.
        known = _fwupd_json(run, ["get-releases", str(dev.get("DeviceId", ""))], 30) or {}
        state = "up_to_date" if known.get("Releases") else "no_releases"
        return FirmwareStatus(state, **base)
    except (OSError, subprocess.SubprocessError) as exc:
        return FirmwareStatus("error", detail=str(exc))
