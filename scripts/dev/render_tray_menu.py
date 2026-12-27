"""Render the tray context menu screenshots used by resources/help/<lang>.md.

Run explicitly (NOT from pytest):
    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/render_tray_menu.py

Writes resources/help/images/<lang>/tray_menu.png and tray_status.png.
Renders without apply_theme — app stylesheet collapses QMenu item
metrics under the offscreen platform.
"""

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.i18n import SUPPORTED_LANGUAGES, is_rtl, set_language  # noqa: E402
from core.op_mode import OpMode  # noqa: E402
from main import DiskManagerTray  # noqa: E402

OUT_DIR = ROOT / "resources" / "help" / "images"

DEVICES = ["/dev/sda", "/dev/nvme0n1"]
STATUSES = {"/dev/sda": "green", "/dev/nvme0n1": "yellow"}
META = {
    "/dev/sda": {"model": "Samsung SSD 870 EVO", "serial": "S5Y2NJ0R"},
    "/dev/nvme0n1": {"model": "WD Black SN850X", "serial": "23456A80"},
}


def _grab(menu, path: Path) -> bool:
    menu.ensurePolished()
    menu.show()
    QApplication.processEvents()
    ok = menu.grab().save(str(path))
    menu.hide()
    return ok


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    ok = True
    for lang in SUPPORTED_LANGUAGES:
        set_language(lang)
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl()
                               else Qt.LayoutDirection.LeftToRight)
        tray = DiskManagerTray(logging.getLogger("render"))
        tray.update_status_menu(DEVICES, STATUSES, "", META)
        tray.update_op_mode_indicator(OpMode.AUTO)
        out = OUT_DIR / lang
        out.mkdir(parents=True, exist_ok=True)
        ok = _grab(tray.contextMenu(), out / "tray_menu.png") and ok
        ok = _grab(tray._status_menu, out / "tray_status.png") and ok
        tray.deleteLater()
    print("saved" if ok else "FAILED", OUT_DIR)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
