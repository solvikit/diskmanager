"""Render the Diagnostics tab (D4 layout) per device kind, light+dark, 900px.

Run explicitly (NOT from pytest):
    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/render_d4_screens.py

Writes scratchpad/d4_<kind>_<theme>.png.
"""

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PyQt6.QtGui import QColor, QPalette  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import test_diagnostics_by_type_view as t  # noqa: E402

OUT = ROOT / "scratchpad"

KINDS = (("hdd", "HDD"), ("ssd", "SSD"), ("nvme", "NVMe"),
         ("usb_flash", "Flash"))


def _dark_palette() -> QPalette:
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor("#2b2b2b"))
    p.setColor(QPalette.ColorRole.WindowText, QColor("#e0e0e0"))
    p.setColor(QPalette.ColorRole.Base, QColor("#1e1e1e"))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor("#2b2b2b"))
    p.setColor(QPalette.ColorRole.Text, QColor("#e0e0e0"))
    p.setColor(QPalette.ColorRole.Button, QColor("#3a3a3a"))
    p.setColor(QPalette.ColorRole.ButtonText, QColor("#e0e0e0"))
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor("#3a3a3a"))
    p.setColor(QPalette.ColorRole.ToolTipText, QColor("#e0e0e0"))
    p.setColor(QPalette.ColorRole.Highlight, QColor("#3a5f8a"))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    return p


def _light_palette() -> QPalette:
    return QApplication.style().standardPalette()


def _snap_fields(kind: str, dev_type: str) -> dict:
    base = dict(health_status="Good", temperature_c=34.0,
                power_on_hours=1200, smart_enabled=True)
    return base


def main() -> int:
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    app = QApplication.instance() or QApplication(sys.argv)
    OUT.mkdir(parents=True, exist_ok=True)
    ok = True
    for theme, pal in (("light", _light_palette()), ("dark", _dark_palette())):
        app.setPalette(pal)
        for kind, dev_type in KINDS:
            with patch.object(dc, "detect", lambda *a, **kw: t._caps(kind)), \
                    patch.object(mod, "CallWorker", t._SyncWorker):
                store = DeviceStateStore()
                fields = dict(path="/dev/sda", model="Samsung EVO 860",
                              serial="S3Z1NB0K",
                              capacity_bytes=500_000_000_000,
                              device_type=dev_type)
                fields.update(_snap_fields(kind, dev_type))
                store._devices["/dev/sda"] = DeviceSnapshot(**fields)
                view = mod.DiagnosticsByTypeView(
                    store, helper_path="/tmp/fake-helper",
                    op_mode_mgr=t._ManualModeMgr())
                view.set_device("/dev/sda")
                view.resize(900, 1600)
                view.show()
                app.processEvents()
                view.adjustSize()
                view.resize(900, max(view.sizeHint().height(), 400))
                app.processEvents()
                path = OUT / f"d4_{kind}_{theme}.png"
                if view.grab().save(str(path)):
                    print(f"saved {path.name}")
                else:
                    ok = False
                    print(f"FAILED {path.name}", file=sys.stderr)
                view.close()
                view.deleteLater()
                app.processEvents()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
