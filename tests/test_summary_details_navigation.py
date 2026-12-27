"""W2 wiring: Сводка → Подробности диска, Диагностика → DiagnosticsByTypeView.

Сценарии:
  - кнопка «Подробности» на карточке испускает details_requested(device);
  - SummaryView пробрасывает details_requested наружу;
  - главное окно по details_requested показывает DiskDetailsView
    в слоте «Сводка», «← Сводка» возвращает карточки;
  - SEC_DIAGNOSTICS создаёт DiagnosticsByTypeView;
  - repair_surface_requested ведёт в раздел «Обслуживание»;
  - DiagnosticsView остаётся доступным внутри «Подробностей» (P1 review).
"""

from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QPushButton

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _snap(path: str = "/dev/sda", status: str = "Good"):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path,
        model="TEST_DISK_MODEL",
        serial="SN123",
        health_status=status,
        capacity_bytes=256_000_000_000,
        device_type="SSD",
        transport="SATA",
        temperature_c=33.0,
        last_updated_ts=time.monotonic() - 60.0,
    )


# ---------------------------------------------------------------------------
# DiskCard
# ---------------------------------------------------------------------------


def test_disk_card_details_button_emits_signal():
    from ui.widgets.disk_card import DiskCard

    card = DiskCard(_snap())
    got: list[str] = []
    card.details_requested.connect(got.append)

    btn = card.findChild(QPushButton, "diskCardDetailsBtn")
    assert btn is not None, "кнопка «Подробности» не найдена на карточке"
    btn.click()

    assert got == ["/dev/sda"]


def test_disk_card_check_button_visible_on_caution():
    """При «Нужно внимание» CTA подменяется на резервную копию,
    но «Проверить сейчас» остаётся доступной вторичной кнопкой."""
    from ui.widgets.disk_card import DiskCard

    card = DiskCard(_snap(status="Caution"))
    btn = card.findChild(QPushButton, "diskCardCheckBtn")
    assert btn is not None
    assert card.current_action_key() == "backup_now"
    assert btn.isVisibleTo(card)
    # «Проверить сейчас» занимает слот главной кнопки (как на зелёных карточках).
    assert card.primary_button() is btn

    got: list[tuple[str, str]] = []
    card.action_requested.connect(lambda p, k: got.append((p, k)))
    btn.click()
    assert got == [("/dev/sda", "check_now")]


def test_disk_card_buttons_fit_fixed_width():
    """Все видимые кнопки карточки Caution умещаются в 380px сетки."""
    from ui.views.summary_view import GRID_CARD_WIDTH_PX
    from ui.widgets.disk_card import DiskCard

    card = DiskCard(_snap(status="Caution"))
    card.setFixedWidth(GRID_CARD_WIDTH_PX)
    card.show()
    QApplication.processEvents()
    try:
        for b in card.findChildren(QPushButton):
            if not b.isVisible():
                continue
            g = b.geometry()
            assert g.x() >= 0 and g.x() + g.width() <= card.width(), (
                f"{b.text()!r} вылезает за карточку: "
                f"{g.x()}..{g.x() + g.width()} > {card.width()}")
    finally:
        card.hide()


def test_disk_card_check_button_hidden_on_good():
    """При «Всё хорошо» вторичная кнопка не нужна — CTA и есть проверка."""
    from ui.widgets.disk_card import DiskCard

    card = DiskCard(_snap(status="Good"))
    btn = card.findChild(QPushButton, "diskCardCheckBtn")
    assert btn is not None
    assert not btn.isVisibleTo(card)


def test_summary_view_forwards_details_requested():
    from core.device_state_store import DeviceStateStore
    from ui.views.summary_view import SummaryView

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap()
    view = SummaryView(store)
    try:
        QApplication.processEvents()
        got: list[str] = []
        view.details_requested.connect(got.append)
        # Эмулируем клик по карточке напрямую через сигнал карточки.
        card = next(
            (w for w in view.findChildren(QPushButton)
             if w.objectName() == "diskCardDetailsBtn"),
            None,
        )
        assert card is not None, "кнопка «Подробности» отсутствует в сводке"
        card.click()
        assert got == ["/dev/sda"]
    finally:
        view.close()
        view.deleteLater()


# ---------------------------------------------------------------------------
# MainWindow wiring
# ---------------------------------------------------------------------------


def _make_window():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    snap = _snap("/dev/sda")
    store._devices[snap.path] = snap
    win._on_device_added(snap.path)
    QApplication.processEvents()
    return store, win


def test_details_view_opens_and_back_restores_summary():
    from ui.main_window import SEC_SUMMARY
    from ui.views.disk_details_view import DiskDetailsView
    from ui.views.summary_view import SummaryView

    _store, win = _make_window()
    try:
        win._show_disk_details("/dev/sda")
        QApplication.processEvents()

        details = win._stack.widget(SEC_SUMMARY)
        assert isinstance(details, DiskDetailsView)
        assert details._current_path == "/dev/sda"

        details.back_requested.emit()
        QApplication.processEvents()

        restored = win._stack.widget(SEC_SUMMARY)
        assert isinstance(restored, SummaryView)
        # После removeWidget стек выбирал соседний экран — должен вернуться.
        assert win._stack.currentWidget() is restored
    finally:
        win.close()
        win.deleteLater()


def test_details_action_routed_to_diagnostics_handler():
    """P1: кнопка вердикта подробностей идёт по контракту (action, device)."""
    from ui.main_window import SEC_SUMMARY, SEC_RECOVERY

    _store, win = _make_window()
    try:
        win._show_disk_details("/dev/sda")
        details = win._stack.widget(SEC_SUMMARY)
        # Вердикт "Good" → action "check" → Диагностика; "backup" → Recovery.
        details.action_requested.emit("backup", "/dev/sda")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_RECOVERY
    finally:
        win.close()
        win.deleteLater()


def test_details_device_syncs_with_selector():
    """P2: выбор диска в сайдбаре доезжает до открытых подробностей."""
    from ui.main_window import SEC_SUMMARY
    from ui.views.disk_details_view import DiskDetailsView

    store, win = _make_window()
    try:
        from core.device_state_store import DeviceSnapshot
        store._devices["/dev/sdb"] = _snap("/dev/sdb")
        win._on_device_added("/dev/sdb")
        QApplication.processEvents()

        win._show_disk_details("/dev/sda")
        assert isinstance(win._stack.widget(SEC_SUMMARY), DiskDetailsView)
        # Открытие подробностей sda синхронизирует сайдбар.
        assert win._current_device == "/dev/sda"

        # Переключение селектора на sdb доезжает до подробностей.
        win._select_device_in_sidebar("/dev/sdb")
        QApplication.processEvents()
        assert win._stack.widget(SEC_SUMMARY)._current_path == "/dev/sdb"
    finally:
        win.close()
        win.deleteLater()


def test_navigating_back_to_summary_hides_details():
    from ui.main_window import SEC_SUMMARY, SEC_HELP
    from ui.views.disk_details_view import DiskDetailsView
    from ui.views.summary_view import SummaryView

    _store, win = _make_window()
    try:
        win._show_disk_details("/dev/sda")
        assert isinstance(win._stack.widget(SEC_SUMMARY), DiskDetailsView)

        win.navigate_to_section(SEC_HELP)
        win.navigate_to_section(SEC_SUMMARY)
        QApplication.processEvents()

        assert isinstance(win._stack.widget(SEC_SUMMARY), SummaryView)
    finally:
        win.close()
        win.deleteLater()


def test_diagnostics_section_creates_by_type_view():
    from ui.main_window import SEC_DIAGNOSTICS
    from ui.views.diagnostics_by_type_view import DiagnosticsByTypeView

    _store, win = _make_window()
    try:
        win.navigate_to_section(SEC_DIAGNOSTICS)
        QApplication.processEvents()
        assert isinstance(win._stack.widget(SEC_DIAGNOSTICS), DiagnosticsByTypeView)
    finally:
        win.close()
        win.deleteLater()


def test_repair_surface_request_navigates_to_maintenance():
    from ui.main_window import SEC_DIAGNOSTICS, SEC_MAINTENANCE

    _store, win = _make_window()
    try:
        win.navigate_to_section(SEC_DIAGNOSTICS)
        QApplication.processEvents()
        view = win._stack.widget(SEC_DIAGNOSTICS)
        view.repair_surface_requested.emit("/dev/sda")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_MAINTENANCE
    finally:
        win.close()
        win.deleteLater()


def test_diagnostics_view_reachable_inside_details():
    """P1 из ревью W2.1: старый DiagnosticsView должен оставаться доступным."""
    from ui.views.disk_details_view import DiskDetailsView
    from ui.views.diagnostics_view import DiagnosticsView

    from core.device_state_store import DeviceStateStore

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap()
    view = DiskDetailsView(store)
    try:
        view.set_device("/dev/sda")
        section = view._sections.get("diagnostics")
        assert section is not None, "секция «Диагностика» отсутствует в подробностях"
        widget = section.content()
        if widget is None:
            section.set_expanded(True)
            widget = section.content()
        assert isinstance(widget, DiagnosticsView)
    finally:
        view.close()
        view.deleteLater()


# ---------------------------------------------------------------------------
# W3.4 wiring: «Восстановление данных» — hub → дочерние экраны
# ---------------------------------------------------------------------------


def test_recovery_section_is_hub():
    from ui.main_window import SEC_RECOVERY
    from ui.views.recovery_hub_view import RecoveryHubView

    _store, win = _make_window()
    try:
        win._nav_list.setCurrentRow(SEC_RECOVERY)
        QApplication.processEvents()
        assert isinstance(win._stack.widget(SEC_RECOVERY), RecoveryHubView)
    finally:
        win.close()
        win.deleteLater()


def test_recovery_tile_swaps_to_safe_copy_and_back():
    from ui.main_window import SEC_RECOVERY
    from ui.views.recovery_hub_view import RecoveryHubView
    from ui.views.safe_copy_view import SafeCopyView

    _store, win = _make_window()
    try:
        win._nav_list.setCurrentRow(SEC_RECOVERY)
        QApplication.processEvents()

        win._on_recovery_action("/dev/sda", "safe_copy")
        QApplication.processEvents()
        host = win._stack.widget(SEC_RECOVERY)
        assert host is win._recovery_child
        assert win._safe_copy_view is not None
        assert win._safe_copy_view.parent() is host

        # «← Восстановление данных» возвращает hub, view переживает host.
        win._hide_recovery_child()
        QApplication.processEvents()
        assert isinstance(win._stack.widget(SEC_RECOVERY), RecoveryHubView)
        assert win._safe_copy_view is not None
    finally:
        win.close()
        win.deleteLater()


def test_recovery_tile_fsck_opens_fs_repair():
    from ui.main_window import SEC_RECOVERY
    from ui.views.fs_repair_view import FSRepairView

    _store, win = _make_window()
    try:
        win._nav_list.setCurrentRow(SEC_RECOVERY)
        QApplication.processEvents()

        win._on_recovery_action("/dev/sda", "fsck")
        QApplication.processEvents()
        assert isinstance(win._fs_repair_view, FSRepairView)
        assert win._fs_repair_view.parent() is win._recovery_child
    finally:
        win.close()
        win.deleteLater()


def test_navigate_to_safe_copy_opens_child():
    from ui.views.safe_copy_view import SafeCopyView

    _store, win = _make_window()
    try:
        win.navigate_to_safe_copy("/dev/sda")
        QApplication.processEvents()
        assert isinstance(win._safe_copy_view, SafeCopyView)
    finally:
        win.close()
        win.deleteLater()


def test_recovery_child_visible_on_reopen():
    """Регрессия: после «← назад» child.hide() — повторное открытие плитки
    показывало пустую страницу (addWidget не снимает скрытость)."""
    from ui.main_window import SEC_RECOVERY

    _store, win = _make_window()
    try:
        win._nav_list.setCurrentRow(SEC_RECOVERY)
        QApplication.processEvents()
        win._on_recovery_action("/dev/sda", "fsck")
        QApplication.processEvents()
        assert not win._fs_repair_view.isHidden()

        win._hide_recovery_child()
        QApplication.processEvents()
        assert win._fs_repair_view.isHidden()  # побочный эффект hide_child

        win._on_recovery_action("/dev/sda", "fsck")
        QApplication.processEvents()
        assert not win._fs_repair_view.isHidden()
    finally:
        win.close()
        win.deleteLater()
