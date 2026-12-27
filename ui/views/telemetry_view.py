"""ui/views/telemetry_view.py — Statistics / Telemetry view (read-only).

Live polling from /proc/diskstats + /sys/block/* + SMART temperature.
In-memory ring buffer via core.telemetry_buffer.
Displays: temperature, read/write MB/s, IOPS, utilization and history.

Realtime charts use pyqtgraph backend (preferred for PyQt6 desktop telemetry).
If pyqtgraph is unavailable, the view falls back to table/metrics mode.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.i18n import _
from ui.theme_helpers import themed, semantic

logger = logging.getLogger(__name__)

try:
    import pyqtgraph as pg
except Exception:  # pragma: no cover - optional runtime backend
    pg = None

_POLL_INTERVAL_MS = 2000   # 2 seconds
_POLL_MIN_MS = 1000        # 1 second
_POLL_MAX_MS = 5000        # 5 seconds (UI/UX contract for telemetry)
_DEFAULT_HISTORY_LENGTH = 10
_DEFAULT_CHART_WINDOW_S = 60.0
_CACHE_SERIES_POINTS = 120
_CACHE_THROTTLE_DEVICES_THRESHOLD = 12
_CACHE_FLUSH_INTERVAL_NORMAL_S = 1.0
_CACHE_FLUSH_INTERVAL_HIGH_SCALE_S = 5.0
_CACHE_PATH = Path.home() / ".local" / "share" / "diskmanager" / "telemetry_last.json"


class TelemetryView(QWidget):
    """Live telemetry panel — read-only, polling /proc/diskstats."""

    def __init__(self, store: DeviceStateStore, app_cfg=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._current_path: Optional[str] = None
        self._prev_stats: Optional[dict] = None
        self._prev_ts: float = 0.0
        self._loader_step: int = 0
        self._bg_prev_stats: dict[str, dict] = {}
        self._bg_prev_ts: dict[str, float] = {}
        self._last_cache_flush_ts: float = 0.0

        # Realtime chart series
        self._t: list[float] = []
        self._read_mbps_s: list[float] = []
        self._write_mbps_s: list[float] = []
        self._read_iops_s: list[float] = []
        self._write_iops_s: list[float] = []
        self._temp_s: list[float] = []
        self._util_s: list[float] = []

        self._build_ui()
        self._cache = self._load_cache()

        interval_ms = _POLL_INTERVAL_MS
        if app_cfg is not None:
            try:
                # Telemetry uses its own responsive cadence; do not inherit
                # very large SMART monitoring intervals directly.
                configured_s = int(app_cfg.get("monitoring", "interval_seconds"))
                interval_ms = configured_s * 1000
            except Exception as _exc:
                logger.debug("__init__: %s", _exc)
        interval_ms = max(_POLL_MIN_MS, min(_POLL_MAX_MS, interval_ms))

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(interval_ms)
        self._poll_timer.timeout.connect(self._poll)
        self._warm_cache_timer = QTimer(self)
        self._warm_cache_timer.setInterval(interval_ms)
        self._warm_cache_timer.timeout.connect(self._warm_cache_all_devices)
        self._warm_cache_timer.start()

        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        title = QLabel(themed(
            f"<b>{_('Телеметрия устройства')}</b>  <span style='color:#7f8c8d;font-size:11px;'>"
            f"({_('источники')}: /proc/diskstats, /sys/block, SMART)</span>"
        ))
        title.setWordWrap(True)
        root.addWidget(title)

        self._status_label = QLabel(_("Ожидание устройства..."))
        self._status_label.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        root.addWidget(self._status_label)

        # Live metrics grid
        metrics_box = QGroupBox(_("Текущие показатели"))
        metrics_layout = QHBoxLayout(metrics_box)

        self._metrics: dict[str, QLabel] = {}
        for key, label in [
            ("read_mbps",  _("Чтение")),
            ("write_mbps", _("Запись")),
            ("read_iops",  _("IOPS чтение")),
            ("write_iops", _("IOPS запись")),
            ("temp",       _("Температура")),
            ("util",       _("Утилизация")),
        ]:
            col = QVBoxLayout()
            lbl_key = QLabel(label)
            lbl_key.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_key.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
            metric_hints = {
                "read_mbps": _("Скорость чтения, MB/s = Δread_sectors × 512 / (Δt × 1e6)"),
                "write_mbps": _("Скорость записи, MB/s = Δwrite_sectors × 512 / (Δt × 1e6)"),
                "read_iops": _("Операции чтения в секунду: IOPS = Δread_ios / Δt"),
                "write_iops": _("Операции записи в секунду: IOPS = Δwrite_ios / Δt"),
                "temp": _("Текущая температура устройства из SMART (если доступна)"),
                "util": _("Занятость устройства: Util % = (Δio_ticks/1000)/Δt × 100, ограничено 0..100"),
            }
            lbl_key.setToolTip(metric_hints.get(key, ""))
            lbl_val = QLabel("—")
            lbl_val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_val.setStyleSheet(themed("font-size: 20px; font-weight: bold; color: #2c3e50;"))
            lbl_val.setToolTip(metric_hints.get(key, ""))
            col.addWidget(lbl_key)
            col.addWidget(lbl_val)
            metrics_layout.addLayout(col)
            self._metrics[key] = lbl_val

        root.addWidget(metrics_box)

        expl = QLabel(
            _("Пояснение: показатели считаются по дельте счётчиков `/proc/diskstats` между двумя опросами. "
              "Температура берётся из последнего SMART-снимка устройства. "
              "Утилизация — это занятость диска в процентах за интервал опроса.")
        )
        expl.setWordWrap(True)
        expl.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        root.addWidget(expl)
        legend = QGroupBox(_("Что означают параметры"))
        legend_layout = QVBoxLayout(legend)
        legend_lbl = QLabel(
            _("• Чтение/Запись (MB/s) — текущая скорость передачи данных.\n"
              "• IOPS чт./зап. — количество операций ввода-вывода в секунду.\n"
              "• Температура — текущая температура диска из SMART.\n"
              "• Утилизация (%) — насколько диск был занят работой за интервал опроса.")
        )
        legend_lbl.setWordWrap(True)
        legend_lbl.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        legend_layout.addWidget(legend_lbl)
        root.addWidget(legend)

        # Realtime charts
        charts_box = QGroupBox(_("Графики в реальном времени"))
        charts_layout = QVBoxLayout(charts_box)
        charts_layout.setSpacing(8)

        self._charts_enabled = pg is not None
        if self._charts_enabled:
            # Custom axis item for time formatting
            class TimeAxisItem(pg.AxisItem):
                def __init__(self, orientation='bottom'):
                    super().__init__(orientation)

                def tickStrings(self, values, scale, spacing):
                    strings = []
                    last_label = None
                    for v in values:
                        try:
                            dt = datetime.datetime.fromtimestamp(v)
                        except Exception:
                            strings.append("")
                            continue
                        # Dense telemetry may generate several points within one second.
                        # Show milliseconds there, otherwise axis labels look "stuck".
                        if spacing < 1:
                            label = dt.strftime("%H:%M:%S.%f")[:-3]
                        elif spacing < 60:
                            label = dt.strftime("%H:%M:%S")
                        else:
                            label = dt.strftime("%H:%M")
                        if label == last_label:
                            strings.append("")
                        else:
                            strings.append(label)
                        last_label = label
                    return strings

            pg.setConfigOptions(antialias=True)

            row1 = QHBoxLayout()
            row2 = QHBoxLayout()

            self._plot_bw = pg.PlotWidget(title=_("Скорость (MB/s)"))
            self._plot_bw.showGrid(x=True, y=True, alpha=0.25)
            self._plot_bw.setLabel("left", "MB/s")
            self._plot_bw.setAxisItems({'bottom': TimeAxisItem('bottom')})
            self._plot_bw.addLegend(offset=(8, 8))
            self._curve_read_bw = self._plot_bw.plot(pen=pg.mkPen(semantic("info"), width=2), name=_("Чтение"))
            self._curve_write_bw = self._plot_bw.plot(pen=pg.mkPen(semantic("warn"), width=2), name=_("Запись"))
            row1.addWidget(self._plot_bw)

            self._plot_iops = pg.PlotWidget(title=_("IOPS"))
            self._plot_iops.showGrid(x=True, y=True, alpha=0.25)
            self._plot_iops.setLabel("left", "IOPS")
            self._plot_iops.setAxisItems({'bottom': TimeAxisItem('bottom')})
            self._plot_iops.addLegend(offset=(8, 8))
            self._curve_read_iops = self._plot_iops.plot(pen=pg.mkPen(semantic("ok"), width=2), name=_("IOPS чтение"))
            self._curve_write_iops = self._plot_iops.plot(pen=pg.mkPen(semantic("error"), width=2), name=_("IOPS запись"))
            row1.addWidget(self._plot_iops)

            self._plot_temp = pg.PlotWidget(title=_("Температура (°C)"))
            self._plot_temp.showGrid(x=True, y=True, alpha=0.25)
            self._plot_temp.setLabel("left", _("Температура, °C"))
            self._plot_temp.setAxisItems({'bottom': TimeAxisItem('bottom')})
            self._plot_temp.addLegend(offset=(8, 8))
            self._curve_temp = self._plot_temp.plot(pen=pg.mkPen(semantic("accent"), width=2), name=_("Температура"))
            row2.addWidget(self._plot_temp)

            self._plot_util = pg.PlotWidget(title=_("Утилизация (%)"))
            self._plot_util.showGrid(x=True, y=True, alpha=0.25)
            self._plot_util.setLabel("left", _("Занятость, %"))
            self._plot_util.setAxisItems({'bottom': TimeAxisItem('bottom')})
            self._plot_util.addLegend(offset=(8, 8))
            self._curve_util = self._plot_util.plot(pen=pg.mkPen(semantic("accent"), width=2), name=_("Утилизация"))
            row2.addWidget(self._plot_util)

            charts_layout.addLayout(row1)
            charts_layout.addLayout(row2)
        else:
            charts_layout.addWidget(QLabel(
                _("pyqtgraph не найден. Графики отключены; доступна табличная телеметрия.")
            ))

        root.addWidget(charts_box)

        # History table
        _hist_len = _DEFAULT_HISTORY_LENGTH
        history_box = QGroupBox(_("История (последние {n} измерений)").format(n=_hist_len))
        history_layout = QVBoxLayout(history_box)
        from PyQt6.QtWidgets import QTableWidget
        self._history_table = QTableWidget(0, 6)
        self._history_table.setHorizontalHeaderLabels(
            [_("Время"), _("Чтение МБ/с"), _("Запись МБ/с"), _("IOPS чт."), _("IOPS зап."), _("Темп °C")]
        )
        self._history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._history_table.setAlternatingRowColors(True)
        self._history_table.horizontalHeader().setStretchLastSection(True)
        # Не уже перевода заголовка: «Schreiben MB/s» длиннее «Запись МБ/с».
        hdr = self._history_table.horizontalHeader()
        for col in range(6):
            self._history_table.setColumnWidth(col, max(100, hdr.sectionSizeHint(col) + 8))
        self._history_table.verticalHeader().setVisible(False)
        self._history_table.setMaximumHeight(220)
        history_layout.addWidget(self._history_table)
        root.addWidget(history_box)

        root.addStretch()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        self._current_path = path
        self._prev_stats = None
        self._prev_ts = 0.0
        self._loader_step = 0
        self._reset_series()
        self._set_metrics_placeholder()
        self._history_table.setRowCount(0)
        snap = self._store.device(path)
        if snap and snap.temperature_c is not None:
            self._metrics["temp"].setText(f"{snap.temperature_c:.0f} °C")
        # Show last persisted telemetry immediately so user does not wait on empty UI.
        self._prefill_from_cache(path)

        if not self._poll_timer.isActive():
            self._poll_timer.start()
            interval_s = max(1, self._poll_timer.interval() // 1000)
            self._status_label.setText(
                _("Подготовка первого измерения… интервал опроса {n} сек").format(n=interval_s)
            )

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path != self._current_path:
            return
        if snap.temperature_c is not None:
            self._metrics["temp"].setText(f"{snap.temperature_c:.0f} °C")

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    def _poll(self) -> None:
        if not self._current_path:
            return
        dev_name = self._current_path.split("/")[-1]
        stats = _read_diskstats(dev_name)
        now = time.monotonic()
        self._loader_step = (self._loader_step + 1) % 4
        dots = "." * self._loader_step

        if stats and self._prev_stats and self._prev_ts:
            dt = now - self._prev_ts
            if dt > 0:
                read_sectors = stats["read_sectors"] - self._prev_stats["read_sectors"]
                write_sectors = stats["write_sectors"] - self._prev_stats["write_sectors"]
                read_ios = stats["read_ios"] - self._prev_stats["read_ios"]
                write_ios = stats["write_ios"] - self._prev_stats["write_ios"]
                io_ticks = stats["io_ticks"] - self._prev_stats["io_ticks"]

                # Kernel/device counters can reset on reconnect/sleep.
                # Prevent negative deltas from producing broken spikes/scales.
                read_sectors = max(0, read_sectors)
                write_sectors = max(0, write_sectors)
                read_ios = max(0, read_ios)
                write_ios = max(0, write_ios)
                io_ticks = max(0, io_ticks)

                read_mbps = (read_sectors * 512) / (1e6 * dt)
                write_mbps = (write_sectors * 512) / (1e6 * dt)
                read_iops = read_ios / dt
                write_iops = write_ios / dt
                util_pct = max(0.0, min(100.0, (io_ticks / 1000.0) / dt * 100.0))

                self._metrics["read_mbps"].setText(self._fmt_mbps(read_mbps))
                self._metrics["write_mbps"].setText(self._fmt_mbps(write_mbps))
                self._metrics["read_iops"].setText(f"{read_iops:.0f}")
                self._metrics["write_iops"].setText(f"{write_iops:.0f}")
                self._metrics["util"].setText(f"{util_pct:.0f}%")

                # Append to history table
                from PyQt6.QtWidgets import QTableWidgetItem
                ts_str = datetime.datetime.now().strftime("%H:%M:%S")
                snap = self._store.device(self._current_path)
                temp_val = float(snap.temperature_c) if snap and snap.temperature_c is not None else math.nan
                temp_str = f"{temp_val:.0f}" if not math.isnan(temp_val) else "—"
                row = self._history_table.rowCount()
                self._history_table.insertRow(row)
                for col, val in enumerate([
                    ts_str,
                    f"{read_mbps:.3f}",
                    f"{write_mbps:.3f}",
                    f"{read_iops:.0f}",
                    f"{write_iops:.0f}",
                    temp_str,
                ]):
                    self._history_table.setItem(row, col, QTableWidgetItem(val))

                # Keep last N rows/points per config
                max_rows = _DEFAULT_HISTORY_LENGTH
                if self._app_cfg is not None:
                    try:
                        max_rows = max(_DEFAULT_HISTORY_LENGTH, int(self._app_cfg.history_length))
                    except Exception as _exc:
                        logger.debug("_poll: %s", _exc)
                while self._history_table.rowCount() > max_rows:
                    self._history_table.removeRow(0)
                self._history_table.scrollToBottom()

                now_epoch = time.time()
                self._append_series(
                    t=now_epoch,
                    read_mbps=read_mbps,
                    write_mbps=write_mbps,
                    read_iops=read_iops,
                    write_iops=write_iops,
                    util=util_pct,
                    temp=temp_val,
                    max_points=max(max_rows, _CACHE_SERIES_POINTS),
                )
                self._redraw_plots()
                self._remember_last_values(
                    self._current_path,
                    ts=ts_str,
                    t_epoch=now_epoch,
                    read_mbps=read_mbps,
                    write_mbps=write_mbps,
                    read_iops=read_iops,
                    write_iops=write_iops,
                    util=util_pct,
                    temp=temp_val,
                )

                self._status_label.setText(
                    _("Обновлено: {ts}").format(ts=datetime.datetime.now().strftime("%H:%M:%S"))
                )
        elif stats and not self._prev_stats:
            interval_s = max(1, self._poll_timer.interval() // 1000)
            self._status_label.setText(
                _("Сбор базовой точки{dots} данные появятся через ~{n} сек").format(
                    dots=dots, n=interval_s
                )
            )
        else:
            self._status_label.setText(
                _("Нет счётчиков для {dev}{dots} (диск может быть недоступен)").format(
                    dev=dev_name, dots=dots
                )
            )

        self._prev_stats = stats
        self._prev_ts = now
        # Keep timeline moving even when values are flat or source temporarily idle.
        if self._charts_enabled and self._t:
            self._redraw_plots()

    # ------------------------------------------------------------------
    # Realtime plots
    # ------------------------------------------------------------------

    def _reset_series(self) -> None:
        self._t.clear()
        self._read_mbps_s.clear()
        self._write_mbps_s.clear()
        self._read_iops_s.clear()
        self._write_iops_s.clear()
        self._temp_s.clear()
        self._util_s.clear()
        self._redraw_plots()

    def _append_series(
        self,
        *,
        t: float,
        read_mbps: float,
        write_mbps: float,
        read_iops: float,
        write_iops: float,
        util: float,
        temp: float,
        max_points: int,
    ) -> None:
        self._t.append(t)
        self._read_mbps_s.append(read_mbps)
        self._write_mbps_s.append(write_mbps)
        self._read_iops_s.append(read_iops)
        self._write_iops_s.append(write_iops)
        self._util_s.append(util)
        self._temp_s.append(temp)

        while len(self._t) > max_points:
            self._t.pop(0)
            self._read_mbps_s.pop(0)
            self._write_mbps_s.pop(0)
            self._read_iops_s.pop(0)
            self._write_iops_s.pop(0)
            self._util_s.pop(0)
            self._temp_s.pop(0)

    def _redraw_plots(self) -> None:
        if not self._charts_enabled:
            return
        if not self._t:
            self._curve_read_bw.setData([], [])
            self._curve_write_bw.setData([], [])
            self._curve_read_iops.setData([], [])
            self._curve_write_iops.setData([], [])
            self._curve_temp.setData([], [])
            self._curve_util.setData([], [])
            return

        # Use absolute timestamps on X axis to preserve sub-minute movement.
        x = self._t

        self._curve_read_bw.setData(x, self._read_mbps_s)
        self._curve_write_bw.setData(x, self._write_mbps_s)
        self._curve_read_iops.setData(x, self._read_iops_s)
        self._curve_write_iops.setData(x, self._write_iops_s)
        self._curve_temp.setData(x, self._temp_s)
        self._curve_util.setData(x, self._util_s)

        # Strict right anchor: keep newest sample on the right edge.
        now_ts = max(x)
        dynamic_window_s = float(self._poll_timer.interval()) / 1000.0 * max(6, len(x))
        window_s = max(_DEFAULT_CHART_WINDOW_S, dynamic_window_s)
        xmax = now_ts
        xmin = xmax - window_s
        self._plot_bw.setXRange(xmin, xmax, padding=0.0)
        self._plot_iops.setXRange(xmin, xmax, padding=0.0)
        self._plot_temp.setXRange(xmin, xmax, padding=0.0)
        self._plot_util.setXRange(xmin, xmax, padding=0.0)

    # ------------------------------------------------------------------
    # Cache (persist last shown telemetry values)
    # ------------------------------------------------------------------

    def _set_metrics_placeholder(self) -> None:
        for lbl in self._metrics.values():
            lbl.setText("—")

    def _load_cache(self) -> dict:
        try:
            if _CACHE_PATH.exists():
                with open(_CACHE_PATH, encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        return data
        except Exception as _exc:
            logger.debug("_load_cache: %s", _exc)
        return {}

    def _save_cache(self) -> None:
        try:
            _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(_CACHE_PATH, "w", encoding="utf-8") as fh:
                json.dump(self._cache, fh, ensure_ascii=False)
            self._last_cache_flush_ts = time.monotonic()
        except Exception:
            logger.debug("Telemetry cache write failed", exc_info=True)

    def _cache_flush_interval_s(self) -> float:
        """Adaptive cache flush interval based on current device scale."""
        try:
            device_count = len(self._store.device_paths())
        except Exception:
            device_count = 0
        if device_count > _CACHE_THROTTLE_DEVICES_THRESHOLD:
            return _CACHE_FLUSH_INTERVAL_HIGH_SCALE_S
        return _CACHE_FLUSH_INTERVAL_NORMAL_S

    def _save_cache_throttled(self, *, force: bool = False) -> None:
        if force:
            self._save_cache()
            return
        now = time.monotonic()
        interval_s = self._cache_flush_interval_s()
        if (now - self._last_cache_flush_ts) >= interval_s:
            self._save_cache()

    def _prefill_from_cache(self, path: str) -> None:
        rec = self._cache.get(path)
        if not isinstance(rec, dict):
            return
        try:
            read_mbps = float(rec.get("read_mbps", 0.0))
            write_mbps = float(rec.get("write_mbps", 0.0))
            read_iops = float(rec.get("read_iops", 0.0))
            write_iops = float(rec.get("write_iops", 0.0))
            util = float(rec.get("util", 0.0))
            temp = float(rec.get("temp")) if rec.get("temp") is not None else math.nan
            ts_str = str(rec.get("ts", "—"))
        except Exception:
            return

        self._metrics["read_mbps"].setText(self._fmt_mbps(read_mbps))
        self._metrics["write_mbps"].setText(self._fmt_mbps(write_mbps))
        self._metrics["read_iops"].setText(f"{read_iops:.0f}")
        self._metrics["write_iops"].setText(f"{write_iops:.0f}")
        self._metrics["util"].setText(f"{util:.0f}%")
        if not math.isnan(temp):
            self._metrics["temp"].setText(f"{temp:.0f} °C")

        # Show one cached row instantly.
        from PyQt6.QtWidgets import QTableWidgetItem
        self._history_table.setRowCount(0)
        series = rec.get("series")
        if isinstance(series, list) and series:
            self._reset_series()
            for p in series[-_CACHE_SERIES_POINTS:]:
                try:
                    t = float(p.get("t", 0.0))
                    self._append_series(
                        t=t,
                        read_mbps=float(p.get("read_mbps", 0.0)),
                        write_mbps=float(p.get("write_mbps", 0.0)),
                        read_iops=float(p.get("read_iops", 0.0)),
                        write_iops=float(p.get("write_iops", 0.0)),
                        util=float(p.get("util", 0.0)),
                        temp=(float(p.get("temp")) if p.get("temp") is not None else math.nan),
                        max_points=_CACHE_SERIES_POINTS,
                    )
                except Exception:
                    continue
            hist = rec.get("history")
            if isinstance(hist, list):
                for item in hist[-_DEFAULT_HISTORY_LENGTH:]:
                    row = self._history_table.rowCount()
                    self._history_table.insertRow(row)
                    row_vals = [
                        str(item.get("ts", "—")),
                        f"{float(item.get('read_mbps', 0.0)):.3f}",
                        f"{float(item.get('write_mbps', 0.0)):.3f}",
                        f"{float(item.get('read_iops', 0.0)):.0f}",
                        f"{float(item.get('write_iops', 0.0)):.0f}",
                        ("—" if item.get("temp") is None else f"{float(item.get('temp')):.0f}"),
                    ]
                    for col, val in enumerate(row_vals):
                        self._history_table.setItem(row, col, QTableWidgetItem(val))
            else:
                self._history_table.insertRow(0)
                row_vals = [
                    ts_str,
                    f"{read_mbps:.1f}",
                    f"{write_mbps:.1f}",
                    f"{read_iops:.0f}",
                    f"{write_iops:.0f}",
                    (f"{temp:.0f}" if not math.isnan(temp) else "—"),
                ]
                for col, val in enumerate(row_vals):
                    self._history_table.setItem(0, col, QTableWidgetItem(val))
        else:
            self._history_table.insertRow(0)
            row_vals = [
                ts_str,
                f"{read_mbps:.1f}",
                f"{write_mbps:.1f}",
                f"{read_iops:.0f}",
                f"{write_iops:.0f}",
                (f"{temp:.0f}" if not math.isnan(temp) else "—"),
            ]
            for col, val in enumerate(row_vals):
                self._history_table.setItem(0, col, QTableWidgetItem(val))
            self._append_series(
                t=time.time(),
                read_mbps=read_mbps,
                write_mbps=write_mbps,
                read_iops=read_iops,
                write_iops=write_iops,
                util=util,
                temp=temp,
                max_points=max(_DEFAULT_HISTORY_LENGTH, 1),
            )
        self._redraw_plots()
        self._status_label.setText(
            _("Показаны последние сохранённые данные ({ts}); идёт фоновое обновление…").format(ts=ts_str)
        )

    def _remember_last_values(
        self,
        path: Optional[str],
        *,
        ts: str,
        t_epoch: float,
        read_mbps: float,
        write_mbps: float,
        read_iops: float,
        write_iops: float,
        util: float,
        temp: float,
    ) -> None:
        if not path:
            return
        prev = self._cache.get(path, {}) if isinstance(self._cache.get(path), dict) else {}
        series = prev.get("series") if isinstance(prev.get("series"), list) else []
        series.append({
            "t": float(t_epoch),
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "util": float(util),
            "temp": (None if math.isnan(temp) else float(temp)),
        })
        series = series[-_CACHE_SERIES_POINTS:]
        history = prev.get("history") if isinstance(prev.get("history"), list) else []
        history.append({
            "ts": ts,
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "temp": (None if math.isnan(temp) else float(temp)),
        })
        history = history[-_DEFAULT_HISTORY_LENGTH:]
        self._cache[path] = {
            "ts": ts,
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "util": float(util),
            "temp": (None if math.isnan(temp) else float(temp)),
            "series": series,
            "history": history,
        }
        self._save_cache_throttled()

    def _append_cached_point(
        self,
        path: str,
        *,
        ts: str,
        t_epoch: float,
        read_mbps: float,
        write_mbps: float,
        read_iops: float,
        write_iops: float,
        util: float,
        temp: float,
    ) -> None:
        prev = self._cache.get(path, {}) if isinstance(self._cache.get(path), dict) else {}
        series = prev.get("series") if isinstance(prev.get("series"), list) else []
        series.append({
            "t": float(t_epoch),
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "util": float(util),
            "temp": (None if math.isnan(temp) else float(temp)),
        })
        series = series[-_CACHE_SERIES_POINTS:]
        history = prev.get("history") if isinstance(prev.get("history"), list) else []
        history.append({
            "ts": ts,
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "temp": (None if math.isnan(temp) else float(temp)),
        })
        history = history[-_DEFAULT_HISTORY_LENGTH:]
        self._cache[path] = {
            "ts": ts,
            "read_mbps": float(read_mbps),
            "write_mbps": float(write_mbps),
            "read_iops": float(read_iops),
            "write_iops": float(write_iops),
            "util": float(util),
            "temp": (None if math.isnan(temp) else float(temp)),
            "series": series,
            "history": history,
        }

    def _warm_cache_all_devices(self) -> None:
        """Background cache warm-up for fast disk switching UX."""
        try:
            paths = self._store.device_paths()
        except Exception:
            return
        changed = False
        now_mono = time.monotonic()
        now_epoch = time.time()
        ts_str = datetime.datetime.now().strftime("%H:%M:%S")
        for path in paths:
            dev_name = path.split("/")[-1]
            stats = _read_diskstats(dev_name)
            if not stats:
                continue
            prev_stats = self._bg_prev_stats.get(path)
            prev_ts = self._bg_prev_ts.get(path, 0.0)
            if prev_stats and prev_ts:
                dt = now_mono - prev_ts
                if dt > 0:
                    read_sectors = max(0, stats["read_sectors"] - prev_stats["read_sectors"])
                    write_sectors = max(0, stats["write_sectors"] - prev_stats["write_sectors"])
                    read_ios = max(0, stats["read_ios"] - prev_stats["read_ios"])
                    write_ios = max(0, stats["write_ios"] - prev_stats["write_ios"])
                    io_ticks = max(0, stats["io_ticks"] - prev_stats["io_ticks"])
                    read_mbps = (read_sectors * 512) / (1e6 * dt)
                    write_mbps = (write_sectors * 512) / (1e6 * dt)
                    read_iops = read_ios / dt
                    write_iops = write_ios / dt
                    util_pct = max(0.0, min(100.0, (io_ticks / 1000.0) / dt * 100.0))
                    snap = self._store.device(path)
                    temp_val = float(snap.temperature_c) if snap and snap.temperature_c is not None else math.nan
                    self._append_cached_point(
                        path,
                        ts=ts_str,
                        t_epoch=now_epoch,
                        read_mbps=read_mbps,
                        write_mbps=write_mbps,
                        read_iops=read_iops,
                        write_iops=write_iops,
                        util=util_pct,
                        temp=temp_val,
                    )
                    changed = True
            self._bg_prev_stats[path] = stats
            self._bg_prev_ts[path] = now_mono
        if changed:
            self._save_cache_throttled()

    @staticmethod
    def _fmt_mbps(value: float) -> str:
        """Format MB/s with enough precision for low-activity intervals."""
        if value >= 10.0:
            return f"{value:.1f} MB/s"
        if value >= 0.1:
            return f"{value:.2f} MB/s"
        return f"{value:.3f} MB/s"

    # ------------------------------------------------------------------
    # Visibility management
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._current_path:
            self._poll_timer.start()
            interval_s = max(1, self._poll_timer.interval() // 1000)
            self._status_label.setText(
                _("Подготовка первого измерения… интервал опроса {n} сек").format(n=interval_s)
            )

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        # Keep telemetry sampling alive in background while app is running.
        # This avoids "cold start" gaps when user switches sections.
        if self._current_path:
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            self._status_label.setText(_("Фоновый сбор телеметрии активен"))
        else:
            self._poll_timer.stop()
            self._status_label.setText(_("Пауза: раздел не активен"))



def _read_diskstats(dev_name: str) -> Optional[dict]:
    """Read /proc/diskstats for *dev_name*. Returns dict of counters or None."""
    try:
        with open("/proc/diskstats", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 14:
                    continue
                if parts[2] == dev_name:
                    return {
                        "read_ios":      int(parts[3]),
                        "read_sectors":  int(parts[5]),
                        "write_ios":     int(parts[7]),
                        "write_sectors": int(parts[9]),
                        "io_ticks":      int(parts[12]),
                    }
    except Exception as _exc:
        logger.debug("_read_diskstats: %s", _exc)
    return None
