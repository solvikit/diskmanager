"""Снять скриншоты для README на выдуманных дисках.

Английские лежат в docs/screenshots/, остальные — в docs/screenshots/<язык>/.

Запуск (НЕ из pytest):
    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/capture_readme_screenshots.py [en|ru|zh_CN|…]

Настройки, история и диски этого компьютера не читаются: домашняя папка
временная, внешние программы отключены.
"""

import datetime
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent.parent
LANG = sys.argv[1] if len(sys.argv) > 1 else "en"
OUT = ROOT / "docs" / "screenshots" / ("" if LANG == "en" else LANG)
OUT.mkdir(parents=True, exist_ok=True)
TMP = tempfile.TemporaryDirectory(prefix="dm-shots-")
os.environ["HOME"] = TMP.name
for _var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
    os.environ.pop(_var, None)
os.environ["LANGUAGE"] = os.environ["LANG"] = {"en": "en_US", "ru": "ru_RU"}.get(LANG, LANG) + ".UTF-8"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(ROOT))


def _no_programs(*_a, **_k):
    raise FileNotFoundError("внешние программы при съёмке отключены")


subprocess.run = _no_programs

from core.i18n import set_language  # noqa: E402

set_language(LANG)  # до остальных импортов: строки модулей переводятся при загрузке

import core.app_config as app_config  # noqa: E402

app_config._CONFIG_PATH = Path(TMP.name) / "config.ini"
# значение по умолчанию вычислено при импорте — без этого читались бы настоящие настройки
app_config.AppConfig.__init__.__defaults__ = (app_config._CONFIG_PATH,)
app_config._CONFIG_PATH.write_text(f"[ui]\nlanguage = {LANG}\ntheme = dark\n")

from PyQt6.QtWidgets import QApplication  # noqa: E402

import core.device_capabilities as dc  # noqa: E402
import ui.views.recovery_hub_view as hub  # noqa: E402
import ui.views.maintenance_view as maintenance  # noqa: E402
from core.device_state_store import DeviceSnapshot, DeviceStateStore  # noqa: E402
from core.history_store import HistoryStore  # noqa: E402
from core.mount_guard import MountEntry  # noqa: E402
from core.theme import apply_theme  # noqa: E402
from core.trim_status import TrimStatus  # noqa: E402
from ui import main_window as mw  # noqa: E402

# По порядку разделов в меню.
SHOTS = ("summary", "history", "diagnostics", "maintenance",
         "recovery", "speedtest", "settings", "help")

DISKS = [
    dict(path="/dev/sda", model="Demo SSD 500", serial="DEMO0001",
         capacity_bytes=500_107_862_016, device_type="SSD", transport="SATA",
         health_status="Good", temperature_c=33.0, power_on_hours=4200),
    dict(path="/dev/sdb", model="Demo HDD 2000", serial="DEMO0002",
         capacity_bytes=2_000_398_934_016, device_type="HDD", transport="SATA",
         health_status="Caution", health_reason="pending", temperature_c=38.0,
         power_on_hours=21800),
    dict(path="/dev/nvme0n1", model="Demo NVMe 1000", serial="DEMO0003",
         capacity_bytes=1_000_204_886_016, device_type="NVMe", transport="NVMe",
         health_status="Good", temperature_c=41.0, power_on_hours=1300),
]

# (диск, вид, итог, показатели, сколько часов назад)
CHECKS = [
    ("DEMO0002", "/dev/sdb", "surface_scan", "warning",
     {"slow_blocks": 3, "bad_sectors": 0, "total_blocks": 1907729, "duration_s": 9660}, 2),
    ("DEMO0001", "/dev/sda", "selftest_short", "passed", {"duration_s": 120}, 5),
    ("DEMO0003", "/dev/nvme0n1", "selftest_short", "passed", {"duration_s": 110}, 27),
    ("DEMO0001", "/dev/sda", "surface_scan", "passed",
     {"slow_blocks": 0, "bad_sectors": 0, "total_blocks": 476940, "duration_s": 1020}, 29),
    ("DEMO0002", "/dev/sdb", "selftest_long", "passed", {"duration_s": 14400}, 75),
]


def _caps(device, device_type, **_k):
    yes = dc.Capability(True)
    kind = {"SSD": "ssd", "NVMe": "nvme"}.get(device_type, "hdd")
    return dc.DeviceCapabilities(
        kind=kind, via_usb=False,
        trim=dc.Capability(kind != "hdd"), power_management=yes,
        surface_scan=yes, remap=yes, controller_reset=yes)


def _history(snaps) -> HistoryStore:
    db = Path(TMP.name) / "history.db"
    store = HistoryStore(db_path=db)
    store.open()
    for snap in snaps:
        store.append_snapshot(snap)
    for serial, device, kind, result, metrics, _h in reversed(CHECKS):
        store.append_check(serial, device, kind, result, metrics)
    now = datetime.datetime.now(datetime.timezone.utc)
    with sqlite3.connect(db) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM device_checks ORDER BY id DESC")]
        for row_id, check in zip(ids, CHECKS, strict=True):
            conn.execute("UPDATE device_checks SET started_at=? WHERE id=?",
                         ((now - datetime.timedelta(hours=check[5])).isoformat(), row_id))
    return store


def _settle(app, seconds: float = 1.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    dc.detect = _caps
    mw._is_present_block_device = lambda _p: True
    maintenance.get_trim_targets = lambda _d: [MountEntry("/dev/nvme0n1p2", "/", "ext4")]
    maintenance.get_trim_status = lambda _p: TrimStatus(
        timer="enabled", timer_active=True, schedule="weekly", disk_discard=True)
    hub.recovery_process_check_via_helper = lambda **_k: {"running": False}
    app = QApplication(sys.argv)
    apply_theme(app, "dark")
    store = DeviceStateStore()
    snaps = [DeviceSnapshot(last_updated_ts=time.monotonic(), **d) for d in DISKS]
    for snap in snaps:
        store._devices[snap.path] = snap
    win = mw.DiskDiagnosticsCenterWindow(
        store, history_store=_history(snaps),
        monitor=SimpleNamespace(isRunning=lambda: True, request_refresh=lambda: None))
    win.resize(1100, 700)
    win._disk_list.setCurrentRow(0)
    failed = 0
    for row, (name, (_idx, label)) in enumerate(
            zip(SHOTS, mw._get_sections(), strict=True)):
        win.navigate_to_section(row)
        _settle(app)
        ok = win.grab().save(str(OUT / f"{name}.png"))
        print(("saved" if ok else "FAILED"), name, label)
        failed += not ok
    sys.stdout.flush()
    os._exit(1 if failed else 0)  # фоновые потоки экранов ждать незачем


if __name__ == "__main__":
    main()
