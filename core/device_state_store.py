"""core/device_state_store.py — Centralised device state store.

Single source of truth for all device data consumed by both the tray and the
window UI.  Workers (SmartMonitor, DeviceListener, TelemetryMonitor,
RecoveryManager) publish into the store; UI components subscribe via Qt signals.

Design rules:
- No GUI code here (no QWidget, no QDialog).
- All mutations happen on the Qt main thread (signals are auto-queued when
  emitted from worker threads).
- Tray and Window never compute status independently — they read from the store.
"""

from __future__ import annotations

import logging
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from PyQt6.QtCore import QObject, pyqtSignal

from core.smart_parser import _has_useful_smart_payload, _smart_confirmed_absent

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

_SYS_BLOCK = Path("/sys/block")


def _kernel_identity(name: str, *, with_serial: bool) -> tuple[str, str, int]:
    """(модель, серийный номер, байты) диска из sysfs; чего нет — пусто."""
    def read(path: Path) -> str:
        try:
            return path.read_text(errors="replace").strip()
        except OSError:
            return ""

    base = _SYS_BLOCK / name
    vendor, model = read(base / "device" / "vendor"), read(base / "device" / "model")
    if vendor and vendor != "ATA" and not model.startswith(vendor):
        model = f"{vendor} {model}".strip()
    size = read(base / "size")
    serial = ""
    if with_serial:
        for parent in (base / "device").resolve().parents:
            if (parent / "idVendor").exists():
                # Картридер: номер принадлежит ему, а не вставленной карте.
                # shortcut: однослотовый узнаём по названию; безымянный пройдёт как флешка
                names = f"{model} {read(parent / 'product')}".lower()
                if (not any(w in names for w in ("reader", "card", "sd/mmc", "mmc"))
                        and len(list(parent.glob("*:*/host*/target*/*/block/*"))) == 1):
                    serial = read(parent / "serial")
                break
    return model, serial, int(size) * 512 if size.isdigit() else 0


@dataclass
class SmartAttributeSnapshot:
    """Single SMART attribute value at a point in time."""
    attr_id: int
    name: str
    value: int          # normalised (0-255)
    worst: int
    threshold: int
    raw: int
    failed: bool = False


@dataclass
class DeviceSnapshot:
    """Complete device state snapshot — immutable once published."""
    path: str                                   # e.g. /dev/sda
    model: str = ""
    serial: str = ""
    firmware: str = ""
    capacity_bytes: int = 0
    device_type: str = ""                       # HDD | SSD | NVMe | Flash | Optical | Unknown
    transport: str = ""                         # SATA | NVMe | USB | Unknown
    health_status: str = "Unknown"              # Good | Caution | Bad | Unknown | Failed | NoSmart (флешка без SMART)
    health_reason: str = ""                     # SmartThresholds metric key driving the status
    from_cache: bool = False                  # restored from on-disk cache, not a live poll
    temperature_c: Optional[float] = None
    power_on_hours: Optional[int] = None
    smart_attributes: List[SmartAttributeSnapshot] = field(default_factory=list)
    smart_enabled: bool = True
    last_updated_ts: float = 0.0                # time.monotonic()
    error_message: str = ""                     # non-empty if last poll failed
    in_hardware_fallback: bool = False
    hardware_fault: Optional[dict] = None       # HardwareFaultReport dict
    error_log: Optional[dict] = None            # журнал ошибок диска (extract_ata_error_log)
    counter_growth: Optional[dict] = None       # счётчик растёт? {"realloc_growing": bool|None}
    volumes: List[dict] = field(default_factory=list)  # core.mounts.disk_volumes
    selftest_log: Optional[list] = None         # журнал самотестов диска (extract_ata_selftest_log)
    media_state: str = ""                       # <diskseq>-<size> sysfs на момент снимка
    media_note: Optional[dict] = None             # пометка о карте: {"kind","text"} (итерация 2г)

    def get_hardware_fault(self) -> Optional[dict]:
        return self.hardware_fault


@dataclass
class FaultEvent:
    """A single hardware fault or SMART degradation event."""
    device_path: str
    timestamp: str          # ISO-8601
    severity: str           # info | warning | critical
    category: str           # smart | io | controller | fallback | recovery
    message: str
    raw_detail: str = ""


# ---------------------------------------------------------------------------
# DeviceStateStore
# ---------------------------------------------------------------------------

class DeviceStateStore(QObject):
    """Central publish/subscribe store for device state.

    Signals (all emitted on the Qt main thread):
      device_added(path)            — new device discovered
      device_removed(path)          — device disappeared
      device_updated(DeviceSnapshot) — snapshot refreshed
      fault_recorded(FaultEvent)    — new fault event
      devices_cleared()             — all devices removed (e.g. on rescan)
    """

    device_added = pyqtSignal(str)                  # device path
    device_removed = pyqtSignal(str)                # device path
    device_updated = pyqtSignal(object)             # DeviceSnapshot
    fault_recorded = pyqtSignal(object)             # FaultEvent
    devices_cleared = pyqtSignal()

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._devices: Dict[str, DeviceSnapshot] = {}
        self._media_notes: Dict[str, dict] = {}
        self._faults: List[FaultEvent] = []
        self._max_faults = 500

    # ------------------------------------------------------------------
    # Read API (safe to call from any thread — returns copies)
    # ------------------------------------------------------------------

    def all_devices(self) -> List[DeviceSnapshot]:
        """Return list of all known device snapshots (sorted by path)."""
        return sorted(self._devices.values(), key=lambda d: d.path)

    def device(self, path: str) -> Optional[DeviceSnapshot]:
        """Return snapshot for *path*, or None if unknown."""
        return self._devices.get(path)

    def device_paths(self) -> List[str]:
        return sorted(self._devices.keys())

    def recent_faults(
        self,
        *,
        device_path: Optional[str] = None,
        limit: int = 100,
    ) -> List[FaultEvent]:
        """Return recent fault events, optionally filtered by device."""
        events = self._faults
        if device_path:
            events = [e for e in events if e.device_path == device_path]
        return events[-limit:]

    def has_critical_fault(self, device_path: Optional[str] = None) -> bool:
        """True if any critical fault exists (optionally for one device)."""
        return any(
            e.severity == "critical"
            for e in self._faults
            if device_path is None or e.device_path == device_path
        )

    # ------------------------------------------------------------------
    # Write API (must be called from the Qt main thread)
    # ------------------------------------------------------------------

    def publish_snapshot(self, snapshot: DeviceSnapshot) -> None:
        """Publish a new or updated device snapshot."""
        is_new = snapshot.path not in self._devices
        # Пометка о карте не привязана к SMART-полю цикла — переносим
        # на свежий снимок, чтобы не терять между опросами.
        if snapshot.media_note is None:
            snapshot.media_note = self._media_notes.get(snapshot.path)
        self._devices[snapshot.path] = snapshot
        if is_new:
            logger.debug("DeviceStateStore: added %s", snapshot.path)
            self.device_added.emit(snapshot.path)
        self.device_updated.emit(snapshot)

    def remove_device(self, path: str) -> None:
        """Remove a device from the store."""
        self._media_notes.pop(path, None)
        if path in self._devices:
            del self._devices[path]
            logger.debug("DeviceStateStore: removed %s", path)
            self.device_removed.emit(path)

    def set_media_note(self, path: str, note: Optional[dict]) -> None:
        """Установить/снять пометку о съёмном носителе (карте).

        Переживает публикацию новых снапшотов монитором; снимается
        при remove_device. ``note`` — {"kind": "warn"|"unchecked",
        "text": str} или None.
        """
        if note:
            self._media_notes[path] = dict(note)
        else:
            self._media_notes.pop(path, None)
        snap = self._devices.get(path)
        if snap is not None:
            snap.media_note = note
            self.device_updated.emit(snap)

    def clear_all(self) -> None:
        """Remove all devices (e.g. on full rescan)."""
        self._devices.clear()
        self._media_notes.clear()
        self.devices_cleared.emit()

    def record_fault(self, event: FaultEvent) -> None:
        """Append a fault event and emit fault_recorded signal."""
        self._faults.append(event)
        if len(self._faults) > self._max_faults:
            self._faults = self._faults[-self._max_faults:]
        logger.debug(
            "DeviceStateStore: fault [%s] %s — %s",
            event.severity, event.device_path, event.message,
        )
        self.fault_recorded.emit(event)

    # ------------------------------------------------------------------
    # Convenience: build snapshot from raw SmartMonitor output
    # ------------------------------------------------------------------

    @staticmethod
    def unreadable_snapshot(path: str, *, ts: float = 0.0) -> DeviceSnapshot:
        """Диск есть, но опрос завершился ошибкой: модель и размер из ядра."""
        snap = DeviceStateStore.snapshot_from_smart_dict(path, {}, ts=ts)
        snap.error_message = "smart_read_failed"
        if snap.transport == "Unknown":
            snap.transport = ""     # не показывать «Unknown» на карточке
        return snap

    @staticmethod
    def snapshot_from_smart_dict(
        path: str,
        smart: dict,
        *,
        ts: float = 0.0,
    ) -> DeviceSnapshot:
        """Convert a raw smartctl JSON dict (as returned by SmartMonitor) to a
        DeviceSnapshot.  Unknown keys are silently ignored."""
        info = smart.get("device", {})
        model = (
            smart.get("model_name")
            or smart.get("model_family", "")
        ).strip()
        serial = smart.get("serial_number", "").strip()
        firmware = smart.get("firmware_version", "").strip()
        capacity = (
            smart.get("user_capacity", {}).get("bytes", 0)
            or 0
        )
        device_type_raw = info.get("type", "").lower()
        is_removable = False
        is_optical = False
        
        # Check sysfs for removable and device type (optical = 5)
        dev_name = Path(path).name
        try:
            removable_path = _SYS_BLOCK / dev_name / "removable"
            if removable_path.exists():
                is_removable = removable_path.read_text().strip() == "1"
            
            type_path = _SYS_BLOCK / dev_name / "device" / "type"
            if type_path.exists():
                # SCSI device type 5 is CD-ROM
                is_optical = type_path.read_text().strip() == "5"
        except Exception as _exc:
            logger.debug("snapshot_from_smart_dict: %s", _exc)

        if is_optical:
            device_type = "Optical"
            transport = smart.get("device", {}).get("protocol", "SCSI")
        elif "nvme" in device_type_raw:
            device_type = "NVMe"
            transport = "NVMe"
        else:
            if "sat" in device_type_raw or "ata" in device_type_raw:
                transport = "SATA"
            elif "usb" in smart.get("device", {}).get("protocol", "").lower() or is_removable:
                transport = "USB"
            else:
                transport = smart.get("device", {}).get("protocol", "Unknown")
            
            # Флешки не сообщают обороты, а ядро по умолчанию считает их
            # «вращающимися» — без этой ветки флешка выглядела как HDD.
            # shortcut: USB-док для HDD с признаком «съёмный» и без SMART тоже
            # станет Flash; уточнять по базе USB ID, если такой встретится.
            # Rotation rate -> HDD vs SSD (only for non-NVMe/non-Optical).
            # A missing field (partial SCSI/USB answers) is NOT a 0 — explicit
            # 0 means solid-state, absent data must stay Unknown so an HDD is
            # never misclassified as SSD.
            rotation = smart.get("rotation_rate")
            # Редкие USB/SAS-контроллеры отдают строку — без isinstance
            # сравнение с 0 бросает TypeError.
            if isinstance(rotation, (int, float)) and rotation > 0:
                device_type = "HDD"
            elif is_removable and transport == "USB" and (
                    rotation != 0 or _smart_confirmed_absent(smart)):
                device_type = "Flash"
            elif rotation == 0:
                device_type = "SSD"
            else:
                # smartctl не дал rotation_rate — спрашиваем ядро (1 = HDD, 0 = SSD)
                try:
                    rot = (_SYS_BLOCK / dev_name / "queue" / "rotational").read_text().strip()
                    device_type = {"1": "HDD", "0": "SSD"}.get(rot, "Unknown")
                except Exception:
                    device_type = "Unknown"
        
        # Keep physical media type stable (HDD/SSD/NVMe/Optical/Unknown).
        # Removability is already reflected in transport (e.g. USB) and should
        # not override media type classification for UI/icon consistency.

        # smartctl не назвал диск (обычно для флешек) — берём имя у ядра
        kernel_model, kernel_serial, kernel_bytes = _kernel_identity(
            dev_name, with_serial=device_type == "Flash")
        model = model or kernel_model
        serial = serial or kernel_serial
        capacity = capacity or kernel_bytes

        # Состояние носителя на момент снимка: мастера записи сверяют его
        # с живым sysfs — замена карты до обновления стора видна сразу.
        mstate = ""
        try:
            _ds = (_SYS_BLOCK / dev_name / "diskseq").read_text().strip()
            _sz = (_SYS_BLOCK / dev_name / "size").read_text().strip()
            if _ds.isdigit() and _sz.isdigit():
                mstate = f"{_ds}-{_sz}"
        except OSError:
            pass

        # Health
        # Keep window status fully aligned with tray logic by reusing
        # DiskDevice -> SmartThresholds evaluation path.
        health_status = "Unknown"
        health_reason = ""
        try:
            from core.disk_device import DiskDevice
            _dev = DiskDevice(smart)
            color = _dev.get_overall_status_color()  # red/yellow/green/unknown
            health_status = {
                "red": "Failed",
                "yellow": "Caution",
                "green": "Good",
                "unknown": "Unknown",
            }.get(color, "Unknown")
        except Exception:
            _dev = None
            # Conservative fallback on parser/runtime issues.
            smart_status = smart.get("smart_status", {})
            if smart_status.get("passed") is True:
                health_status = "Good"
            elif smart_status.get("passed") is False:
                health_status = "Failed"
        # Reason lookup must not clobber a status already computed —
        # a failure here leaves health_reason empty instead.
        if _dev is not None:
            try:
                _c, health_reason = _dev.get_worst_metric()
            except Exception:
                health_reason = ""

        # Прямой ответ «SMART нет» или картридер ответил от себя (температура,
        # «SMART есть»), а о здоровье молчит: «Всё хорошо» по одной температуре
        # моста — неправда. Отказ в доступе и ошибка чтения — это «нет данных».
        ctl = smart.get("smartctl") or {}
        messages = str(ctl.get("messages") or "").lower()
        # «Здоров» без единого показателя — тоже ответ ридера: он не знает карту.
        # На вопрос о здоровье ответ получен, поэтому сбой прочих команд не важен.
        passed = (smart.get("smart_status") or {}).get("passed")
        failed_cmd = (int(ctl.get("exit_status") or 0) & 0b111
                      or any(w in messages for w in ("fail", "error", "denied")))
        reader_only = (_has_useful_smart_payload(smart)
                       and (passed is True
                            or not smart.get("smart_status") and not failed_cmd)
                       and not (smart.get("ata_smart_attributes") or {}).get("table"))
        no_smart = (device_type == "Flash" and (
            health_status == "Unknown" and _smart_confirmed_absent(smart)
            or health_status in ("Unknown", "Good") and reader_only))
        if no_smart:
            health_status, health_reason = "NoSmart", "flash_no_smart"
        elif device_type == "Flash" and health_status == "Unknown":
            logger.debug("flash %s has no health data: exit_status=%s smart_status=%s "
                        "smart_support=%s messages=%s", path, ctl.get("exit_status"),
                        smart.get("smart_status"), smart.get("smart_support"), messages[:300])

        # Temperature — reuse the canonical normalizer (handles NVMe log,
        # Kelvin readings and nested {"current": ...} values).
        temp_c: Optional[float] = None
        if _dev is not None:
            _t = _dev.get_temperature()
            if _t == _t:  # not nan
                temp_c = _t
        if temp_c is None:
            temp_info = smart.get("temperature", {})
            if isinstance(temp_info, dict) and "current" in temp_info:
                try:
                    raw_temp = float(temp_info["current"])
                    if raw_temp > 0:
                        temp_c = raw_temp
                except (TypeError, ValueError):
                    pass
        # У флешки в картридере «температура» — ответ USB-моста, а не датчика носителя.
        if device_type == "Flash":
            temp_c = None

        # Power-on hours
        poh: Optional[int] = None
        for attr in smart.get("ata_smart_attributes", {}).get("table", []):
            if attr.get("id") == 9:
                poh = (attr.get("raw") or {}).get("value")
                break
        if poh is None:
            poh_info = smart.get("power_on_time", {})
            if isinstance(poh_info, dict):
                poh = poh_info.get("hours")

        # SMART attributes (ATA table). For NVMe, build pseudo-attributes from
        # nvme_smart_health_information_log so Diagnostics view is not empty.
        attrs: List[SmartAttributeSnapshot] = []
        for a in smart.get("ata_smart_attributes", {}).get("table", []):
            flags = a.get("flags", {})
            failed_flag = a.get("when_failed", "") not in ("", "-")
            attrs.append(SmartAttributeSnapshot(
                attr_id=a.get("id", 0),
                name=a.get("name", ""),
                value=a.get("value", 0),
                worst=a.get("worst", 0),
                threshold=a.get("thresh", 0),
                raw=(a.get("raw") or {}).get("value", 0),
                failed=failed_flag,
            ))

        # NVMe pseudo-attribute export for diagnostics table
        if not attrs:
            nvme_log = smart.get("nvme_smart_health_information_log", {})
            if isinstance(nvme_log, dict) and nvme_log:
                def _nv_num(v):
                    try:
                        if isinstance(v, dict):
                            # common shape: {"value": N}
                            if "value" in v:
                                return int(v["value"])
                        return int(v)
                    except Exception:
                        return None

                nv_items = [
                    (1001, "NVMe_Critical_Warning", _nv_num(nvme_log.get("critical_warning")), 0),
                    (1002, "NVMe_Available_Spare", _nv_num(nvme_log.get("available_spare")),
                     _nv_num(nvme_log.get("available_spare_threshold")) or 0),
                    (1003, "NVMe_Percentage_Used", _nv_num(nvme_log.get("percentage_used")), 100),
                    (1004, "NVMe_Data_Units_Read", _nv_num(nvme_log.get("data_units_read")), 0),
                    (1005, "NVMe_Data_Units_Written", _nv_num(nvme_log.get("data_units_written")), 0),
                    (1006, "NVMe_Host_Read_Commands", _nv_num(nvme_log.get("host_reads")), 0),
                    (1007, "NVMe_Host_Write_Commands", _nv_num(nvme_log.get("host_writes")), 0),
                    (1008, "NVMe_Power_Cycles", _nv_num(nvme_log.get("power_cycles")), 0),
                    (1009, "NVMe_Power_On_Hours", _nv_num(nvme_log.get("power_on_hours")), 0),
                    (1010, "NVMe_Unsafe_Shutdowns", _nv_num(nvme_log.get("unsafe_shutdowns")), 0),
                    (1011, "NVMe_Media_Errors", _nv_num(nvme_log.get("media_errors")), 0),
                    (1012, "NVMe_Error_Log_Entries", _nv_num(nvme_log.get("num_err_log_entries")), 0),
                    (1013, "NVMe_Warning_Temp_Time", _nv_num(nvme_log.get("warning_temp_time")), 0),
                    (1014, "NVMe_Critical_Comp_Time", _nv_num(nvme_log.get("critical_comp_time")), 0),
                ]
                for aid, name, raw_val, thr in nv_items:
                    if raw_val is None:
                        continue
                    # For NVMe log counters, VALUE/WORST are informational only.
                    attrs.append(SmartAttributeSnapshot(
                        attr_id=aid,
                        name=name,
                        value=int(raw_val),
                        worst=int(raw_val),
                        threshold=int(thr),
                        raw=int(raw_val),
                        failed=(aid == 1001 and int(raw_val) > 0),
                    ))

        from core.smart_parser import extract_ata_error_log, extract_ata_selftest_log
        return DeviceSnapshot(
            path=path,
            model=model,
            serial=serial,
            firmware=firmware,
            capacity_bytes=capacity,
            device_type=device_type,
            transport=transport,
            health_status=health_status,
            health_reason=health_reason,
            temperature_c=temp_c,
            power_on_hours=poh,
            smart_attributes=attrs,
            smart_enabled=not no_smart,
            volumes=smart.get("_volumes") or [],
            last_updated_ts=ts,
            hardware_fault=smart.get("hardware_fault"),
            in_hardware_fallback=bool(smart.get("hardware_fault")),
            error_log=extract_ata_error_log(smart),
            counter_growth=_dev.counter_growth() if _dev is not None else None,
            selftest_log=extract_ata_selftest_log(smart) or None,
            media_state=mstate,
        )
