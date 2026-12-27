"""ui/views/technical_info_view.py — Technical Information Center (read-only, lazy-load).

Shows full technical profile of a device:
  - Identity: model/serial/firmware/vendor/WWN, /dev/*, by-id, by-path
  - Classification: HDD/SSD/NVMe, transport, protocol, rotation, block sizes
  - Bus & controller: SATA negotiated/max, NVMe PCIe gen/width, driver/module
  - Capabilities: SMART, write cache, read look-ahead, TRIM, power management
  - Geometry: capacity, sector count, partition table, mounted state
  - Advanced collapse: ATA IDENTIFY / NVMe Identify excerpts
  - Copy-to-clipboard full technical dump
"""

from __future__ import annotations

import logging
import subprocess
from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtGui import QClipboard
from PyQt6.QtWidgets import QApplication

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.i18n import _
from ui.theme_helpers import themed

logger = logging.getLogger(__name__)


class _ProfileLoader(QThread):
    """Background thread: collects lsblk + udevadm + smartctl identify output."""

    profile_ready = pyqtSignal(str, str)   # device_path, text_dump
    error_occurred = pyqtSignal(str, str)  # device_path, error_message

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self._path = path

    def run(self) -> None:
        import re
        path = self._path
        text_sections: list[tuple[str, list[str]]] = []

        # lsblk
        try:
            r = subprocess.run(
                ["lsblk", "-o",
                 "NAME,MODEL,SERIAL,VENDOR,TRAN,TYPE,SIZE,PHY-SEC,LOG-SEC,"
                 "ROTA,RM,RO,MOUNTPOINT,FSTYPE,LABEL,UUID,PARTTYPE",
                 "--pairs", path],
                capture_output=True, text=True, timeout=8, check=False,
            )
            if r.returncode == 0 and r.stdout.strip():
                lsblk_lines: list[str] = []
                for line in r.stdout.strip().splitlines():
                    pairs = re.findall(r'(\w+)="([^"]*)"', line)
                    for k, v in pairs:
                        if v.strip():
                            lsblk_lines.append(f"{k:<14} {v}")
                if lsblk_lines:
                    text_sections.append((_("Структура блочного устройства (lsblk)"), lsblk_lines))
        except Exception as exc:
            text_sections.append(("lsblk", [f"[error: {exc}]"]))

        # udevadm
        try:
            r = subprocess.run(
                ["udevadm", "info", "--query=all", f"--name={path}"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            if r.returncode == 0 and r.stdout.strip():
                udev_lines: list[str] = []
                for line in r.stdout.strip().splitlines():
                    if line.startswith("E: "):
                        key_val = line[3:].split("=", 1)
                        if len(key_val) == 2:
                            udev_lines.append(f"{key_val[0]:<24} {key_val[1]}")
                    elif line.startswith("P: "):
                        udev_lines.append(f"{'DEVPATH':<24} {line[3:]}")
                if udev_lines:
                    text_sections.append((_("Аппаратные свойства (udevadm)"), udev_lines))
        except Exception as exc:
            text_sections.append(("udevadm", [f"[error: {exc}]"]))

        # by-id symlinks
        try:
            r = subprocess.run(
                ["ls", "-la", "/dev/disk/by-id/"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if r.returncode == 0:
                name = path.split("/")[-1]
                lines = [ln for ln in r.stdout.splitlines() if name in ln.split("/")[-1]]
                if lines:
                    byid_lines: list[str] = []
                    for line in lines:
                        if "->" in line:
                            symlink = line.split("->")[0].strip().split()[-1]
                            byid_lines.append(symlink)
                    if byid_lines:
                        text_sections.append((_("Системные идентификаторы (/dev/disk/by-id)"), byid_lines))
        except Exception as _exc:
            logger.debug("run: %s", _exc)

        # hdparm -I (ATA identify, non-destructive)
        try:
            r = subprocess.run(
                ["hdparm", "-I", path],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if r.returncode == 0 and r.stdout.strip():
                text_sections.append((_("Аппаратный паспорт (hdparm -I)"), r.stdout.strip().splitlines()))
        except FileNotFoundError:
            text_sections.append(("hdparm -I", ["[hdparm not installed]"]))
        except Exception as exc:
            text_sections.append(("hdparm -I", [f"[error: {exc}]"]))

        if not text_sections:
            html_dump = "<p>" + _("[Нет собранных данных]") + "</p>"
        else:
            # Distribute by line-count (not section-count) so long sections
            # are split and both columns remain populated.
            chunks: list[tuple[str, list[str]]] = []
            chunk_size = 55
            for title, lines in text_sections:
                if not lines:
                    chunks.append((title, ["—"]))
                    continue
                for i in range(0, len(lines), chunk_size):
                    part = lines[i:i + chunk_size]
                    if i == 0:
                        chunks.append((title, part))
                    else:
                        chunks.append((_("{title} (продолжение)").format(title=title), part))

            left_parts: list[str] = []
            right_parts: list[str] = []
            left_count = 0
            right_count = 0
            for title, lines in chunks:
                safe_title = title.replace("<", "&lt;").replace(">", "&gt;")
                safe_text = "\n".join(lines).replace("<", "&lt;").replace(">", "&gt;")
                block = themed(
                    f"<h3 style='color:#4f8fca; margin-bottom: 4px;'>{safe_title}</h3>"
                    "<pre style='background-color:#f0f7ff; padding:8px; border-radius:4px; "
                    "border:1px solid #b9d5ee; color:#2c3e50; white-space:pre-wrap;'>"
                    f"{safe_text}</pre>"
                )
                if left_count <= right_count:
                    left_parts.append(block)
                    left_count += len(lines)
                else:
                    right_parts.append(block)
                    right_count += len(lines)

            left = "".join(left_parts) or "<p>—</p>"
            right = "".join(right_parts) or "<p>—</p>"
            html_dump = themed(
                "<table style='width:100%; border-collapse:collapse;'>"
                "<tr>"
                "<td style='width:50%; vertical-align:top; padding-right:10px;'>"
                f"{left}"
                "</td>"
                "<td style='width:50%; vertical-align:top; padding-left:10px; border-left:1px solid #d5dbdb;'>"
                f"{right}"
                "</td>"
                "</tr>"
                "</table>"
            )
        self.profile_ready.emit(path, html_dump)


class TechnicalInfoView(QWidget):
    """Technical Information Center — read-only, lazy-loads on first device select."""

    def __init__(self, store: DeviceStateStore, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._store = store
        self._current_path: Optional[str] = None
        self._loader: Optional[_ProfileLoader] = None
        self._build_ui()
        store.device_updated.connect(self._on_device_updated)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        # Header row
        hdr = QHBoxLayout()
        self._title = QLabel(f"<b>{_('Технические данные устройства')}</b>")
        self._title.setStyleSheet(themed("font-size: 14px;"))
        hdr.addWidget(self._title)
        hdr.addStretch()
        self._btn_refresh = QPushButton(_("↻ Обновить"))
        self._btn_refresh.clicked.connect(self._load_profile)
        hdr.addWidget(self._btn_refresh)
        self._btn_copy = QPushButton(_("📋 Копировать"))
        self._btn_copy.clicked.connect(self._copy_to_clipboard)
        hdr.addWidget(self._btn_copy)
        root.addLayout(hdr)

        # Snapshot summary + enrichment:
        # two columns on wide windows, stacked on narrow windows.
        self._top_panel = QWidget()
        self._top_panel_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._top_panel_layout.setContentsMargins(0, 0, 0, 0)
        self._top_panel_layout.setSpacing(8)
        self._top_panel.setLayout(self._top_panel_layout)

        # Snapshot summary (from store — instant)
        self._summary_box = self._build_summary_box()
        self._summary_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._top_panel_layout.addWidget(self._summary_box, 1)

        root.addWidget(self._top_panel)
        self._update_top_layout_mode()

        # Full dump (loaded lazily in background)
        dump_box = QGroupBox(_("Полный технический дамп"))
        dump_layout = QVBoxLayout(dump_box)
        self._status_label = QLabel(_("Выберите устройство для загрузки данных."))
        self._status_label.setStyleSheet(themed("color: #7f8c8d; font-size: 12px;"))
        dump_layout.addWidget(self._status_label)
        self._dump_text = QTextEdit()
        self._dump_text.setReadOnly(True)
        self._dump_text.setFont(_monospace_font())
        self._dump_text.setMinimumHeight(300)
        self._dump_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        dump_layout.addWidget(self._dump_text)
        root.addWidget(dump_box)

    def _build_summary_box(self) -> QGroupBox:
        box = QGroupBox(_("Сводка (из SMART)"))
        layout = QVBoxLayout(box)
        self._summary_labels: dict[str, QLabel] = {}
        fields = [
            (_("Модель"),       "model"),
            (_("Серийный №"),   "serial"),
            (_("Прошивка"),     "firmware"),
            (_("Тип"),          "device_type"),
            (_("Интерфейс"),    "transport"),
            (_("Ёмкость"),      "capacity"),
            ("SMART",        "smart"),
            (_("Температура"),  "temperature"),
        ]
        for label, key in fields:
            row = QHBoxLayout()
            k_lbl = QLabel(f"<b>{label}:</b>")
            k_lbl.setMinimumWidth(130)
            v_lbl = QLabel("—")
            v_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(k_lbl)
            row.addWidget(v_lbl)
            row.addStretch()
            layout.addLayout(row)
            self._summary_labels[key] = v_lbl
        return box

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        self._current_path = path
        snap = self._store.device(path)
        if snap:
            self._refresh_summary(snap)
        self._load_profile()

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path == self._current_path:
            self._refresh_summary(snap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_top_layout_mode()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _update_top_layout_mode(self) -> None:
        """Adaptive layout:
        - Wide window: two columns (summary + enrichment).
        - Narrow window: stacked blocks for readability.
        """
        width = self.width()
        wide = width >= 1250
        desired = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self._top_panel_layout.direction() != desired:
            self._top_panel_layout.setDirection(desired)

    def _refresh_summary(self, snap: DeviceSnapshot) -> None:
        self._summary_labels["model"].setText(snap.model or "—")
        self._summary_labels["serial"].setText(snap.serial or "—")
        self._summary_labels["firmware"].setText(snap.firmware or "—")
        self._summary_labels["device_type"].setText(snap.device_type or "—")
        self._summary_labels["transport"].setText(snap.transport or "—")
        cap = f"{snap.capacity_bytes / 1e9:.1f} GB" if snap.capacity_bytes else "—"
        self._summary_labels["capacity"].setText(cap)
        self._summary_labels["smart"].setText(
            _("Включён") if snap.smart_enabled else _("Отключён / недоступен")
        )
        temp = f"{snap.temperature_c:.0f} °C" if snap.temperature_c is not None else "—"
        self._summary_labels["temperature"].setText(temp)

    def _load_profile(self) -> None:
        if not self._current_path:
            return
        if self._loader and self._loader.isRunning():
            return
        self._status_label.setText(_("Загрузка данных…"))
        self._dump_text.clear()
        self._loader = _ProfileLoader(self._current_path, parent=self)
        self._loader.profile_ready.connect(self._on_profile_ready)
        self._loader.error_occurred.connect(self._on_profile_error)
        self._loader.start()

    def _on_profile_ready(self, path: str, html_dump: str) -> None:
        if path != self._current_path:
            return
        self._status_label.setText(_("Данные загружены для {path}").format(path=path))
        self._dump_text.setHtml(html_dump)

    def _on_profile_error(self, path: str, msg: str) -> None:
        if path != self._current_path:
            return
        self._status_label.setText(_("Ошибка загрузки: {msg}").format(msg=msg))

    def _copy_to_clipboard(self) -> None:
        text = self._dump_text.toPlainText()
        if text:
            QApplication.clipboard().setText(text)


def _monospace_font():
    from PyQt6.QtGui import QFont
    f = QFont("Monospace")
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPointSize(10)
    return f
