"""ui/wizards/reset_wizard.py — мастер перезапуска подключения диска (W3.3).

5 шагов по flows/f_reset_1,2,4.png:
1. Что случилось + лестница «от мягкого к сильному» и чем рискуете.
2. Проверки безопасности по ПОЛНОМУ набору затрагиваемых устройств:
   не системный / нет копирования и проверок / разделы отключены
   (кнопка «Отключить разделы» → udisksctl unmount -b) / другие диски
   на том же порту или контроллере (consent).
3. Подтверждение.
4. Перезапуск: идём по лестнице core.reset_ladder; перед КАЖДОЙ командой
   перепроверяем manual-режим, занятость и монтирования (preflight);
   после каждой команды проверяем ответ диска (read_smart_via_helper);
   первый успех — стоп. Ответ helper'а «диск подключён/занят» — abort.
5. Итог; если ничего не помогло — «проверьте кабель, питание, другой порт».

USB-диски: лестница пустая, вместо шагов — один экран с советом
переподключить кабель.

Все внешние действия (lsblk, unmount без root, sysfs, busy-статусы,
helper-команды сброса и проверка ответа) приходят через `providers` —
в тестах подменяются.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QCheckBox,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import privileged_helper
from core.disk_device import DiskDevice
from core.i18n import _
from core.mounts import lsblk_mounts
from core.reset_ladder import ResetStep, plan_ladder
from ui.widgets.wizard import GuidedWizard, WizardStep, check_row, risk_box

logger = logging.getLogger(__name__)

_SYSTEM_MPS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
_SYS_BLOCK = Path("/sys/block")
_NVME_CLASS = Path("/sys/class/nvme")

# Ответ helper'а «защитный отказ» — лестницу продолжать нельзя.
_ABORT_ERRORS = {"device_mounted", "device_busy", "system_mount_blocked", "mounted", "busy"}

# Биты smartctl exit_status: bit0 — ошибка разбора, bit1 — устройство не
# открылось (нет ответа). bit2 (команда/checksum) и выше при валидных данных
# устройства — диск ответил.
_SMARTCTL_FATAL_BITS = 0b011


# ---------------------------------------------------------------------------
# default providers (real system)
# ---------------------------------------------------------------------------

def _udisksctl_unmount(part_device: str) -> bool:
    """Отключить раздел без root (udisksctl через polkit)."""
    try:
        proc = subprocess.run(
            ["udisksctl", "unmount", "-b", part_device],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return proc.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _host_of(device_link: Path) -> Optional[str]:
    """hostN из разрешённого /sys/block/<dev>/device, или None."""
    try:
        resolved = device_link.resolve()
    except OSError:
        return None
    for part in (resolved, *resolved.parents):
        if part.name.startswith("host"):
            return part.name
    return None


def _devices_on_host(host: str, sys_block: Path) -> list[str]:
    """Имена блочных устройств, чей sysfs-путь содержит *host*."""
    out: list[str] = []
    try:
        for entry in sys_block.iterdir():
            if _host_of(entry / "device") == host:
                out.append(entry.name)
    except OSError:
        pass
    return sorted(out)


def _affected_devices(
    device: str,
    *,
    sys_block: Path = _SYS_BLOCK,
    nvme_class: Path = _NVME_CLASS,
) -> list[str]:
    """Все /dev-устройства, затрагиваемые сбросом (включая *device*).

    SATA: диски на том же hostN (по /sys/block/*/device).
    NVMe: все namespace контроллера (nvme_reset/FLR затрагивает контроллер
    целиком) — /sys/class/nvme/nvmeN/nvmeN[cC]nM.
    controller:ataN — синтетический путь: резолвим host и берём устройства
    порта; порт мёртв/не резолвится → [] (проверки заблокируют).
    """
    name = Path(device).name
    if device.startswith("controller:"):
        host, _t = DiskDevice(None).resolve_scsi_host_target(device)
        if not host:
            return []
        return [f"/dev/{n}" for n in _devices_on_host(host, sys_block)]
    if name.startswith("nvme"):
        ctrl = re.match(r"(nvme\d+)", name)
        if ctrl is None:
            return [device]
        ns_re = re.compile(rf"{ctrl.group(1)}(?:c\d+)?n\d+")
        try:
            ns = sorted(
                ch.name
                for ch in (nvme_class / ctrl.group(1)).iterdir()
                if ns_re.fullmatch(ch.name)
            )
        except OSError:
            ns = []
        return [f"/dev/{n}" for n in ns] or [device]
    host = _host_of(sys_block / name / "device")
    if not host:
        return [device]
    return [f"/dev/{n}" for n in _devices_on_host(host, sys_block)] or [device]


def _scan_busy() -> Optional[bool]:
    """True — проверка поверхности идёт, False — нет, None — проверить не удалось.

    Используется ТОЛЬКО surface-scan-status: он не удаляет живую сессию.
    recovery-status вызывать нельзя — при первом чтении он забирает
    записанный exit_code завершённой сессии (RecoveryWorker его потеряет).
    Занятость копированием — через провайдер recovery_busy.
    """
    try:
        st = privileged_helper.surface_scan_status_via_helper()
    except Exception as exc:
        logger.debug("surface-scan busy-check failed: %s", exc)
        return None
    if not isinstance(st, dict) or st.get("error"):
        return None
    return True if st.get("running") else False


_FLAG_ASK = object()  # флаг не знает — идём спрашивать helper


def _recovery_flag(recovery_active: Optional[Callable]):
    """Локальный флаг «сессия восстановления открыта» (SafeCopyView →
    MainWindow) → (state, epoch).

    state: True — занято | None — флаг не прочитался (неизвестно) |
    _FLAG_ASK — флаг не знает, спрашиваем helper (флаг может врать после
    ошибки опроса worker'а и пуст после перезапуска GUI при живом фоновом
    процессе).

    Контракт провайдера: callable → bool либо (bool, epoch:int). Epoch
    инкрементируется писателем при каждой смене флага — TTL-кэш
    инвалидируется по расхождению epoch, а не по следующему опросу.
    """
    try:
        res = recovery_active() if recovery_active is not None else False
    except Exception as exc:
        logger.debug("recovery_active flag failed: %s", exc)
        return None, None
    epoch = None
    if isinstance(res, tuple) and len(res) == 2:
        res, epoch = res
    return (True if res else _FLAG_ASK), epoch


def _recovery_helper_check() -> tuple[Optional[bool], Optional[str]]:
    """helper-команда recovery-process-check → (True|False|None, note).

    Read-only, НЕ потребляет записанный exit_code (recovery-status
    вызывать нельзя). confirmed=False («процесс умер, не записав
    exit_code») → None: recovery-инструмент мог остаться сиротой
    с открытым destination. note — машинная причина «неизвестно»:
    "unconfirmed"|"corrupt_session" — сессия без подтверждённого конца;
    "check_failed" — сам опрос не прошёл (timeout/error).
    """
    try:
        st = privileged_helper.recovery_process_check_via_helper()
    except Exception as exc:
        logger.debug("recovery-process-check failed: %s", exc)
        return None, "check_failed"
    if not isinstance(st, dict) or st.get("error") or not st.get("ok"):
        return None, "check_failed"
    if st.get("running"):
        return True, None
    if st.get("confirmed"):
        return False, None
    return None, st.get("note") or "unconfirmed"


def _recovery_busy(recovery_active: Optional[Callable[[], bool]]
                   ) -> Optional[bool]:
    """True — копирование/сессия заняты, False — нет, None — не подтвердить.

    Без кэша — для разовых проверок и тестов; провайдер мастера берётся
    через _make_recovery_busy (TTL-кэш).
    """
    flag, _epoch = _recovery_flag(recovery_active)
    if flag is not _FLAG_ASK:
        return flag
    val, _note = _recovery_helper_check()
    return val


_RECOVERY_BUSY_TTL_S = 1.5


def _make_recovery_busy(recovery_active: Optional[Callable[[], bool]]
                        ) -> Callable[[], Optional[bool]]:
    """Провайдер recovery_busy с TTL-кэшем 1.5с на подтверждённый ответ
    helper'а: preflight лестницы дёргается перед каждой командой, без кэша
    это лишний pkexec-вызов на шаг. Локальный флаг проверяется каждый раз —
    кэш не должен маскировать свежеоткрытую сессию. None не кэшируется.

    Кэш — (ts, val, epoch): принимается только при совпадении epoch —
    инвалидация на стороне писателя ловит и изменения флага, прошедшие
    между опросами (ASK→True→ASK). Плюс prev_flag — для провайдеров без
    epoch (bool-контракт) ловим изменения, видимые на момент опроса.
    busy.last_note — причина последнего «неизвестно» для текста строки
    проверок."""
    # Одно присваивание кортежа — кэш читают GUI- и probe-потоки без гонок.
    cache: dict = {}
    prev_flag = _FLAG_ASK

    def busy() -> Optional[bool]:
        nonlocal prev_flag
        busy.last_note = None
        flag, epoch = _recovery_flag(recovery_active)
        if flag is not prev_flag:
            cache.pop("pair", None)
            prev_flag = flag
        if flag is not _FLAG_ASK:
            return flag
        now = time.monotonic()
        pair = cache.get("pair")
        if (pair is not None
                and now - pair[0] < _RECOVERY_BUSY_TTL_S
                and pair[2] == epoch):
            return pair[1]
        val, note = _recovery_helper_check()
        busy.last_note = note
        if val is not None:
            cache["pair"] = (now, val, epoch)
        return val

    busy.last_note = None
    return busy


def _badblocks_busy() -> Optional[bool]:
    """True — badblocks -n идёт, False — нет, None — проверить не удалось.

    badblocks-status read-only (статус-файл), легковесен и не ест
    состояние — опрашивать перед каждой командой сброса безопасно.
    Занятость ремапа/refresh отдельно не опрашивается: их держит тот же
    device-op flock, который reset-команда возьмёт на стороне helper'а
    и откажет с device_busy — последний рубеж там, не здесь.
    """
    try:
        st = privileged_helper.badblocks_status_via_helper()
    except Exception as exc:
        logger.debug("badblocks busy-check failed: %s", exc)
        return None
    if not isinstance(st, dict) or st.get("error"):
        return None
    return True if st.get("running") else False


def _combine_busy(p: dict) -> Optional[bool]:
    """Общая занятость: True | False | None(не удалось проверить)."""
    try:
        rb = p["recovery_busy"]()
    except Exception as exc:
        logger.debug("recovery busy-check failed: %s", exc)
        return None
    if rb is not False:
        return rb  # True — занят | None — неизвестно, остальные не спрашиваем
    sb = p["scan_busy"]()
    if sb is not False:
        return sb
    # Провайдер может отсутствовать в инъекциях — тогда считаем «не занят»
    # (последний рубеж всё равно device-op flock на стороне helper'а).
    bb = p.get("badblocks_busy")
    return bb() if callable(bb) else False


def _smart_responded(res: Any) -> bool:
    """«Диск ответил» по результату read_smart_via_helper.

    Helper возвращает распарсенный smartctl JSON даже при ошибке открытия
    устройства (exit_status bit1) — верхнеуровнего error при этом нет.
    «Ответил» = нет фатальных битов exit_status + есть данные устройства.
    """
    if not isinstance(res, dict) or res.get("error"):
        return False
    smartctl = res.get("smartctl") or {}
    try:
        exit_status = int(smartctl.get("exit_status") or 0)
    except (TypeError, ValueError):
        return False
    if exit_status & _SMARTCTL_FATAL_BITS:
        return False
    return bool(
        res.get("model_name")
        or res.get("model_family")
        or res.get("serial_number")
        or (res.get("device") or {}).get("name")
        or res.get("smart_status") is not None
        or res.get("ata_smart_attributes")
        or res.get("nvme_smart_health_information_log")
    )


def _disk_responds(device: str) -> bool:
    """Диск отвечает, если helper отдал валидный SMART без ошибок открытия."""
    return _smart_responded(privileged_helper.read_smart_via_helper(device, 10))


def _default_providers(device: str, op_mode_mgr=None,
                       manual_required: bool = True,
                       recovery_active: Optional[Callable[[], bool]] = None
                       ) -> dict[str, Callable]:
    dev = DiskDevice(None)

    def run_reset(key: str) -> dict:
        if key == "sg_reset":
            return privileged_helper.sg_reset_via_helper(device)
        if key == "nvme_reset":
            return privileged_helper.nvme_reset_via_helper(device)
        if key == "pcie_flr":
            bdf = dev.resolve_pci_bdf(device)
            if not bdf:
                return {"error": "pci_bdf_not_found", "device": device}
            return privileged_helper.pcie_flr_via_helper(bdf)
        if key in ("ata_host_reset", "sata_soft_plug"):
            host, target = dev.resolve_scsi_host_target(device)
            if not host:
                return {"error": "host_not_found", "device": device}
            if key == "ata_host_reset":
                return privileged_helper.ata_host_reset_via_helper(host)
            return privileged_helper.sata_soft_plug_via_helper(host, target)
        return {"error": f"unknown_step:{key}"}

    p = {
        "affected_devices": lambda: _affected_devices(device),
        "list_mounts": lsblk_mounts,
        "unmount": _udisksctl_unmount,
        "is_system_disk": lambda mounts: any(
            m.get("mountpoint") in _SYSTEM_MPS for m in mounts
        ),
        "scan_busy": _scan_busy,
        "badblocks_busy": _badblocks_busy,
        # «сессия восстановления открыта»: локальный флаг + read-only
        # liveness helper с TTL-кэшем (recovery-status не вызываем —
        # он потребляет exit_code).
        "recovery_busy": _make_recovery_busy(recovery_active),
        # причина последнего «неизвестно» у recovery_busy — для текста
        # строки проверок (unconfirmed/corrupt_session vs check_failed).
        "busy_note": lambda: getattr(p["recovery_busy"], "last_note", None),
        "run_reset": run_reset,
        "disk_responds": lambda: _disk_responds(device),
        # Без OpModeManager — как Auto: аппаратный сброс заблокирован.
        # manual_mode_only=False в конфиге отключает гейт (паттерн SafeCopyView).
        "manual_ok": lambda: (
            not manual_required
            or bool(op_mode_mgr is not None and op_mode_mgr.is_manual())
        ),
    }
    # Три состояния: True занят / False свободен / None — проверить не удалось.
    p["disk_busy"] = lambda: _combine_busy(p)
    return p


def _make_preflight(p: dict) -> Callable[[], dict]:
    """Перепроверка перед каждой командой лестницы → {ok, reason}.

    Собирается ПОСЛЕ мержа providers — использует их же (инъекции в тестах
    работают). reason: manual_required | device_busy | mounts_unknown |
    system_mount_blocked | device_mounted.
    """
    def preflight() -> dict:
        if not p["manual_ok"]():
            return {"ok": False, "reason": "manual_required"}
        busy = p["disk_busy"]()
        if busy is None:
            return {"ok": False, "reason": "busy_unknown"}
        if busy:
            return {"ok": False, "reason": "device_busy"}
        for dev in p["affected_devices"]():
            mounts = p["list_mounts"](dev)
            if mounts is None:
                return {"ok": False, "reason": "mounts_unknown"}
            if p["is_system_disk"](mounts):
                return {"ok": False, "reason": "system_mount_blocked"}
            if mounts:
                return {"ok": False, "reason": "device_mounted"}
        return {"ok": True}
    return preflight


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------

class _IntroStep(WizardStep):
    title = _("Что случилось")

    def __init__(self, ladder: list[ResetStep], model: str,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        if model:
            disk = QLabel(_("Диск: {m}").format(m=model))
            disk.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            lay.addWidget(disk)
        head = QLabel(_("Что случилось"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        text = QLabel(
            _(
                "Диск перестал отвечать или пропадает: запросы к нему "
                "остаются без ответа. Часто помогает перезапуск подключения — "
                "как вынуть и вставить кабель, только без перезагрузки."
            )
        )
        text.setWordWrap(True)
        lay.addWidget(text)
        sub = QLabel(
            _("Что попробуем — от мягкого к сильному, остановимся на первом, "
              "который поможет")
        )
        sub.setWordWrap(True)
        lay.addWidget(sub)
        for i, step in enumerate(ladder, 1):
            name = QLabel(f"{i}. {step.title}")
            name.setStyleSheet("font-weight: 600;")
            lay.addWidget(name)
            risk = QLabel(step.risk)
            risk.setWordWrap(True)
            risk.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            lay.addWidget(risk)
        lay.addWidget(
            risk_box(
                _("Чем рискуете"),
                [
                    _(
                        "Данные, которые программы не успели записать на этот "
                        "диск, пропадут. Закройте файлы с него."
                    ),
                    _(
                        "Если причина в кабеле или питании, сброс поможет "
                        "ненадолго. Проверьте кабель."
                    ),
                ],
                tone="warn",
            )
        )
        lay.addStretch(1)


class _ChecksStep(WizardStep):
    title = _("Проверки")

    probe_done = pyqtSignal(object)

    def __init__(self, device: str, providers: dict,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._device = device
        self._p = providers
        self._affected: list[str] = []
        self._others: list[str] = []
        self._mounts_ok = False
        self._system_ok = False
        self._checked = False          # probe завершён хотя бы раз
        self._probe_running = False
        self._probe_thread: Optional[threading.Thread] = None
        # None — занятость проверить не удалось (блокирует, как и True)
        self._busy: Optional[bool] = None
        # причина «неизвестно» от провайдера — разные тексты строки
        self._busy_note: Optional[str] = None
        self._mounts: list[dict[str, str]] = []
        self._system_mounts: list[dict[str, str]] = []
        self._user_mounts: list[dict[str, str]] = []

        lay = QVBoxLayout(self)
        head = QLabel(_("Проверки безопасности"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)

        self._rows_host = QWidget()
        self._rows = QVBoxLayout(self._rows_host)
        self._rows.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._rows_host)

        self.consent_port = QCheckBox(
            _("Продолжить: я понимаю, что диски на этом порту тоже перезапустятся")
        )
        self.consent_port.toggled.connect(lambda _v: self.changed.emit())
        lay.addWidget(self.consent_port)

        self.hint = QLabel(
            _(
                "Системный диск перезапускать нельзя: компьютер зависнет. "
                "Если завис именно системный диск, нужна перезагрузка."
            )
        )
        self.hint.setWordWrap(True)
        self.hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(self.hint)
        lay.addStretch(1)

        self.unmount_button: Optional[QPushButton] = None
        self.probe_done.connect(self._apply_probe)

    # -- probe (в фоне: helper-вызовы до ~25 с не блокируют «Отмену») ------
    def refresh(self) -> None:
        if self._probe_running:
            return  # не плодим параллельные проверки
        self._probe_running = True
        self._checked = False
        self._rebuild_rows()
        self.changed.emit()
        self._probe_thread = threading.Thread(target=self._probe, daemon=True)
        self._probe_thread.start()

    def _probe(self) -> None:
        """Сбор данных провайдеров. Синхронно вызываемая в тестах."""
        affected: list[str] = []
        mounts: list[dict[str, str]] = []
        mounts_ok = False
        busy: Optional[bool] = None
        busy_note: Optional[str] = None
        try:
            affected = list(self._p["affected_devices"]())
            mounts_ok = bool(affected)
            for dev in affected:
                res = self._p["list_mounts"](dev)
                if res is None:
                    mounts_ok = False
                else:
                    mounts.extend(res)
            busy = self._p["disk_busy"]()
            if busy is None:
                busy_note = self._p.get("busy_note", lambda: None)()
        except Exception as exc:
            logger.warning("reset-wizard safety probe failed: %s", exc)
            mounts_ok = False
            busy = None
            busy_note = None
        system_mounts = [
            m for m in mounts if self._p["is_system_disk"]([m])]
        user_mounts = [m for m in mounts if m not in system_mounts]
        try:
            self.probe_done.emit({
                "affected": affected,
                "mounts": mounts,
                "system_mounts": system_mounts,
                "user_mounts": user_mounts,
                "mounts_ok": mounts_ok,
                "busy": busy,
                "busy_note": busy_note,
            })
        except RuntimeError:
            pass  # мастер закрыт во время probe — шаг уже удалён

    def _apply_probe(self, res: dict) -> None:
        self._affected = list(res["affected"])
        dev_name = Path(self._device).name
        self._others = [d for d in self._affected if Path(d).name != dev_name]
        self._mounts = res["mounts"]
        self._system_mounts = res["system_mounts"]
        self._user_mounts = res["user_mounts"]
        self._mounts_ok = res["mounts_ok"]
        self._system_ok = self._mounts_ok and not self._system_mounts
        self._busy = res["busy"]
        self._busy_note = res.get("busy_note")
        self._checked = True
        self._probe_running = False
        self._rebuild_rows()
        self.changed.emit()

    def _rebuild_rows(self) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()

        if self._probe_running or not self._checked:
            self._rows.addLayout(
                check_row("pending", _("Идёт проверка устройств…")))
            return

        if not self._mounts_ok:
            self._rows.addLayout(
                check_row("fail", _("Не удалось проверить устройства и их "
                                    "подключение — дальше нельзя"))
            )
        elif self._system_mounts:
            names = ", ".join(
                f"«{m.get('mountpoint') or m.get('device')}»"
                for m in self._system_mounts
            )
            self._rows.addLayout(
                check_row("fail", _("На затрагиваемых устройствах есть системные "
                                    "разделы: {names} — перезапускать нельзя")
                          .format(names=names))
            )
        else:
            self._rows.addLayout(
                check_row("ok", _("Системных разделов на затрагиваемых "
                                  "устройствах нет"))
            )
        if self._busy is True:
            self._rows.addLayout(
                check_row("fail", _("Идёт копирование или проверка — "
                                    "дождитесь конца")))
        elif self._busy is None:
            if self._busy_note in ("unconfirmed", "corrupt_session"):
                self._rows.addLayout(
                    check_row("fail", _(
                        "Не удалось проверить, идут ли сейчас работы на "
                        "диске — дальше нельзя. Сессия восстановления данных "
                        "осталась без подтверждённого завершения — завершите "
                        "или закройте её в разделе «Восстановление данных»; "
                        "если такой сессии там нет — очистить её может только "
                        "администратор, затем повторите проверку")))
            else:
                self._rows.addLayout(
                    check_row("fail", _(
                        "Не удалось проверить, идут ли сейчас работы на "
                        "диске — повторите проверку позже")))
        else:
            self._rows.addLayout(
                check_row("ok", _("Копирование и проверки на этом диске не идут")))
        if not self._mounts_ok:
            pass  # строка про разделы уже выведена выше как fail
        elif self._user_mounts:
            names = ", ".join(
                f"«{m.get('mountpoint') or m.get('device')}»"
                for m in self._user_mounts
            )
            # Системные монты в список отключения НЕ входят; при их наличии
            # кнопки нет — гейт всё равно закрыт.
            if self._system_mounts:
                self.unmount_button = None
                self._rows.addLayout(
                    check_row("warn", _("Разделы подключены: {names}")
                              .format(names=names)))
            else:
                self.unmount_button = QPushButton(_("Отключить разделы"))
                self.unmount_button.clicked.connect(self._unmount_all)
                self._rows.addLayout(
                    check_row(
                        "warn",
                        _("Разделы подключены: {names}").format(names=names),
                        action=self.unmount_button,
                    )
                )
        else:
            self.unmount_button = None
            self._rows.addLayout(check_row("ok", _("Разделы отключены")))

        if self._others:
            names = ", ".join(Path(d).name for d in self._others)
            self._rows.addLayout(
                check_row(
                    "warn",
                    _("Затрагиваются и другие диски: {names} — перезапуск "
                      "распространится и на них").format(names=names),
                )
            )
        else:
            self._rows.addLayout(
                check_row("ok", _("Других дисков сброс не затронет"))
            )
        self.consent_port.setVisible(bool(self._others))

    def _unmount_all(self) -> None:
        if self.unmount_button is not None:
            # Отмонтирование — синхронные вызовы udisksctl: показать
            # «работаю» и заодно закрыть повторные клики на время цикла.
            self.unmount_button.setEnabled(False)
            self.unmount_button.setText(_("Отключаю разделы…"))
            self.unmount_button.repaint()
        for m in self._mounts:
            if self._p["is_system_disk"]([m]):
                continue  # системные разделы не отключаем никогда
            dev = m.get("device")
            if dev:
                self._p["unmount"](dev)
        self.refresh()

    # -- gate ----------------------------------------------------------
    def on_enter(self) -> None:
        self.refresh()

    def can_continue(self) -> bool:
        return (
            self._checked
            and not self._probe_running
            and self._mounts_ok
            and self._system_ok
            and self._busy is False
            and not self._user_mounts
            and not self._system_mounts
            and (not self._others or self.consent_port.isChecked())
        )


class _ConfirmStep(WizardStep):
    title = _("Подтверждение")
    next_text = _("Начать перезапуск")

    def __init__(self, ladder: list[ResetStep],
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        head = QLabel(_("Что будет сделано"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        lines = "\n".join(
            _("{n}. {t} — {r}").format(n=i, t=s.title, r=s.risk)
            for i, s in enumerate(ladder, 1)
        )
        lab = QLabel(lines)
        lab.setWordWrap(True)
        lay.addWidget(lab)
        note = QLabel(_("Потребуется пароль администратора."))
        note.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(note)
        self.consent_box = QCheckBox(
            _("Я закрыл файлы с этого диска и понимаю риски")
        )
        self.consent_box.toggled.connect(lambda _v: self.changed.emit())
        lay.addWidget(self.consent_box)
        lay.addStretch(1)

    def can_continue(self) -> bool:
        return self.consent_box.isChecked()


class _RunStep(WizardStep):
    title = _("Перезапуск")
    next_text = _("Остановить")

    steps_updated = pyqtSignal()
    progress_value = pyqtSignal(int)

    def __init__(self, ladder: list[ResetStep], providers: dict,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._ladder = ladder
        self._p = providers
        self._stop = threading.Event()
        self._results: list[dict] = []
        self._answered = False
        self._abort_reason: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._statuses: list[str] = ["pending"] * len(ladder)

        lay = QVBoxLayout(self)
        self._rows_host = QWidget()
        self._rows = QVBoxLayout(self._rows_host)
        self._rows.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._rows_host)
        self.progress = QProgressBar()
        self.progress.setRange(0, max(1, len(ladder)))
        lay.addWidget(self.progress)
        note = QLabel(
            _(
                "Не отсоединяйте диск. Если после всех шагов диск не ответит — "
                "покажем, что проверить: кабель, питание, другой порт."
            )
        )
        note.setWordWrap(True)
        note.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(note)
        lay.addStretch(1)
        self.steps_updated.connect(self._rebuild_rows)
        self.progress_value.connect(self.progress.setValue)
        self._rebuild_rows()

    # -- состояние -------------------------------------------------------
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request_stop(self) -> None:
        self._stop.set()

    # -- UI -------------------------------------------------------------
    def _rebuild_rows(self) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()
            elif item.widget():
                item.widget().deleteLater()
        for i, step in enumerate(self._ladder):
            status = self._statuses[i]
            text = f"{i + 1}. {step.title}"
            if status == "running":
                text += _(" — выполняется, ждём ответа диска…")
                state = "warn"
            elif status == "done_fail":
                text += _(" — выполнен, диск не ответил")
                state = "ok"
            elif status == "done_ok":
                text += _(" — выполнен, диск ответил")
                state = "ok"
            elif status == "blocked":
                text += _(" — остановлено проверками безопасности")
                state = "fail"
            elif status == "error":
                text += _(" — не выполнен")
                state = "fail"
            else:
                state = "pending"
            self._rows.addLayout(check_row(state, text))

    # -- lifecycle -------------------------------------------------------
    def on_enter(self) -> None:
        if self.is_running():
            return  # уже идёт — не плодим параллельные сбросы
        if self._started:
            # One-shot: возврат «Назад» с итога не рестартует лестницу
            # сбросов — повтор только через новый мастер.
            return
        self._started = True
        self._stop.clear()
        self._results = []
        self._answered = False
        self._abort_reason = None
        self._statuses = ["pending"] * len(self._ladder)
        self._rebuild_rows()
        self.progress.setValue(0)
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()
        self.changed.emit()  # обновить «Назад»/«Далее» по новому состоянию

    def can_continue(self) -> bool:
        # «Остановить» должна быть доступна во время работы.
        return True

    def can_go_back(self) -> bool:
        # «Назад» во время работы заблокирован — иначе на re-enter
        # появился бы второй поток.
        return not self.is_running()

    def on_next(self) -> bool:
        self._stop.set()
        return False  # не переходим дальше — это стоп-кнопка

    # -- worker ----------------------------------------------------------
    def _work(self) -> None:
        for i, step in enumerate(self._ladder):
            if self._stop.is_set():
                break
            self._statuses[i] = "running"
            self.steps_updated.emit()
            # Условия из шага «Проверки» могли устареть — перепроверяем
            # непосредственно перед каждой командой.
            pf = self._p["preflight"]()
            if self._stop.is_set():
                break  # отмена во время preflight — команду не выполняем
            if not pf.get("ok"):
                self._statuses[i] = "blocked"
                self._abort_reason = str(pf.get("reason") or "preflight_failed")
                self.steps_updated.emit()
                break
            res = self._p["run_reset"](step.key)
            self._results.append({"step": step.key, "result": res})
            err = res.get("error") if isinstance(res, dict) else None
            if self._stop.is_set():
                # команда выполнена, но SMART-проверку после отмены не делаем
                self._statuses[i] = "done_fail" if err is None else "error"
                self.steps_updated.emit()
                break
            if err in _ABORT_ERRORS:
                # защитный отказ helper'а — продолжать лестницу нельзя
                self._statuses[i] = "blocked"
                self._abort_reason = str(err)
                self.steps_updated.emit()
                break
            if self._p["disk_responds"]():
                self._answered = True
                self._statuses[i] = "done_ok"
                self.steps_updated.emit()
                break
            self._statuses[i] = "done_fail" if err is None else "error"
            self.steps_updated.emit()
            self.progress_value.emit(i + 1)
        wiz = self._wizard
        if wiz is not None:
            # перейти к итогу из UI-потока через сигнал
            try:
                wiz.run_finished.emit()
            except AttributeError:
                pass


class _ResultStep(WizardStep):
    title = _("Итог")

    _ABORT_TEXT = {
        "manual_required": _("Перезапуск остановлен: нужен ручной режим работы программы."),
        "device_busy": _("Перезапуск остановлен: на диске началась другая работа "
                         "(копирование или проверка)."),
        "busy_unknown": _("Перезапуск остановлен: не удалось проверить, идут ли "
                          "сейчас работы на диске."),
        "device_mounted": _("Перезапуск остановлен: появились подключённые разделы."),
        "system_mount_blocked": _("Перезапуск остановлен: обнаружен системный раздел."),
        "mounts_unknown": _("Перезапуск остановлен: не удалось повторно проверить "
                            "подключение разделов."),
    }

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.head = QLabel()
        self.head.setStyleSheet("font-weight: 700; font-size: 15px;")
        lay.addWidget(self.head)
        self.body = QLabel()
        self.body.setWordWrap(True)
        lay.addWidget(self.body)
        self._advice_host = QVBoxLayout()
        lay.addLayout(self._advice_host)
        lay.addStretch(1)

    def fill(self, results: list[dict], answered: bool,
             abort_reason: Optional[str] = None) -> None:
        while self._advice_host.count():
            item = self._advice_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        done = sum(1 for r in results if not (r.get("result") or {}).get("error"))
        if answered:
            self.head.setText(_("✓ Готово: диск снова отвечает"))
            self.body.setText(
                _("Перезапуск подключения помог. Если диск пропадает снова — "
                  "проверьте кабель и питание, а данные скопируйте заранее.")
            )
            self._advice_host.addWidget(
                risk_box(
                    _("Что дальше"),
                    [
                        _(
                            "Перезапуск лечит симптом, а не причину. Если диск "
                            "зависает регулярно — проверьте кабель, питание и "
                            "сделайте копию важных данных."
                        )
                    ],
                    tone="warn",
                )
            )
        elif abort_reason:
            self.head.setText(_("Перезапуск не выполнен"))
            self.body.setText(
                self._ABORT_TEXT.get(
                    abort_reason,
                    _("Перезапуск остановлен проверками безопасности."))
            )
            self._advice_host.addWidget(
                risk_box(
                    _("Что делать"),
                    [
                        _("Устраните причину и запустите мастер заново: "
                          "проверки безопасности выполнятся ещё раз."),
                    ],
                    tone="warn",
                )
            )
        else:
            self.head.setText(_("Диск так и не ответил"))
            self.body.setText(
                _("Выполнено шагов: {n}. Программный перезапуск не помог — "
                  "проблема, скорее всего, в подключении.").format(n=done)
            )
            self._advice_host.addWidget(
                risk_box(
                    _("Что проверить"),
                    [
                        _("Проверьте кабель, питание, другой порт."),
                        _("Попробуйте другой кабель SATA/питания или другой "
                          "порт на материнской плате."),
                        _("Если диск не появляется и в других портах — он, "
                          "скорее всего, неисправен."),
                    ],
                    tone="danger",
                )
            )


class _UsbAdviceStep(WizardStep):
    """Единственный экран для USB-диска: программной лестницы нет."""

    title = _("Совет")

    def __init__(self, model: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        if model:
            disk = QLabel(_("Диск: {m}").format(m=model))
            disk.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            lay.addWidget(disk)
        head = QLabel(_("Диск подключён по USB"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        text = QLabel(
            _(
                "Через USB-адаптер команды перезапуска до диска не доходят — "
                "программного способа нет. Переподключите кабель: отсоедините "
                "диск, подождите 10 секунд и подключите снова."
            )
        )
        text.setWordWrap(True)
        lay.addWidget(text)
        lay.addWidget(
            risk_box(
                _("Если не помогло"),
                [
                    _("Попробуйте другой порт USB и другой кабель."),
                    _("Подключите диск напрямую к SATA — тогда перезапуск "
                      "можно будет сделать из программы."),
                ],
                tone="info",
            )
        )
        lay.addStretch(1)


# ---------------------------------------------------------------------------
# wizard
# ---------------------------------------------------------------------------

class ResetWizard(GuidedWizard):
    """Мастер перезапуска подключения. Для USB — один совет-экран.

    op_mode_mgr: core.op_mode.OpModeManager — лестница стартует только
    в ручном режиме (проверяется перед каждой командой). None → как Auto.
    """

    run_finished = pyqtSignal()

    def __init__(
        self,
        device: str,
        *,
        kind: str = "hdd",
        via_usb: bool = False,
        model: str = "",
        providers: Optional[dict[str, Callable]] = None,
        op_mode_mgr=None,
        manual_required: bool = True,
        recovery_active: Optional[Callable[[], bool]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        merged = _default_providers(
            device, op_mode_mgr, manual_required, recovery_active)
        overrides = providers or {}
        merged.update(overrides)
        if "preflight" not in overrides:
            # собирается из уже смёрженных провайдеров — инъекции учитываются
            merged["preflight"] = _make_preflight(merged)
        self._device = device
        self._closing = False
        ladder = plan_ladder(kind, via_usb)

        if not ladder:
            steps: list[WizardStep] = [_UsbAdviceStep(model)]
            run = None
            result = None
        else:
            run = _RunStep(ladder, merged)
            result = _ResultStep()
            steps = [
                _IntroStep(ladder, model),
                _ChecksStep(device, merged),
                _ConfirmStep(ladder),
                run,
                result,
            ]
        super().__init__(_("Перезапуск подключения диска"), steps, parent)
        self._run_step = run
        self._result_step = result
        # QTimer после QObject-init. Отложенное закрытие: ждём конца текущей
        # команды лестницы, join'ом UI не блокируем.
        self._close_timer = QTimer(self)
        self._close_timer.setInterval(200)
        self._close_timer.timeout.connect(self._on_close_tick)
        self.run_finished.connect(self._on_run_finished)

    # -- завершение лестницы ----------------------------------------------
    def _on_run_finished(self) -> None:
        if self._closing:
            return  # идёт отложенное закрытие — итог не показываем
        if self._run_step is None or self._result_step is None:
            return
        self._record_run()
        self._result_step.fill(
            self._run_step._results,
            self._run_step._answered,
            self._run_step._abort_reason,
        )
        self.go_to(len(self._steps) - 1)

    def _record_run(self) -> None:
        """Итог лестницы сбросов — в историю действий (kind "hw_reset").

        Не пишем, если ни одна команда не дошла до диска: отмена до
        запуска, preflight-отказ или защитный отказ helper'а на всех
        шагах — действие не выполнялось."""
        run = self._run_step
        results = [
            r for r in (run._results or [])
            if isinstance(r, dict) and isinstance(r.get("result"), dict)
        ]
        executed = [r for r in results if not r["result"].get("error")]
        if not executed:
            return
        # reset_type — именами repair_view ("sg-reset", не "sg_reset").
        steps = [str(r.get("step") or "").replace("_", "-") for r in executed]
        last_res = executed[-1]["result"]
        try:
            returncode = int(last_res.get("returncode") or 0)
        except (TypeError, ValueError):
            returncode = 0
        if run._answered:
            outcome = "passed"
        elif run._stop.is_set():
            outcome = "aborted"
        else:
            outcome = "failed"
        from core.check_recorder import record_check
        record_check(
            self._device, "hw_reset", outcome, {
                "reset_type": ",".join(steps),
                "returncode": returncode,
                "steps": len(run._ladder or []),
                "executed": len(executed),
                "answered": 1 if run._answered else 0,
            })

    # -- закрытие во время работы ------------------------------------------
    def reject(self) -> None:
        """«Отмена»/Esc: останавливаем лестницу и закрываем после текущей команды."""
        run = self._run_step
        if run is not None and run.is_running():
            self._closing = True
            run.request_stop()
            # UI не блокируем join'ом — закроемся таймером, когда поток умрёт
            for btn in (self.cancel_button, self.back_button, self.next_button):
                btn.setEnabled(False)
            self._close_timer.start()
            return
        super().reject()

    def _on_close_tick(self) -> None:
        run = self._run_step
        if run is None or not run.is_running():
            self._close_timer.stop()
            super().reject()
