"""Fallback identity resolution for synthetic controller devices.

Used for controller placeholders like ``controller:ata8`` where a real
``/dev/sdX`` node may be unstable or missing.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
from typing import Optional

from core.privileged_helper import read_smart_via_helper

logger = logging.getLogger(__name__)


def identify_controller_fallback(
    controller_path: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> dict:
    """Try to resolve model/serial for ``controller:ataX`` via fallback probes."""
    log = logger_in or logger
    if not controller_path.startswith("controller:"):
        return {"ok": False, "error": "not_controller_path"}

    port = controller_path.split(":", 1)[1]
    host = _resolve_host_for_ata_port(port)
    if not host:
        return {"ok": False, "error": "host_not_found", "port": port}

    host_num = _host_num(host)
    if host_num is None:
        return {"ok": False, "error": "host_parse_failed", "host": host}

    candidates = _list_block_devices_by_host(host_num)
    if not candidates:
        return {"ok": False, "error": "no_candidates", "host": host}

    for candidate in candidates:
        dev = candidate["device_path"]
        model = candidate.get("model", "")
        serial = candidate.get("serial", "")
        source = "lsblk"

        # Prefer SMART via helper with explicit SAT transport for SATA chains.
        smart = read_smart_via_helper(
            dev,
            timeout=10,
            device_type="sat",
            helper_path=helper_path,
            logger_in=log,
        )
        if isinstance(smart, dict) and "error" not in smart:
            model = (
                str(smart.get("model_name") or smart.get("model_family") or model or "").strip()
            )
            serial = str(smart.get("serial_number") or serial or "").strip()
            source = "smartctl_sat"

        if not model or not serial:
            sg_model, sg_serial = _sg_inq_identity(dev)
            model = model or sg_model
            serial = serial or sg_serial
            if sg_model or sg_serial:
                source = "sg_inq"

        if model or serial:
            return {
                "ok": True,
                "controller_path": controller_path,
                "device_path": dev,
                "model": model,
                "serial": serial,
                "source": source,
            }

    return {"ok": False, "error": "identity_unavailable", "controller_path": controller_path}


def _resolve_host_for_ata_port(port: str) -> Optional[str]:
    try:
        result = subprocess.run(
            ["find", "/sys/devices", "-name", port, "-type", "d"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if result.returncode != 0:
            return None
        for line in result.stdout.strip().splitlines():
            dev_dir = Path(line) / "device"
            if not dev_dir.exists():
                continue
            for child in dev_dir.iterdir():
                if child.name.startswith("host") and child.is_dir():
                    return child.name
    except Exception:
        return None
    return None


def _host_num(host: str) -> Optional[int]:
    m = re.match(r"host(\d+)$", host)
    if not m:
        return None
    return int(m.group(1))


def _list_block_devices_by_host(host_num: int) -> list[dict]:
    try:
        proc = subprocess.run(
            ["lsblk", "-S", "-P", "-o", "NAME,HCTL,TYPE,MODEL,SERIAL"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode != 0:
            return []
        out = []
        for line in (proc.stdout or "").splitlines():
            row = _parse_lsblk_p(line)
            if not row:
                continue
            if row.get("TYPE") and row.get("TYPE") != "disk":
                continue
            hctl = row.get("HCTL", "")
            if not hctl.startswith(f"{host_num}:"):
                continue
            name = row.get("NAME", "").strip()
            if not name:
                continue
            out.append(
                {
                    "device_path": f"/dev/{name}",
                    "model": row.get("MODEL", "").strip(),
                    "serial": row.get("SERIAL", "").strip(),
                }
            )
        return out
    except Exception:
        return []


def _parse_lsblk_p(line: str) -> dict:
    pairs = re.findall(r'([A-Z]+)="([^"]*)"', line)
    return {k: v for k, v in pairs}


def _sg_inq_identity(device_path: str) -> tuple[str, str]:
    try:
        proc = subprocess.run(
            ["sg_inq", device_path],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        txt = proc.stdout or ""
    except Exception:
        return "", ""

    model = ""
    serial = ""
    m_prod = re.search(r"Product identification:\s*(.+)", txt)
    if m_prod:
        model = m_prod.group(1).strip()
    m_ser = re.search(r"Unit serial number:\s*(.+)", txt)
    if m_ser:
        serial = m_ser.group(1).strip()
    return model, serial

