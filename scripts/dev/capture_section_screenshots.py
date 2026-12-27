"""Regenerate archived section screenshots for the UX audit.

Run explicitly (NOT from pytest):
    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/capture_section_screenshots.py

Writes docs/archive/ux_audit_2026-12/screenshots/section_XX.png.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PyQt6.QtWidgets import QApplication  # noqa: E402

import test_ui_audit_harness  # noqa: E402,F401  (registers offscreen env)
from test_ui_audit_harness import _make_window  # noqa: E402
from ui import main_window as _mw  # noqa: E402
from ui.main_window import _get_sections  # noqa: E402

_mw._is_present_block_device = lambda _p: True  # test double, as in pytest

OUT = ROOT / "docs" / "archive" / "ux_audit_2026-12" / "screenshots"


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = _make_window()
    OUT.mkdir(parents=True, exist_ok=True)
    ok = True
    try:
        for idx, label in _get_sections():
            win.navigate_to_section(idx)
            app.processEvents()
            path = OUT / f"section_{idx:02d}.png"
            if win.grab().save(str(path)):
                print(f"saved {path.name} ({label})")
            else:
                ok = False
                print(f"FAILED {path.name} ({label})", file=sys.stderr)
    finally:
        win.close()
        win.deleteLater()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
