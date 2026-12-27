"""tests/test_report_view.py — ReportView (R4): отчёт о проверке в программе.

Вердикт с цветом и значком, сворачиваемые секции, блок «С прошлой проверки»,
кнопки действий с сигналом action_requested, доступность с клавиатуры.
"""
from __future__ import annotations

from PyQt6.QtWidgets import QApplication, QLabel

from core.check_explain import Explained, MetricLine, Section, explain
from ui.theme_helpers import semantic
from ui.widgets.report_view import ReportView, _VERDICT_STYLE

_app = QApplication.instance() or QApplication([])


def _row(kind="surface_scan", result="passed", metrics=None, **kw):
    row = {"id": 1, "serial": "Z0DEMO01", "device": "/dev/sda", "kind": kind,
           "result": result, "started_at": "2026-01-10T12:00:00+00:00",
           "poh": 5000, "source": "app", "model": "WD Blue 1TB",
           "size_bytes": 1_000_000_000_000, "connected": True,
           "metrics": metrics or {}}
    row.update(kw)
    return row


def _explained(verdict="ok", sections=None, **kw):
    ex = Explained(kind_title="Проверка поверхности", verdict=verdict,
                   verdict_title=kw.pop("verdict_title", "Итог"),
                   headline="", meaning="Смысл простыми словами.",
                   advice="Совет, что делать.", sections=sections or [])
    for k, v in kw.items():
        setattr(ex, k, v)
    return ex


def _labels(widget) -> str:
    return "\n".join(l.text() for l in widget.findChildren(QLabel))


# ---------------------------------------------------------------------------
# Пустое состояние и шапка
# ---------------------------------------------------------------------------

def test_clear_shows_pick_hint():
    view = ReportView()
    view.clear()
    assert "Выберите проверку слева" in _labels(view._body)


def test_header_shows_kind_disk_date_and_meaning():
    row = _row(metrics={"slow_blocks": 3, "bad_sectors": 0})
    view = ReportView()
    view.show_report(explain(row), row)
    text = _labels(view._body)
    assert "Проверка поверхности" in text
    assert "WD Blue 1TB" in text and "MO01" in text
    assert "2026-01-10" in text
    assert "Что это значит" in text and "Что делать" in text


def test_verdict_title_icon_and_color_each_verdict():
    cases = {"ok": "ok", "attention": "warn", "problem": "error",
             "incomplete": "info", "info": "info"}
    view = ReportView()
    for verdict, role in cases.items():
        ex = _explained(verdict, verdict_title=f"Итог-{verdict}")
        view.show_report(ex, _row())
        _app.processEvents()
        lab = view._verdict_label
        assert lab is not None
        # цвет — семантическая роль; слово и значок — всегда в тексте
        assert semantic(role) in lab.styleSheet()
        icon = _VERDICT_STYLE[verdict][0]
        assert icon in lab.text() and f"Итог-{verdict}" in lab.text()


def test_show_report_replaces_previous_content():
    view = ReportView()
    view.show_report(_explained("ok"), _row())
    _app.processEvents()
    view.show_report(_explained("attention", verdict_title="Есть замечания"),
                     _row())
    _app.processEvents()
    assert "Есть замечания" in view._verdict_label.text()


# ---------------------------------------------------------------------------
# Секции «Подробности»
# ---------------------------------------------------------------------------

def test_sections_with_notes_expanded_others_collapsed():
    secs = [
        Section("Хорошая", "ok", [MetricLine("П1", "0")]),
        Section("С замечаниями", "warn", [MetricLine("П2", "3")]),
        Section("Сломанная", "fail", [MetricLine("П3", "1")]),
        Section("Инфо", "info", [MetricLine("П4", "x")]),
    ]
    view = ReportView()
    view.show_report(_explained("problem", sections=secs), _row())
    got = {s.button().text(): s.is_expanded()
           for s in view._section_widgets}
    assert got["✓ Хорошая"] is False
    assert got["! С замечаниями"] is True
    assert got["✗ Сломанная"] is True
    assert got["ℹ Инфо"] is False


def test_metric_line_hint_gets_tooltip():
    secs = [Section("Блок", "warn", [
        MetricLine("Медленных участков", "3", state="warn",
                   hint="Что такое медленный участок")])]
    view = ReportView()
    view.show_report(_explained("attention", sections=secs), _row())
    tips = [l.toolTip() for l in view._body.findChildren(QLabel)]
    assert "Что такое медленный участок" in tips


# ---------------------------------------------------------------------------
# «С прошлой проверки»
# ---------------------------------------------------------------------------

def test_compare_block_hidden_without_previous():
    row = _row(metrics={"slow_blocks": 3, "bad_sectors": 0})
    view = ReportView()
    view.show_report(explain(row), row, None)
    assert view._compare_box.isHidden()


def test_compare_block_shows_worse_and_better():
    prev = _row(id=0, started_at="2025-12-01T10:00:00+00:00",
                metrics={"slow_blocks": 1, "bad_sectors": 2})
    row = _row(metrics={"slow_blocks": 3, "bad_sectors": 0})
    view = ReportView()
    view.show_report(explain(row), row, [prev])
    assert not view._compare_box.isHidden()
    text = _labels(view._compare_box)
    assert "С прошлой проверки" in text and "2025-12-01" in text
    assert "1 → 3" in text and "2 → 0" in text
    assert "▲ хуже" in text and "▼ лучше" in text


def test_compare_accepts_single_row_and_skips_empty_diff():
    prev = _row(id=0, metrics={"slow_blocks": 0, "bad_sectors": 0})
    row = _row(metrics={"slow_blocks": 0, "bad_sectors": 0})
    view = ReportView()
    # один дикт без списка; сравнение пустое (значения совпадают -> "same"
    # строки есть, но только по ключам с worse_if — same тоже выводится)
    view.show_report(explain(row), row, prev)
    text = _labels(view._compare_box)
    assert "С прошлой проверки" in text and "без изменений" in text
    _app.processEvents()
    # prev не того вида данных (metrics не пересекаются) -> блок скрыт
    view.show_report(explain(row), row, _row(id=0, metrics={"x": 1}))
    assert view._compare_box.isHidden()


# ---------------------------------------------------------------------------
# Панель действий
# ---------------------------------------------------------------------------

def test_repeat_disabled_when_disk_disconnected():
    view = ReportView()
    view.show_report(_explained(), _row(connected=False))
    assert not view._buttons["repeat"].isEnabled()


def test_repeat_enabled_when_disk_connected():
    view = ReportView()
    view.show_report(_explained(), _row())
    assert view._buttons["repeat"].isEnabled()


def test_repeat_disabled_for_kind_without_repeat_target():
    view = ReportView()
    view.show_report(_explained(), _row(kind="latency"))  # repeat_target == ""
    assert not view._buttons["repeat"].isEnabled()


def test_each_button_emits_its_action():
    view = ReportView()
    view.show_report(_explained(), _row())
    got: list[str] = []
    view.action_requested.connect(got.append)
    for key in ("browser", "pdf", "json", "copy", "repeat"):
        view._buttons[key].click()
    assert got == ["browser", "pdf", "json", "copy", "repeat"]


def test_buttons_have_accessible_names():
    view = ReportView()
    view.show_report(_explained(), _row())
    assert set(view._buttons) == {"browser", "pdf", "json", "copy", "repeat"}
    for btn in view._buttons.values():
        assert btn.accessibleName() == btn.text() and btn.text()


def test_reset_removes_action_buttons_from_body():
    """Регрессия: кнопочный ряд — вложенный layout, у него widget()==None.
    _reset обязан разобрать его рекурсивно, иначе кнопки оставались
    видимыми сиротами и рисовались поверх раскрытых секций."""
    from PyQt6.QtWidgets import QPushButton
    view = ReportView()
    view.show_report(_explained(), _row())
    view.show_report(_explained(), _row())
    view.show_report(_explained(), _row())
    buttons = [b for b in view._body.findChildren(QPushButton)]
    assert len(buttons) == 5
    assert sum(b.isVisibleTo(view._body) for b in buttons) == 5
