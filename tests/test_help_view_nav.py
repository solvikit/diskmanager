"""Клик по теме оглавления скроллит правую панель к заголовку."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _view():
    from ui.views.help_view import HelpView
    v = HelpView()
    v.resize(900, 500)
    v.show()
    _app.processEvents()
    return v


class TestTocNavigation:
    def test_scrolls_to_later_topic(self):
        v = _view()
        try:
            sb = v._content.verticalScrollBar()
            assert v._toc.topLevelItemCount() >= 3
            # тема не из начала документа — скролл должен уехать от 0
            item = v._toc.topLevelItem(4)
            v._on_toc_activated(item, 0)
            _app.processEvents()
            assert sb.value() > 0
        finally:
            v.close()
            v.deleteLater()

    def test_first_topic_goes_to_top(self):
        v = _view()
        try:
            sb = v._content.verticalScrollBar()
            item = v._toc.topLevelItem(4)
            v._on_toc_activated(item, 0)
            _app.processEvents()
            v._on_toc_activated(v._toc.topLevelItem(0), 0)
            _app.processEvents()
            assert sb.value() < 20  # верх документа (небольшой отступ заголовка)
        finally:
            v.close()
            v.deleteLater()

    def test_land_on_own_heading_not_neighbour(self):
        # два разных заголовка — разные позиции скролла
        v = _view()
        try:
            sb = v._content.verticalScrollBar()
            v._on_toc_activated(v._toc.topLevelItem(4), 0)
            _app.processEvents()
            p4 = sb.value()
            v._on_toc_activated(v._toc.topLevelItem(6), 0)
            _app.processEvents()
            assert sb.value() > p4
        finally:
            v.close()
            v.deleteLater()
