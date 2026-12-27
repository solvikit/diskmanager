"""tests/test_check_history_view.py — раздел «История проверок» (R5).

Покрытие (по docs/CHECK_HISTORY_SCREEN_PLAN.md, задача R5):
- группировка списка по датам (Сегодня/Вчера/На этой неделе/месяцы),
  время подменено инъекцией ``view._now``;
- фильтры передаются в ``HistoryStore.all_checks`` с правильными kwargs;
- состояния 1.4: пустая база, «ничего не найдено», база недоступна;
- выбор строки открывает отчёт; ``select_check(id)`` выделяет и открывает;
- узкое окно (<900 px): отчёт вместо списка с «← К списку»;
- ``repeat_requested(device, kind)``; «не подключён» без живого серийника.
"""
from __future__ import annotations

import datetime
import json
import sqlite3

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel

_app = QApplication.instance() or QApplication([])

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.history_store import HistoryStore
from ui.views.check_history_view import CheckHistoryView, _MORE_TAG


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store(tmp_path) -> HistoryStore:
    store = HistoryStore(db_path=tmp_path / "history.db")
    store.open()
    return store


def _insert_check(db_path, serial="SN1", device="/dev/sda",
                  kind="surface_scan",
                  started_at="2026-12-20T12:00:00+00:00",
                  result="passed", metrics=None, source="app",
                  model=None):
    """Строка device_checks с точным started_at (как в test_history_store)."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """INSERT INTO device_checks
           (serial, device, kind, started_at, result, poh, host_id,
            source, dedupe, metrics_json)
           VALUES (?, ?, ?, ?, ?, NULL, '', ?, NULL, ?)""",
        (serial, device, kind, started_at, result, source,
         json.dumps(metrics or {})))
    if model is not None:
        conn.execute(
            """INSERT OR REPLACE INTO disk_info
               (serial, model, size_bytes, updated_at)
               VALUES (?, ?, NULL, '2026-01-01T00:00:00+00:00')""",
            (serial, model))
    conn.commit()
    conn.close()


def _local_iso(d: datetime.date, hour: int = 12) -> str:
    """ISO-строка, которая по местному времени приходится на дату *d*."""
    return datetime.datetime(d.year, d.month, d.day, hour, 0).astimezone(
        datetime.timezone.utc).isoformat()


def _dev_store(*snaps: DeviceSnapshot) -> DeviceStateStore:
    store = DeviceStateStore()
    for s in snaps:
        store._devices[s.path] = s
    return store


def _default_devices() -> DeviceStateStore:
    return _dev_store(DeviceSnapshot(path="/dev/sda", serial="SN1",
                                     model="WD Blue 1TB"))


def _make_view(tmp_path, store=None, devices=None):
    store = store if store is not None else _make_store(tmp_path)
    devices = devices if devices is not None else _default_devices()
    return CheckHistoryView(store, devices), store


def _first_result_item(view):
    for i in range(view._list.count()):
        item = view._list.item(i)
        if isinstance(item.data(Qt.ItemDataRole.UserRole), int):
            return item
    return None


def _header_texts(view) -> list[str]:
    return [view._list.item(i).text()
            for i in range(view._list.count())
            if view._list.item(i).data(Qt.ItemDataRole.UserRole) is None]


def _labels(widget) -> str:
    return "\n".join(l.text() for l in widget.findChildren(QLabel))


def _row(cid=1, serial="SN1", device="/dev/sda", kind="surface_scan",
         result="passed", started_at="2026-12-20T12:00:00+00:00",
         metrics=None, source="app", model="WD Blue 1TB", **kw):
    row = {"id": cid, "serial": serial, "device": device, "kind": kind,
           "result": result, "started_at": started_at, "poh": None,
           "source": source, "model": model, "metrics": metrics or {}}
    row.update(kw)
    return row


class FakeHistory:
    """Минимальный двойник HistoryStore: записывает kwargs all_checks."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.calls: list[dict] = []

    def all_checks(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("serial") or kwargs.get("kind") \
                or kwargs.get("only_issues") or kwargs.get("since_iso"):
            return []  # фильтр «ничего не нашёл»
        return list(self.rows)

    def check_by_id(self, check_id):
        return next((r for r in self.rows if r.get("id") == check_id), None)

    def previous_check(self, row):
        return None


# ---------------------------------------------------------------------------
# Группировка по датам
# ---------------------------------------------------------------------------

def test_group_headers_today_yesterday_week_months(tmp_path):
    db = tmp_path / "history.db"
    today = datetime.date(2026, 12, 26)
    view, _store = _make_view(tmp_path)
    _insert_check(db, started_at=_local_iso(today))
    _insert_check(db, started_at=_local_iso(today - datetime.timedelta(days=1)))
    _insert_check(db, started_at=_local_iso(today - datetime.timedelta(days=3)))
    _insert_check(db, started_at=_local_iso(datetime.date(2026, 12, 5)))
    _insert_check(db, started_at=_local_iso(datetime.date(2026, 11, 10)))
    view._now = lambda: datetime.datetime(
        2026, 12, 26, 15, 0, tzinfo=datetime.timezone.utc)
    view.refresh()
    assert _header_texts(view) == [
        "Сегодня", "Вчера", "На этой неделе", "Декабрь 2026", "Ноябрь 2026"]


def test_group_headers_are_not_selectable(tmp_path):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db")
    view.refresh()
    header = next(view._list.item(i) for i in range(view._list.count())
                  if view._list.item(i).data(Qt.ItemDataRole.UserRole) is None)
    assert not (header.flags() & Qt.ItemFlag.ItemIsSelectable)


# ---------------------------------------------------------------------------
# Фильтры
# ---------------------------------------------------------------------------

def test_filters_reach_all_checks(tmp_path):
    fake = FakeHistory([
        _row(model="WD Blue 1TB"),
        _row(cid=2, serial="SN2", device="/dev/sdb", kind="benchmark",
             model="Samsung T7"),
    ])
    view, _store = _make_view(tmp_path, store=fake, devices=_dev_store())
    idx = view._disk_combo.findData("SN2")
    assert idx > 0
    view._disk_combo.setCurrentIndex(idx)
    view._issues_box.setChecked(True)
    view._period_combo.setCurrentIndex(2)  # «Неделя»
    last = fake.calls[-1]
    assert last["serial"] == "SN2"
    assert last["only_issues"] is True
    assert last["since_iso"]
    assert last["limit"] == 500


def test_set_filter_passes_serial_and_kind(tmp_path):
    fake = FakeHistory([_row(), _row(cid=2, kind="benchmark")])
    view, _store = _make_view(tmp_path, store=fake, devices=_dev_store())
    view.set_filter(serial="SN1", kind="benchmark")
    last = fake.calls[-1]
    assert last["serial"] == "SN1"
    assert last["kind"] == "benchmark"


def test_kind_combo_groups_by_category(tmp_path):
    fake = FakeHistory([
        _row(kind="surface_scan"),          # check
        _row(cid=2, kind="recovery"),       # action
    ])
    view, _store = _make_view(tmp_path, store=fake, devices=_dev_store())
    kinds = [view._kind_combo.itemData(i)
             for i in range(view._kind_combo.count())]
    assert "surface_scan" in kinds and "recovery" in kinds
    # действие идёт после проверки, между ними — отключённый заголовок группы
    i_check = kinds.index("surface_scan")
    i_action = kinds.index("recovery")
    assert i_check < i_action
    header_item = view._kind_combo.model().item(i_action - 1)
    assert header_item is not None and not header_item.isEnabled()


# ---------------------------------------------------------------------------
# Состояния экрана (раздел 1.4)
# ---------------------------------------------------------------------------

def test_empty_db_shows_empty_state(tmp_path):
    view, _store = _make_view(tmp_path)
    assert view._stack.currentWidget() is view._page_empty
    assert "Проверок пока нет" in view._empty_label.text()
    assert view._empty_btn.text() == "Проверить диск"
    assert view._empty_btn.accessibleName()


def test_empty_state_button_emits_repeat(tmp_path):
    view, _store = _make_view(tmp_path)
    got = []
    view.repeat_requested.connect(lambda d, k: got.append((d, k)))
    view._empty_btn.click()
    assert got == [("", "")]


def test_filter_no_results_shows_notfound_and_reset(tmp_path):
    fake = FakeHistory([_row()])
    view, _store = _make_view(tmp_path, store=fake, devices=_dev_store())
    view.set_filter(kind="surface_scan")
    assert view._stack.currentWidget() is view._page_notfound
    assert "Ничего не найдено" in _labels(view._page_notfound)
    # «Сбросить фильтры» возвращает список
    view._notfound_btn.click()
    assert view._stack.currentWidget() is view._content_page
    assert view._kind_combo.currentData() is None
    assert len(view._rows) == 1


def test_db_unavailable_shows_error_state(tmp_path):
    store = HistoryStore(db_path=tmp_path / "closed.db")  # open() не вызван
    view, _store = _make_view(tmp_path, store=store)
    assert view._stack.currentWidget() is view._page_error
    text = _labels(view._page_error)
    assert "Не удалось открыть историю проверок" in text
    assert "closed.db" in text
    # «Повторить» перезапускает refresh — база открылась
    store.open()
    _insert_check(tmp_path / "closed.db")
    view._error_btn.click()
    assert view._stack.currentWidget() is view._content_page
    assert len(view._rows) == 1


# ---------------------------------------------------------------------------
# Список и отчёт
# ---------------------------------------------------------------------------

def test_result_item_lines(tmp_path):
    view, _store = _make_view(
        tmp_path,
        devices=_dev_store(DeviceSnapshot(path="/dev/sda",
                                          serial="Z0DEMO01")))
    _insert_check(tmp_path / "history.db", serial="Z0DEMO01",
                  model="WD Blue 1TB",
                  metrics={"slow_blocks": 3, "bad_sectors": 0,
                           "total_blocks": 100, "duration_s": 9660})
    view.refresh()
    w = view._list.itemWidget(_first_result_item(view))
    text = _labels(w)
    assert "Проверка поверхности" in text      # kind_title жирным
    assert "WD Blue 1TB" in text and "MO01" in text
    assert "Медленных участков: 3" in text     # headline расшифровки
    assert "2 ч 41 мин" in text                # длительность
    assert ":" in w._time.text()               # время справа


def test_disk_source_row_shows_tilde_before_time(tmp_path):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db", kind="selftest_short",
                  source="disk")
    view.refresh()
    w = view._list.itemWidget(_first_result_item(view))
    assert w._time.text().startswith("~")


def test_selecting_row_shows_report(tmp_path, monkeypatch):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db",
                  metrics={"slow_blocks": 3, "bad_sectors": 0})
    view.refresh()
    spy = []
    monkeypatch.setattr(view._report, "show_report",
                        lambda *a, **k: spy.append(a))
    view._list.setCurrentItem(_first_result_item(view))
    assert spy
    explained, row = spy[0][0], spy[0][1]
    assert row["kind"] == "surface_scan"
    assert explained.kind_title == "Проверка поверхности"


def test_select_check_selects_and_opens(tmp_path, monkeypatch):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db", kind="surface_scan",
                  started_at="2026-12-20T12:00:00+00:00")
    _insert_check(tmp_path / "history.db", kind="benchmark",
                  started_at="2026-12-21T12:00:00+00:00")
    view.refresh()
    spy = []
    monkeypatch.setattr(view._report, "show_report",
                        lambda *a, **k: spy.append(a))
    cid = view._rows[0]["id"]  # самая свежая запись (benchmark)
    view.select_check(cid)
    assert spy
    assert view._list.currentItem().data(Qt.ItemDataRole.UserRole) == cid


def test_previous_row_passed_to_report(tmp_path, monkeypatch):
    db = tmp_path / "history.db"
    view, _store = _make_view(tmp_path)
    _insert_check(db, started_at="2026-12-01T12:00:00+00:00",
                  metrics={"slow_blocks": 1, "bad_sectors": 0})
    _insert_check(db, started_at="2026-12-20T12:00:00+00:00",
                  metrics={"slow_blocks": 3, "bad_sectors": 0})
    view.refresh()
    spy = []
    monkeypatch.setattr(view._report, "show_report",
                        lambda *a, **k: spy.append(a))
    view._list.setCurrentItem(_first_result_item(view))
    compare_rows = spy[0][2]
    assert len(compare_rows) == 1
    assert compare_rows[0]["started_at"].startswith("2026-12-01")


# ---------------------------------------------------------------------------
# Узкий режим
# ---------------------------------------------------------------------------

def test_narrow_mode_hides_report_and_shows_back_button(tmp_path):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db")
    view.refresh()
    view.resize(850, 600)                      # < 900 px
    assert view._report_panel.isHidden()
    assert not view._list_panel.isHidden()
    # выбор строки — отчёт поверх списка с «← К списку»
    view._list.setCurrentItem(_first_result_item(view))
    assert not view._report_panel.isHidden()
    assert view._list_panel.isHidden()
    assert not view._back_btn.isHidden()
    assert "К списку" in view._back_btn.text()
    view._back_btn.click()
    assert view._report_panel.isHidden()
    assert not view._list_panel.isHidden()


def test_wide_mode_shows_splitter(tmp_path):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db")
    view.refresh()
    view.resize(850, 600)
    view._list.setCurrentItem(_first_result_item(view))
    view.resize(1200, 600)                     # обратно в широкий режим
    assert not view._list_panel.isHidden()
    assert not view._report_panel.isHidden()
    assert view._back_btn.isHidden()


# ---------------------------------------------------------------------------
# Действия отчёта
# ---------------------------------------------------------------------------

def test_repeat_action_emits_device_and_kind(tmp_path):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db", kind="surface_scan")
    view.refresh()
    view._list.setCurrentItem(_first_result_item(view))
    got = []
    view.repeat_requested.connect(lambda d, k: got.append((d, k)))
    view._report.action_requested.emit("repeat")
    assert got == [("/dev/sda", "surface_scan")]


def test_browser_action_calls_report_actions(tmp_path, monkeypatch):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db")
    view.refresh()
    view._list.setCurrentItem(_first_result_item(view))
    seen = []
    import ui.report_actions as ra
    monkeypatch.setattr(ra, "open_in_browser",
                        lambda html, fn: seen.append((html, fn)))
    view._report.action_requested.emit("browser")
    assert seen and seen[0][0].startswith("<!DOCTYPE html>")
    assert seen[0][1].endswith(".html")


def test_copy_action_puts_text(tmp_path, monkeypatch):
    view, _store = _make_view(tmp_path)
    _insert_check(tmp_path / "history.db")
    view.refresh()
    view._list.setCurrentItem(_first_result_item(view))
    seen = []
    import ui.report_actions as ra
    monkeypatch.setattr(ra, "copy_text", seen.append)
    view._report.action_requested.emit("copy")
    assert seen and "Проверка поверхности" in seen[0]


# ---------------------------------------------------------------------------
# connected / «не подключён»
# ---------------------------------------------------------------------------

def test_disconnected_disk_marked_in_row_and_item(tmp_path):
    view, _store = _make_view(tmp_path, devices=_dev_store())  # пусто
    _insert_check(tmp_path / "history.db", serial="GONE1", model="Old Disk")
    view.refresh()
    assert view._rows[0]["connected"] is False
    w = view._list.itemWidget(_first_result_item(view))
    assert "не подключён" in _labels(w)


def test_connected_disk_shows_serial_tail(tmp_path):
    view, _store = _make_view(
        tmp_path,
        devices=_dev_store(DeviceSnapshot(path="/dev/sdb",
                                          serial="Z0DEMO01")))
    _insert_check(tmp_path / "history.db", serial="Z0DEMO01",
                  model="WD Blue 1TB")
    view.refresh()
    assert view._rows[0]["connected"] is not False
    w = view._list.itemWidget(_first_result_item(view))
    text = _labels(w)
    assert "MO01" in text and "не подключён" not in text


def test_empty_serial_compared_by_device_path(tmp_path):
    # строка без серийника: connected по совпадению device-пути
    devs = _dev_store(DeviceSnapshot(path="/dev/sdz", serial="OTHER"))
    view, _store = _make_view(tmp_path, devices=devs)
    _insert_check(tmp_path / "history.db", serial="", device="/dev/sdz")
    view.refresh()
    assert view._rows[0]["connected"] is not False


# ---------------------------------------------------------------------------
# «Показать ещё»
# ---------------------------------------------------------------------------

def test_show_more_appends_next_page(tmp_path):
    db = tmp_path / "history.db"
    view, _store = _make_view(tmp_path)
    for i in range(3):
        _insert_check(db, started_at=f"2026-12-{20 - i:02d}T12:00:00+00:00")
    view._limit = 2
    view.refresh()
    more = next(view._list.item(i) for i in range(view._list.count())
                if view._list.item(i).data(Qt.ItemDataRole.UserRole)
                == _MORE_TAG)
    view._on_item_clicked(more)
    assert len(view._rows) == 3
    assert all(view._list.item(i).data(Qt.ItemDataRole.UserRole) != _MORE_TAG
               for i in range(view._list.count()))


# ---------------------------------------------------------------------------
# Автообновление не мешает читать
# ---------------------------------------------------------------------------

def _seven_rows(tmp_path):
    for i in range(7):
        _insert_check(tmp_path / "history.db",
                      started_at=f"2026-12-{10 + i}T12:00:00+00:00")


def test_auto_refresh_keeps_list_after_back_in_narrow_mode(tmp_path):
    view, _store = _make_view(tmp_path)
    _seven_rows(tmp_path)
    view.resize(600, 500)
    view.refresh()
    view._on_item_clicked(_first_result_item(view))
    view._back_to_list()
    _insert_check(tmp_path / "history.db",
                  started_at="2026-12-19T12:00:00+00:00")
    view._auto_refresh()
    assert not view._narrow_report
    assert not view._list_panel.isHidden()


def test_auto_refresh_keeps_selection_on_second_page(tmp_path):
    view, _store = _make_view(tmp_path)
    _seven_rows(tmp_path)
    view._limit = 3
    view.refresh()
    more = view._list.item(view._list.count() - 1)
    view._on_item_clicked(more)
    last = view._rows[-1]["id"]
    assert view._select_in_list(last)
    view.refresh()
    assert view._current_row["id"] == last
    assert len(view._rows) == 6


def test_auto_refresh_without_news_does_not_rebuild(tmp_path, monkeypatch):
    view, _store = _make_view(tmp_path)
    _seven_rows(tmp_path)
    view.refresh()
    monkeypatch.setattr(view, "_populate", lambda *a, **k: 1 / 0)
    view._auto_refresh()


def test_today_filter_starts_at_local_midnight(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("TZ", "Asia/Almaty")
    time.tzset()
    try:
        view, _store = _make_view(tmp_path)
        view._now = lambda: datetime.datetime(
            2026, 12, 25, 21, 0, tzinfo=datetime.timezone.utc)
        view._period_combo.setCurrentIndex(
            view._period_combo.findData("today"))
        # местное 26 декабря 02:00 → полночь = 25 декабря 19:00 UTC
        assert view._current_filters()["since_iso"] == \
            "2026-12-25T19:00:00+00:00"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_support_json_has_disk_data_only_for_connected_full_check(
        tmp_path, monkeypatch):
    import core.diagnostic_bundle as db
    calls = []
    monkeypatch.setattr(db, "build_bundle",
                        lambda path, **kw: calls.append(path) or b"zip")
    view, _store = _make_view(tmp_path)
    assert view._support_bundle(
        _row(kind="full_check", device="/dev/old")) == b"zip"
    assert calls == ["/dev/sda"]          # путь подключённого диска
    assert view._support_bundle(_row(kind="surface_scan")) is None
    assert view._support_bundle(_row(kind="full_check", serial="X")) is None


def test_copy_shows_confirmation(tmp_path, monkeypatch):
    from ui import report_actions
    monkeypatch.setattr(report_actions, "copy_text", lambda t: None)
    view, _store = _make_view(tmp_path)
    view._show_row(_row())
    view._on_action("copy")
    assert not view._copied.isHidden()
    assert view._copied.text() == "Скопировано"


# ---------------------------------------------------------------------------
# Время с датой в строке списка
# ---------------------------------------------------------------------------

def test_time_text_today_shows_only_time(monkeypatch):
    from ui.views import check_history_view as chv
    now = chv._default_now()
    row = _row(started_at=now.astimezone(
        datetime.timezone.utc).isoformat())
    monkeypatch.setattr(chv, "_default_now", lambda: now)
    assert chv._time_text(row) == now.astimezone().strftime("%H:%M")


def test_time_text_older_shows_date_and_time():
    from ui.views import check_history_view as chv
    row = _row(started_at="2026-06-15T16:36:00+00:00")
    t = chv._time_text(row)
    assert t.endswith(datetime.datetime.fromisoformat(
        row["started_at"]).astimezone().strftime("%H:%M"))
    assert "15.06" in t


def test_time_text_disk_source_keeps_tilde():
    from ui.views import check_history_view as chv
    row = _row(started_at="2026-06-15T16:36:00+00:00", source="disk")
    assert chv._time_text(row).startswith("~")


def test_time_text_empty_on_bad_date():
    from ui.views import check_history_view as chv
    assert chv._time_text(_row(started_at="битая")) == ""
