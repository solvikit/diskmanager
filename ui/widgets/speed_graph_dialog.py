"""ui/widgets/speed_graph_dialog.py — быстрый график скорости по диску.

Замер делает helper (speed-graph, только чтение); окно рисует кривую,
прошлый замер того же диска пунктиром и пишет итог в историю проверок.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    import pyqtgraph as pg
except Exception:  # noqa: BLE001 — без графиков показываем цифры
    pg = None

from core import check_recorder, privileged_helper
from core.check_explain import explain
from core.i18n import _
from core.maintenance_manager import CallWorker
from ui.theme_helpers import semantic
from ui.widgets import surface_scan_panel as _workers
from ui.widgets.status_line import StatusLine

logger = logging.getLogger(__name__)

_LEVEL = {"ok": "ok", "attention": "warn", "problem": "error"}


def _previous_points(device: str) -> list:
    try:
        rows = check_recorder._get_store().checks(device, "speed_graph", 1)
        return rows[0]["metrics"].get("points") or [] if rows else []
    except Exception:  # noqa: BLE001 — без истории график всё равно полезен
        logger.exception("speed graph: history is unavailable")
        return []


def _metrics(res: dict) -> dict:
    keys = ("min_mbps", "avg_mbps", "max_mbps", "access_ms", "errors",
            "points")
    return {**{k: res[k] for k in keys}, "dips_count": len(res["dips"])}


def _record(device: str, res) -> None:
    if not isinstance(res, dict) or not res.get("ok") or res.get("truncated"):
        return
    result = ("failed" if res["errors"]
              else "warning" if res["dips"] else "passed")
    check_recorder.record_check(device, "speed_graph", result, _metrics(res))


def _xy(points: list) -> tuple:
    return [p[0] / 1e9 for p in points], [p[1] for p in points]


class _GraphWorker(CallWorker):
    point = pyqtSignal(object)


class SpeedGraphDialog(QDialog):
    def __init__(self, device: str, snap=None, *,
                 helper_path: Optional[str] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._device = device
        self._helper_path = helper_path
        self._worker = None
        self._previous: list = []
        self._live: list = []
        self._curve = None
        model = getattr(snap, "model", "") or device
        self.setWindowTitle(_("Быстрый график скорости · {m} ({d})").format(
            m=model, d=Path(device).name))
        self.resize(760, 460)

        lay = QVBoxLayout(self)
        intro = QLabel(_("Программа читает 188 мест по всему диску. Около "
                         "минуты, ничего не записывает. Плохие места ищет "
                         "проверка поверхности, а не этот график."))
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {semantic('muted')};")
        lay.addWidget(intro)

        self._plot = None
        if pg is not None:
            self._plot = pg.PlotWidget()
            self._plot.setBackground(None)
            self._plot.showGrid(x=True, y=True, alpha=0.25)
            self._plot.setLabel("left", _("МБ/с"))
            self._plot.setLabel("bottom", _("Место на диске, ГБ"))
            self._plot.addLegend(offset=(-8, 8))
            self._plot.setMouseEnabled(x=False, y=False)
            self._plot.hideButtons()         # «A» в углу: масштаб и так весь
            self._plot.setMenuEnabled(False)  # меню pyqtgraph — на английском
            self._plot.setAccessibleName(_("График скорости чтения"))
            lay.addWidget(self._plot, 1)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setFixedHeight(12)
        lay.addWidget(self._progress)
        self._status = StatusLine(_("Итог замера скорости"))
        lay.addWidget(self._status)
        self._details = QLabel("")
        self._details.setWordWrap(True)
        lay.addWidget(self._details)

        buttons = QDialogButtonBox()
        self._again = QPushButton(_("Измерить снова"))
        self._again.clicked.connect(self.start)
        buttons.addButton(self._again, QDialogButtonBox.ButtonRole.ActionRole)
        close = QPushButton(_("Закрыть"))
        close.clicked.connect(self.reject)
        buttons.addButton(close, QDialogButtonBox.ButtonRole.RejectRole)
        lay.addWidget(buttons)

    def start(self) -> None:
        if self._worker is not None:
            return
        self._again.setEnabled(False)
        self._live = []
        self._progress.setRange(0, 0)       # ждём пароль и первую точку
        self._progress.setVisible(True)
        self._details.setText("")
        self._status.set_status("info", _("Измеряю скорость…"))
        self._previous = _previous_points(self._device)
        device, helper = self._device, self._helper_path
        w = _GraphWorker(lambda: privileged_helper.speed_graph_via_helper(
            device, on_point=w.point.emit, helper_path=helper,
            logger_in=logger))
        w.point.connect(self._on_point)
        # Окно можно закрыть раньше конца замера: поток держит общий реестр.
        _workers._LIVE_PANEL_WORKERS.add(w)
        _workers._hook_about_to_quit()
        w.finished.connect(lambda: _workers._LIVE_PANEL_WORKERS.discard(w))
        # История не зависит от окна: замер пишется, даже если его закрыли.
        w.done.connect(lambda res: _record(device, res))
        w.done.connect(self._on_done)
        self._worker = w
        w.start()

    def _on_point(self, data: dict) -> None:
        self._live.append(data["point"])
        self._progress.setRange(0, data["count"])
        self._progress.setValue(len(self._live))
        if self._plot is None:
            return
        if len(self._live) == 1:
            self._draw_curves()
            self._plot.setXRange(0, data["size"] / 1e9)
            self._plot.enableAutoRange(axis="y")
        self._curve.setData(*_xy(self._live))

    def _draw_curves(self) -> None:
        self._plot.clear()
        if self._previous:
            self._plot.plot(*_xy(self._previous), name=_("Прошлый замер"),
                            pen=pg.mkPen(semantic("muted"), width=1,
                                         style=Qt.PenStyle.DashLine))
        self._curve = self._plot.plot(name=_("Сейчас"), pen=pg.mkPen(
            semantic("info"), width=2))

    def _on_done(self, res) -> None:
        self._worker = None
        self._again.setEnabled(True)
        self._progress.setVisible(False)
        if not isinstance(res, dict) or not res.get("ok"):
            logger.warning("speed graph failed: %r", res)
            self._status.set_status(
                "error", _("Измерить не удалось: {e}").format(
                    e=(res.get("error") if isinstance(res, dict) else res)
                    or "—"))
            return
        self.show_result(res)

    def show_result(self, res: dict) -> None:
        ex = explain({"kind": "speed_graph", "metrics": _metrics(res)})
        if res.get("truncated"):
            self._status.set_status("warn", _(
                "Диск отвечает слишком медленно: измерена только часть. "
                "Скопируйте важные файлы и запустите проверку поверхности."))
        else:
            self._status.set_status(
                _LEVEL.get(ex.verdict, "info"),
                f"{ex.headline}. {ex.meaning} {ex.advice}")
        self._details.setText(" · ".join(
            f"{ln.label}: {ln.value}" for s in ex.sections for ln in s.lines))
        if self._plot is None:
            return
        self._draw_curves()
        points = res["points"]
        self._curve.setData(*_xy(points))
        marks = [points[i] for i in res["dips"]] \
            + [p for p in points if not p[1]]
        if marks:
            self._plot.plot(*_xy(marks), name=_("Провалы и ошибки"), pen=None,
                            symbol="o", symbolSize=8,
                            symbolBrush=semantic("error"))
        self._plot.setYRange(0, res["max_mbps"] * 1.1)
