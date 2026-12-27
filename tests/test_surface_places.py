"""Сравнение мест на поверхности между двумя проверками."""
from __future__ import annotations

from core import surface_places
from core.check_explain import explain, places_section

GB = 10 ** 9


def _row(slow, bad=()):
    return {"kind": "surface_scan", "result": "passed", "metrics": {
        "slow_blocks": len(slow), "bad_sectors": len(bad), "total_blocks": 100,
        "places": surface_places.pack(list(slow), list(bad))}}


def test_places_stayed_gone_and_new():
    now, prev = _row([1 * GB, 3 * GB]), _row([1 * GB, 2 * GB])
    lines = {ln.label: ln for ln in places_section(explain(now), prev).lines}
    assert lines["Остались медленными"].value == "1: 1.0 ГБ"
    assert lines["Стали нормальными"].value == "1: 2.0 ГБ"
    assert lines["Появились новые медленные"].value == "1: 3.0 ГБ"
    assert lines["Появились новые медленные"].state == "warn"


def test_no_section_for_old_records_without_places():
    old = {"kind": "surface_scan", "metrics": {"slow_blocks": 2}}
    assert places_section(explain(_row([GB])), old) is None
    assert places_section(explain(old), _row([GB])) is None


def test_too_many_places_are_not_stored():
    assert surface_places.pack(list(range(surface_places.PLACES_MAX + 1)), []) == []


def test_report_screen_and_file_show_places():
    from PyQt6.QtWidgets import QApplication, QLabel

    from core import check_report
    from ui.widgets.report_view import ReportView

    app = QApplication.instance() or QApplication([])
    now, prev = _row([GB]), _row([2 * GB])
    for row in (now, prev):
        row["started_at"] = "2026-01-10T12:00:00+00:00"
    view = ReportView()
    view.show_report(explain(now), now, [prev])
    assert "Стали нормальными" in [w.text() for w in view.findChildren(QLabel)]
    for simple in (True, False):
        html = check_report.to_html(explain(now), now, prev, simple=simple)
        assert "Стали нормальными" in html
    assert app


def test_slow_block_that_became_unreadable_is_not_normal():
    """Плохой сектор лежит внутри бывшего медленного участка."""
    block = 1 << 20
    now, prev = _row([], bad=[5 * block + 512 * 7]), _row([5 * block, 9 * block])
    lines = {ln.label: ln for ln in places_section(explain(now), prev).lines}
    assert lines["Стали нормальными"].value.startswith("1: ")
    assert lines["Новые нечитаемые секторы"].state == "fail"


def test_old_records_of_4k_disk_are_not_compared():
    """В старых записях без block адреса дисков 4Kn посчитаны неверно."""
    now, old = _row([GB]), _row([GB])
    now["metrics"]["places"][0]["block"] = 8 << 20
    del old["metrics"]["places"][0]["block"]
    assert places_section(explain(now), old) is None


def test_places_use_512_byte_units_on_4k_disks():
    """lba в записях helper — по 512 байт и на дисках с сектором 4096."""
    from types import SimpleNamespace

    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    panel = SimpleNamespace(_scan_slow=[16384], _scan_bad=[16392],
                            _scan_block_bytes=2048 * 4096)
    place = SurfaceScanPanel._places(panel)[0]
    assert place == {"slow": [16384 * 512], "bad": [16392 * 512],
                     "block": 2048 * 4096}
