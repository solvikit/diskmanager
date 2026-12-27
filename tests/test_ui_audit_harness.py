"""UI audit harness (audit stage 10.0).

- Screenshot capture for every main-window section (offscreen).
- Jargon scan of "simple-mode surface" sources: no smartctl/pkexec/
  helper/mapfile/sudo in user-visible _() strings.
- accessibleName coverage on key interactive widgets.
- WCAG contrast of curated color pairs (via scripts/dev/check_contrast.py).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QPushButton
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")

ROOT = Path(__file__).resolve().parent.parent

# Sources that a non-technical user sees — jargon must not appear in _() strings.
SIMPLE_SURFACE = [
    "ui/main_window.py",
    "ui/views/diagnostics_view.py",
    "ui/views/help_view.py",
    "main.py",  # tray strings
    # Вариант 1: экраны для обычного пользователя
    "ui/views/summary_view.py",
    "ui/views/disk_details_view.py",
    "ui/views/diagnostics_by_type_view.py",
    "ui/views/recovery_hub_view.py",
    "ui/wizards/remap_wizard.py",
    "ui/wizards/badblocks_wizard.py",
    "ui/wizards/reset_wizard.py",
]

FORBIDDEN = ("smartctl", "pkexec", "helper", "mapfile", "sudo")

_I18N_STRING = re.compile(r'_\(\s*[\'"]([^\'"]+)[\'"]')


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw
    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _make_window():
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="AUDIT_DISK", health_status="Good",
        capacity_bytes=256_000_000_000, device_type="SSD",
        transport="SATA", temperature_c=33.0, smart_enabled=True,
    )
    win = DiskDiagnosticsCenterWindow(store)
    win.resize(1100, 700)
    win._disk_list.setCurrentRow(0)
    QApplication.processEvents()
    return win


# ---------------------------------------------------------------------------
# 1. Screenshots of all sections
# ---------------------------------------------------------------------------

def test_all_sections_screenshots(tmp_path):
    """Sections render — archive PNGs are refreshed only via
    scripts/dev/capture_section_screenshots.py, never by this test."""
    from ui.main_window import _get_sections
    win = _make_window()
    try:
        for idx, label in _get_sections():
            win.navigate_to_section(idx)
            QApplication.processEvents()
            out = tmp_path / f"section_{idx:02d}.png"
            assert win.grab().save(str(out)), (
                f"section {idx} ({label}): grab().save() failed"
            )
            assert out.exists() and out.stat().st_size > 1000, (
                f"section {idx} ({label}): screenshot empty"
            )
    finally:
        win.close()
        win.deleteLater()


# ---------------------------------------------------------------------------
# 2. Jargon scan of simple-mode surfaces
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel", SIMPLE_SURFACE)
def test_simple_surface_no_jargon(rel: str):
    path = ROOT / rel
    if not path.exists():
        pytest.skip(f"{rel} ещё не создан")
    strings = _I18N_STRING.findall(path.read_text(encoding="utf-8"))
    bad = [
        s for s in strings
        for w in FORBIDDEN
        if w in s.lower()
    ]
    assert not bad, f"{rel}: jargon in user-visible strings: {bad}"


# ---------------------------------------------------------------------------
# 3. accessibleName coverage (10.8 implements — xfail records the gap)
# ---------------------------------------------------------------------------

def test_key_widgets_have_accessible_names():
    win = _make_window()
    try:
        named = []
        for w in [win._nav_list, win._disk_list]:
            if w.accessibleName():
                named.append(w)
        assert len(named) == 2, "nav/disk lists lack accessibleName"
        buttons = win.findChildren(QPushButton)
        # Qt exposes the button text as its implicit accessible name,
        # so only icon-only buttons need an explicit accessibleName.
        unnamed = [b for b in buttons
                   if not b.accessibleName() and not b.text().strip()]
        assert not unnamed, f"{len(unnamed)} icon-only buttons lack accessibleName"
    finally:
        win.close()
        win.deleteLater()


# ---------------------------------------------------------------------------
# 4. Contrast of curated color pairs (10.6 fixes hardcoded colors — xfail)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("theme", ["light", "dark"])
def test_curated_color_pairs_meet_wcag(theme):
    """U2/U10: palette-derived semantic pairs must keep ≥4.5:1 contrast
    in both application themes."""
    sys.path.insert(0, str(ROOT / "scripts" / "dev"))
    from check_contrast import violations
    from core.theme import apply_theme
    from ui.theme_helpers import semantic
    app = QApplication.instance()
    apply_theme(app, theme)
    bad = violations(resolve=semantic)
    apply_theme(app, "system")
    assert not bad, f"{theme} theme contrast < 4.5:1: {bad}"


def test_nav_labels_no_emoji():
    """U12: nav labels carry theme icons, not emoji."""
    import unicodedata
    from ui.main_window import _get_sections
    bad = [
        label for _, label in _get_sections()
        if any(unicodedata.category(c) == "So" for c in label)
    ]
    assert not bad, f"emoji in nav labels: {bad}"


@pytest.mark.parametrize("height", [600, 700])
def test_nav_last_item_reachable_at_min_heights(height):
    """U1 regression: 'Помощь' must not be silently clipped — either fully
    visible or reachable via an enabled scrollbar."""
    win = _make_window()
    try:
        win.resize(1100, height)
        win.show()
        QApplication.processEvents()
        nav = win._nav_list
        last = nav.item(nav.count() - 1)
        rect = nav.visualItemRect(last)
        bar = nav.verticalScrollBar()
        if rect.bottom() <= nav.viewport().height():
            return
        assert bar.maximum() > 0 and bar.isVisible(), (
            f"h={height}: last nav item clipped, no visible scrollbar "
            f"(bottom={rect.bottom()}, viewport={nav.viewport().height()})"
        )
        bar.setValue(bar.maximum())
        QApplication.processEvents()
        rect = nav.visualItemRect(last)
        assert rect.bottom() <= nav.viewport().height(), (
            f"h={height}: last nav item unreachable after scrolling "
            f"(bottom={rect.bottom()}, viewport={nav.viewport().height()})"
        )
    finally:
        win.close()
        win.deleteLater()


def test_global_shortcuts_registered():
    """10.8: F5 refresh, Ctrl+, settings, F1 help must exist."""
    from PyQt6.QtGui import QShortcut
    win = _make_window()
    try:
        keys = {sc.key().toString() for sc in win.findChildren(QShortcut)}
        for want in ("F5", "F1"):
            assert want in keys, f"missing shortcut {want}"
        assert any("Ctrl+," in k or "," in k for k in keys), "missing Ctrl+,"
    finally:
        win.close()
        win.deleteLater()


def test_themed_preserves_subcontrol_selectors():
    """themed() must not rewrite pseudo-state selectors (QScrollBar::handle:vertical)."""
    from ui.theme_helpers import themed
    qss = (
        "QScrollBar::handle:vertical { background: #7f8c8d; min-height: 20px; }\n"
        "QGroupBox::title { color: #2c3e50; }\n"
        "QPushButton:hover { border: 1px solid #3498db; }"
    )
    out = themed(qss)
    assert "QScrollBar::handle:vertical {" in out
    assert "QGroupBox::title {" in out
    assert "QPushButton:hover {" in out
    assert "#7f8c8d" not in out
    assert "#2c3e50" not in out
    assert "#3498db" not in out


def test_themed_keeps_urls_in_html():
    """URL schemes inside inline HTML must not be parsed as declarations."""
    from ui.theme_helpers import themed
    html = '<a href="http://example.com">x</a> <span style="color:#2c3e50">y</span>'
    out = themed(html)
    assert "http://example.com" in out
    assert "#2c3e50" not in out


def test_help_view_action_buttons():
    """10.9: Help section exposes About / Check updates / Report a problem."""
    from PyQt6.QtWidgets import QApplication, QPushButton
    QApplication.instance() or QApplication(sys.argv)
    from core.i18n import _
    from ui.views.help_view import HelpView
    w = HelpView()
    labels = {b.text() for b in w.findChildren(QPushButton)}
    assert _("О программе") in labels
    assert _("Проверить обновления") in labels
    assert _("Сообщить о проблеме") in labels
    w.deleteLater()


def test_themed_html_with_braces_and_plaintext():
    """HTML containing {} (SMART texts) must keep style attrs converted
    but never rewrite hex in plain text."""
    from ui.theme_helpers import themed
    html = ("<pre>SATA error { DRDY ERR } Raw: #a1b2c3</pre>"
            "<span style='color:#34495e'>note</span>")
    out = themed(html)
    assert "#a1b2c3" in out          # plain-text hex untouched
    assert "#34495e" not in out      # style attr converted
    assert "{ DRDY ERR }" in out


def test_themed_stylesheet_still_converts_after_rule_fix():
    from ui.theme_helpers import themed
    qss = "QPushButton:hover { border: 1px solid #3498db; color: #2c3e50; }"
    out = themed(qss)
    assert "QPushButton:hover {" in out
    assert "#3498db" not in out and "#2c3e50" not in out


def test_themed_html_style_block_converted():
    """<style>…</style> inside HTML must have its rule bodies themed."""
    from ui.theme_helpers import themed
    html = ("<style>td.h{color:#2c3e50;}tr:nth-child(even){background:#f4f6f6;}</style>"
            "<table><tr><td class='h'>x</td></tr></table>")
    out = themed(html)
    assert "#2c3e50" not in out
    assert "#f4f6f6" not in out
    assert "td.h{" in out


def test_themed_style_tag_variants():
    """<style type=…> and <STYLE> are themed; <stylesheet> is not a style tag."""
    from ui.theme_helpers import themed
    out = themed("<style type='text/css'>td{color:#2c3e50;}</style>")
    assert "#2c3e50" not in out
    out = themed("<STYLE>td{color:#2c3e50;}</STYLE>")
    assert "#2c3e50" not in out
