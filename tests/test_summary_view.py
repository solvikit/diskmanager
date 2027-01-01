"""W2.1 «Сводка»: карточки дисков по health_status + сетка SummaryView.

По таблице вердиктов из UX_V1_IMPLEMENTATION_PLAN.md:
  - для каждого статуса карточка показывает нужный заголовок и текст кнопки;
  - нажатие кнопки испускает action_requested(device, action_key);
  - SummaryView рисует строку состояния и сетку 2/3 колонки по ширине.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover - PyQt6 not installed
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _snap(path: str = "/dev/sda", status: str = "Good", ts="now", **kw):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path,
        model="TEST_DISK_" + path.rsplit("/", 1)[-1].upper(),
        health_status=status,
        capacity_bytes=256_000_000_000,
        device_type="SSD",
        transport="SATA",
        temperature_c=33.0,
        last_updated_ts=(time.monotonic() - 60.0) if ts == "now" else ts,
        **kw,
    )


def _card(snap):
    from ui.widgets.disk_card import DiskCard

    return DiskCard(snap)


class _MonitorStub:
    def __init__(self, running: bool):
        self._running = running
        self.refresh_requests = 0
        self.starts = 0

    def isRunning(self) -> bool:  # noqa: N802 - Qt naming
        return self._running

    def request_refresh(self) -> None:
        self.refresh_requests += 1

    def start_monitoring(self) -> None:
        self.starts += 1
        self._running = True


# ---------------------------------------------------------------------------
# Вердикт карточки по таблице W2.1
# ---------------------------------------------------------------------------

VERDICT_TABLE = [
    ("Good",            "Всё хорошо",                          "Комплексная проверка"),
    ("Caution",         "Нужно внимание",                      "Сделать резервную копию"),
    ("Bad",             "Диск может отказать",                 "Скопировать данные"),
    ("Failed",          "Диск может отказать",                 "Скопировать данные"),
    ("ControllerFault", "Проблема с контроллером или кабелем", "Что делать"),
]

# action_key = GuidedAction.action из core/guided_decision.py
EXPECTED_ACTION = {
    "Good": "monitor",
    "Caution": "backup_now",
    "Bad": "prepare_replacement",
    "Failed": "act_now",
    "ControllerFault": "hw_investigate",
}


@pytest.mark.parametrize("status,title,cta", VERDICT_TABLE)
def test_card_shows_verdict_title_and_button(status, title, cta):
    card = _card(_snap(status=status))
    try:
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        assert title in texts, f"{status}: нет заголовка {title!r} в {texts}"
        buttons = [b for b in card.findChildren(QPushButton)
                   if b.objectName() not in
                   ("diskCardDetailsBtn", "diskCardCheckBtn", "cardMediaCheckBtn", "cardRescueBtn",
                    "cardImageBtn")]
        assert len(buttons) == 1
        assert buttons[0].text() == cta
        assert buttons[0].accessibleName()
    finally:
        card.deleteLater()


# Главная кнопка карточки: на backup-статусах ею становится
# «Проверить сейчас» (check_now), CTA-копия — вторичная слева.
EXPECTED_PRIMARY_ACTION = {
    "Good": "monitor",
    "Caution": "check_now",
    "Bad": "check_now",
    "Failed": "check_now",
    "ControllerFault": "hw_investigate",
}


@pytest.mark.parametrize("status", [row[0] for row in VERDICT_TABLE])
def test_card_button_emits_action_requested(status):
    card = _card(_snap(status=status))
    got: list[tuple[str, str]] = []
    card.action_requested.connect(lambda d, k: got.append((d, k)))
    try:
        card.primary_button().click()
        assert len(got) == 1
        device, action_key = got[0]
        assert device == "/dev/sda"
        assert action_key == EXPECTED_PRIMARY_ACTION[status]
        # Вторичная кнопка (CTA в левой колонке) — подпись guided-действия.
        if EXPECTED_PRIMARY_ACTION[status] == "check_now":
            cta = [b for b in card.findChildren(QPushButton)
                   if b.objectName() not in
                   ("diskCardDetailsBtn", "diskCardCheckBtn", "cardMediaCheckBtn", "cardRescueBtn",
                    "cardImageBtn")][0]
            cta.click()
            assert got[-1] == ("/dev/sda", EXPECTED_ACTION[status])
    finally:
        card.deleteLater()


def test_card_stale_verdict_overrides_status():
    """Данные устарели (last_updated_ts=0) → «Запустить наблюдение»."""
    card = _card(_snap(status="Good", ts=0.0))
    got: list[tuple[str, str]] = []
    card.action_requested.connect(lambda d, k: got.append((d, k)))
    try:
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        assert any(t.startswith("Наблюдение не работает") for t in texts)
        btn = card.primary_button()
        assert btn.text() == "Запустить наблюдение"
        btn.click()
        assert got == [("/dev/sda", "start_monitor")]
    finally:
        card.deleteLater()


def test_card_stale_title_shows_age():
    card = _card(_snap(status="Bad", ts=time.monotonic() - 7200))
    try:
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        assert any(
            t.startswith("Наблюдение не работает с ") and "назад" in t
            for t in texts
        ), texts
    finally:
        card.deleteLater()


def test_card_status_uses_icon_and_text():
    """Статус = значок + текст + цвет: pixmap статуса установлен."""
    card = _card(_snap(status="Bad"))
    try:
        icon_lbl = card._status_icon
        assert icon_lbl.pixmap() is not None
    finally:
        card.deleteLater()


def test_card_status_icon_fallback_without_icon_theme(monkeypatch):
    """Без icon theme (headless) статус всё равно получает непустую иконку."""
    from PyQt6.QtGui import QIcon

    monkeypatch.setattr(QIcon, "fromTheme", staticmethod(lambda *a, **k: QIcon()))
    card = _card(_snap(status="Bad"))
    try:
        pm = card._status_icon.pixmap()
        assert pm is not None and not pm.isNull()
    finally:
        card.deleteLater()


# ---------------------------------------------------------------------------
# SummaryView: строка состояния + сетка
# ---------------------------------------------------------------------------

def _make_view(snaps, *, monitor=None, app_cfg=None):
    from core.device_state_store import DeviceStateStore
    from ui.views.summary_view import SummaryView

    store = DeviceStateStore()
    for s in snaps:
        store._devices[s.path] = s
    return SummaryView(store, app_cfg=app_cfg, monitor=monitor)


def test_view_status_line_counts_and_monitor_state():
    view = _make_view(
        [
            _snap("/dev/sda", "Good"),
            _snap("/dev/sdb", "Bad"),
            _snap("/dev/sdc", "Caution"),
        ],
        monitor=_MonitorStub(running=True),
    )
    try:
        text = view.status_line_text()
        assert "3" in text
        assert "диск" in text
        assert "2" in text and "требуют действий" in text
        assert "обновлено" in text
        assert "наблюдение работает" in text
    finally:
        view.deleteLater()


def test_view_status_line_monitor_stopped():
    view = _make_view([_snap()], monitor=_MonitorStub(running=False))
    try:
        assert "наблюдение остановлено" in view.status_line_text()
    finally:
        view.deleteLater()


def test_view_builds_one_card_per_device():
    from ui.widgets.disk_card import DiskCard

    view = _make_view([_snap("/dev/sda"), _snap("/dev/sdb")])
    try:
        cards = view.findChildren(DiskCard)
        assert len(cards) == 2
    finally:
        view.deleteLater()


def test_view_grid_two_columns_below_1400():
    view = _make_view([_snap(f"/dev/sd{c}") for c in "abcd"])
    try:
        view.resize(1200, 800)
        view.show()
        QApplication.processEvents()
        view._relayout()
        assert view.column_count() == 2
        for i in range(4):
            assert view._grid.itemAtPosition(i // 2, i % 2) is not None
        assert view._grid.itemAtPosition(0, 2) is None
    finally:
        view.close()
        view.deleteLater()


def test_view_grid_reflows_to_four_columns_at_1600():
    view = _make_view([_snap(f"/dev/sd{c}") for c in "abcde"])
    try:
        view.resize(1600, 800)
        view.show()
        QApplication.processEvents()
        view._relayout()
        assert view.column_count() == 4
        assert view._grid.itemAtPosition(0, 3) is not None
        assert view._grid.itemAtPosition(1, 0) is not None
        assert view._grid.itemAtPosition(1, 1) is None
    finally:
        view.close()
        view.deleteLater()


def test_view_forwards_card_action():
    from ui.widgets.disk_card import DiskCard

    view = _make_view([_snap("/dev/sda", "Bad")])
    got: list[tuple[str, str]] = []
    view.action_requested.connect(lambda d, k: got.append((d, k)))
    try:
        card = view.findChildren(DiskCard)[0]
        card.primary_button().click()
        # На Bad главная — «Проверить сейчас»; CTA-копия вторична.
        assert got == [("/dev/sda", "check_now")]
        cta = [b for b in card.findChildren(QPushButton)
               if b.objectName() not in
               ("diskCardDetailsBtn", "diskCardCheckBtn", "cardMediaCheckBtn", "cardRescueBtn",
                    "cardImageBtn")][0]
        cta.click()
        assert got[-1] == ("/dev/sda", "prepare_replacement")
    finally:
        view.deleteLater()


def test_view_updates_card_on_device_updated():
    from ui.widgets.disk_card import DiskCard

    view = _make_view([_snap("/dev/sda", "Good")])
    try:
        store = view._store
        store.publish_snapshot(_snap("/dev/sda", "Bad"))
        QApplication.processEvents()
        card = view.findChildren(DiskCard)[0]
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        assert "Диск может отказать" in texts
    finally:
        view.deleteLater()


def test_view_empty_state():
    view = _make_view([])
    try:
        assert view.findChildren(type(view._empty_lbl))
        assert view._empty_lbl.isVisible() or not view._cards
    finally:
        view.deleteLater()


# ---------------------------------------------------------------------------
# Интеграция с главным окном
# ---------------------------------------------------------------------------

def test_main_window_summary_section_is_summary_view():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_SUMMARY
    from ui.views.summary_view import SummaryView

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap("/dev/sda", "Bad")
    win = DiskDiagnosticsCenterWindow(store)
    try:
        assert isinstance(win._views[SEC_SUMMARY], SummaryView)
    finally:
        win.close()
        win.deleteLater()


def test_main_window_summary_action_navigation():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import (
        DiskDiagnosticsCenterWindow,
        SEC_DIAGNOSTICS,
        SEC_RECOVERY,
        SEC_SUMMARY,
    )

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap("/dev/sda", "Bad")
    win = DiskDiagnosticsCenterWindow(store)
    try:
        view = win._views[SEC_SUMMARY]
        view.action_requested.emit("/dev/sda", "act_now")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_RECOVERY

        view.action_requested.emit("/dev/sda", "monitor")
        QApplication.processEvents()
        # F10: «Проверить сейчас» открывает полную проверку в слоте сводки
        from ui.views.full_check_view import FullCheckView
        assert win._nav_list.currentRow() == SEC_SUMMARY
        assert isinstance(win._stack.widget(SEC_SUMMARY), FullCheckView)

        # hw_investigate (W3.3): открывается мастер перезапуска, навигация не меняется
        view.action_requested.emit("/dev/sda", "hw_investigate")
        QApplication.processEvents()
        wiz = getattr(win, "_reset_wizard", None)
        assert wiz is not None
        wiz.close()
    finally:
        win.close()
        win.deleteLater()


def test_main_window_start_monitor_action():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_SUMMARY

    mon = _MonitorStub(running=False)
    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap("/dev/sda", "Good", ts=0.0)
    win = DiskDiagnosticsCenterWindow(store, monitor=mon)
    try:
        win._views[SEC_SUMMARY].action_requested.emit("/dev/sda", "start_monitor")
        assert mon.starts == 1
        win._views[SEC_SUMMARY].action_requested.emit("/dev/sda", "start_monitor")
        assert mon.refresh_requests == 1
    finally:
        win.close()
        win.deleteLater()


def test_card_with_warning_goes_first_and_needs_action():
    """Сбоящую карту не надо искать под прокруткой."""
    from core.device_state_store import DeviceStateStore
    from ui.views.summary_view import SummaryView

    store = DeviceStateStore()
    for path in ("/dev/nvme0n1", "/dev/sda"):
        store.publish_snapshot(_snap(path))
    store.publish_snapshot(_snap("/dev/sdg", status="NoSmart"))
    view = SummaryView(store)
    try:
        def order():
            return [c.device_path() for c in view._cards]

        assert order() == ["/dev/nvme0n1", "/dev/sda", "/dev/sdg"]
        before = view.status_line_text()
        store.set_media_note("/dev/sdg", {"kind": "warn", "text": "сбоит"})
        assert order() == ["/dev/sdg", "/dev/nvme0n1", "/dev/sda"]
        assert view.status_line_text() != before
        store.set_media_note("/dev/sdg", None)
        assert order() == ["/dev/nvme0n1", "/dev/sda", "/dev/sdg"]
    finally:
        view.deleteLater()


def test_reader_line_shows_empty_reader(monkeypatch):
    """Ридер без карты виден строкой внизу «Сводки»; нет ридеров — строки нет."""
    from core.device_state_store import DeviceStateStore
    from ui.views import summary_view as sv

    readers = [{"maker": "Genesys Logic, Inc.", "name": "USB Storage", "vid_pid": "",
                "slots": [{"device": "sdb", "has_card": False},
                          {"device": "sdc", "has_card": False}]}]
    monkeypatch.setattr(sv, "connected_readers", lambda: readers)
    view = sv.SummaryView(DeviceStateStore())
    text = view._reader_line.text()
    assert "Genesys Logic, Inc." in text and "гнёзд: 2, с картой: 0" in text
    assert not view._reader_line.isHidden()
    readers.clear()
    view._on_tick()
    assert view._reader_line.isHidden()
    view.deleteLater()
