"""ui/widgets/disk_card.py — Карточка диска для экрана «Сводка» (W2.1).

Показывает: имя и базовые параметры диска, вердикт по health_status
(значок + текст + цвет, не только цвет) и одну кнопку действия.

Выбор действия делает core.guided_decision.GuidedDecisionSupport:
карточка передаёт ему уровень риска, уже вычисленный конвейером
мониторинга (health_status → risk), и испускает GuidedAction.action
как action_key. Устаревшие данные («наблюдение не работает») —
единственная ветка вне GuidedDecisionSupport: там нужен перезапуск
наблюдения, а не навигация.
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceSnapshot
from core.freshness import age_seconds, fmt_age, is_stale
from core.guided_decision import GuidedAction, GuidedDecisionSupport
from core.health_gatekeeper import health_label
from core.i18n import _
from ui.theme_helpers import (
    primary_button_qss, secondary_button_qss, semantic, themed,
)

logger = logging.getLogger(__name__)

_guided = GuidedDecisionSupport()

# health_status уже посчитан конвейером мониторинга — передаём его
# GuidedDecisionSupport как лёгкий result-dict вместо полного прогноза.
_RISK_BY_STATUS = {
    "Good": "Low",
    "Caution": "Moderate",
    "Bad": "High",
    "Failed": "Critical",
}

# Семантическая роль цвета вердикта (semantic()).
_ROLE_BY_STATUS = {
    "Good": "ok",
    "Caution": "warn",
    "Bad": "error",
    "Failed": "error",
    "ControllerFault": "warn",
    "Unknown": "muted",
}

_ICON_BY_STATUS = {
    "Good": "emblem-success",
    "Caution": "emblem-warning",
    "Bad": "emblem-error",
    "Failed": "emblem-error",
    "ControllerFault": "emblem-warning",
    "Unknown": "dialog-information",   # ещё не опрошен: это не предупреждение
    "NoSmart": "dialog-information",
}


def _guided_action(snap: DeviceSnapshot) -> GuidedAction:
    """GuidedAction для снапшота без запуска полного прогноза."""
    result = {
        "risk": _RISK_BY_STATUS.get(snap.health_status, "Unknown"),
        "confidence": 100,
    }
    return _guided.recommend(result, snap)


def _verdict(snap: DeviceSnapshot, interval_s: float) -> tuple[str, str, str, str, str]:
    """(title, cta_label, action_key, semantic_role, theme_icon_name)."""
    if is_stale(snap.last_updated_ts, interval_s):
        age = age_seconds(snap.last_updated_ts)
        title = (
            _("Наблюдение не работает с {t}").format(t=fmt_age(age))
            if age is not None
            else _("Наблюдение не работает")
        )
        return (title, _("Запустить наблюдение"), "start_monitor",
                "muted", "emblem-warning")

    status = snap.health_status
    action = _guided_action(snap).action
    role = _ROLE_BY_STATUS.get(status, "muted")
    icon = _ICON_BY_STATUS.get(status, "dialog-information")
    if status == "Good":
        return (_("Всё хорошо"), _("Комплексная проверка"), action, role, icon)
    if status == "Caution":
        return (_("Нужно внимание"), _("Сделать резервную копию"), action, role, icon)
    if status in ("Bad", "Failed"):
        return (_("Диск может отказать"), _("Скопировать данные"), action, role, icon)
    if status == "ControllerFault":
        return (_("Проблема с контроллером или кабелем"),
                _("Что делать"), action, role, icon)
    # Кнопка делает то, что на ней написано: совет для «Нет данных» — другой
    # мастер (перезапуск подключения), под этой надписью он не нужен.
    return (health_label(status), _("Комплексная проверка"), "check_now", role, icon)


def _reason_text(snap: DeviceSnapshot) -> str:
    """Понятная причина вердикта из health_reason (ключ SmartThresholds)."""
    if not snap.health_reason:
        return ""
    try:
        from ui.views.diagnostics_view import _reason_text as _rt
        text = _rt().get(snap.health_reason, "")
    except Exception:
        return ""
    if "{t}" in text:
        if snap.temperature_c is None:
            return ""
        text = text.format(t=f"{snap.temperature_c:.0f}")
    return text


_MAX_VOLUMES = 3


def _gb(size: int) -> str:
    return f"{size / 1e9:.0f}" if size >= 100e9 else f"{size / 1e9:.1f}"


def volumes_text(volumes: list) -> str:
    """По строке на том: «DATA1 · ntfs · занято 333 из 500 GB, свободно 167»."""
    lines = []
    for vol in volumes[:_MAX_VOLUMES]:
        parts = [vol["name"][:24], vol["fstype"]]
        if None not in (vol["size"], vol["used"], vol["free"]):
            space = _("занято {used} из {total} GB, свободно {free}").format(
                used=_gb(vol["used"]), total=_gb(vol["size"]), free=_gb(vol["free"]))
            parts.append(f"\u2068{space}\u2069")   # арабский текст среди латиницы не путать
        lines.append(" · ".join(p for p in parts if p))
    if len(volumes) > _MAX_VOLUMES:
        lines[-1] += f" · +{len(volumes) - _MAX_VOLUMES}"
    return "\n".join(lines)


class DiskCard(QFrame):
    """Одна карточка диска в сетке «Сводки».

    Сигнал:
        action_requested(device_path, action_key) — action_key это
        GuidedAction.action («monitor», «backup_now», «act_now» …)
        либо «start_monitor» для устаревших данных.
    """

    action_requested = pyqtSignal(str, str)  # (device_path, action_key)
    details_requested = pyqtSignal(str)      # (device_path) — экран «Подробности»

    def __init__(self, snap: DeviceSnapshot, *, interval_s: float = 300.0,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._path = snap.path
        self._interval_s = interval_s
        self._action_key = "monitor"
        self._build_ui()
        self.update_snapshot(snap)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def device_path(self) -> str:
        return self._path

    def current_action_key(self) -> str:
        return self._action_key

    def primary_button(self) -> QPushButton:
        return self._check_btn if self._primary_is_check else self._cta

    def update_snapshot(self, snap: DeviceSnapshot) -> None:
        self._path = snap.path
        title, cta, self._action_key, role, icon = _verdict(snap, self._interval_s)

        self._model_lbl.setText(snap.model or snap.path)
        from ui.device_icons import device_icon
        self._type_icon.setPixmap(device_icon(snap).pixmap(32, 21))
        self._meta_lbl.setText(snap.path)
        tech = []
        if snap.capacity_bytes:
            tech.append(f"{snap.capacity_bytes / 1e9:.0f} GB")
        if snap.device_type and snap.device_type != "Unknown":
            tech.append(snap.device_type)
        if snap.transport and snap.transport.upper() != (snap.device_type or "").upper():
            tech.append(snap.transport)
        if snap.temperature_c is not None:
            tech.append(f"{snap.temperature_c:.0f} °C")
        self._tech_lbl.setText(" · ".join(tech))
        volumes = volumes_text(snap.volumes)
        self._volume_lbl.setText(volumes)
        self._volume_lbl.setVisible(bool(volumes))
        self._serial_lbl.setText(f"S/N: {snap.serial}" if snap.serial else "")
        self._serial_lbl.setVisible(bool(snap.serial))

        self._status_icon.setPixmap(self._status_pixmap(icon))
        self._title_lbl.setText(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {semantic(role)};"
        )

        reason = _reason_text(snap)
        self._reason_lbl.setText(reason)
        self._reason_lbl.setVisible(bool(reason))

        note = snap.media_note or {}
        note_text = note.get("text") or ""
        self._media_lbl.setText(note_text)
        self._media_lbl.setVisible(bool(note_text))
        if note_text:
            color = semantic("warn" if note.get("kind") == "warn"
                             else "muted")
            self._media_lbl.setStyleSheet(
                f"font-size: 11px; color: {color}; padding-left: 8px;")
        self._rescue_btn.setVisible(snap.device_type == "Flash")
        self._image_btn.setVisible(snap.device_type == "Flash")

        self._cta.setText(cta)
        backup_cta = self._action_key in (
            "backup_now", "prepare_replacement", "act_now")
        if backup_cta:
            # «Проверить сейчас» — главная кнопка в стандартном месте и
            # стиле, как на остальных карточках; рекомендация копировать
            # уходит вторичной кнопкой в левую колонку.
            self._swap_primary(True)
            self._cta.setStyleSheet(secondary_button_qss(font_size=11))
            self._cta.setMinimumWidth(0)
            self._check_btn.setStyleSheet(
                primary_button_qss(semantic("info"), font_size=11))
            self._check_btn.setMinimumWidth(150)
        else:
            self._swap_primary(False)
            btn_bg = semantic(role if role in ("warn", "error") else "info")
            self._cta.setStyleSheet(primary_button_qss(btn_bg, font_size=11))
            self._cta.setMinimumWidth(150)
        self._check_btn.setVisible(backup_cta)

    def _status_pixmap(self, name: str) -> QPixmap:
        """Theme icon with a standard-icon fallback (headless / no icon theme)."""
        icon = QIcon.fromTheme(name)
        if icon.isNull():
            fallback = {
                "emblem-success": QStyle.StandardPixmap.SP_DialogApplyButton,
                "emblem-warning": QStyle.StandardPixmap.SP_MessageBoxWarning,
                "emblem-error":   QStyle.StandardPixmap.SP_MessageBoxCritical,
            }.get(name, QStyle.StandardPixmap.SP_MessageBoxInformation)
            icon = self.style().standardIcon(fallback)
        return icon.pixmap(16, 16)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.setObjectName("diskCard")
        self.setStyleSheet(themed(
            "QFrame#diskCard { background: #ffffff; border: 1px solid #d5dbdb;"
            " border-radius: 8px; }"
            " QFrame#diskCard QLabel { background: transparent; }"
            " QFrame#diskCard QLabel#cardField { background: #f5f5f5;"
            " border-radius: 4px; }"
        ))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 14, 12, 10)
        lay.setSpacing(6)

        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        self._type_icon = QLabel()
        self._type_icon.setFixedSize(32, 22)
        self._type_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        model_row.addWidget(self._type_icon, 0,
                            Qt.AlignmentFlag.AlignTop)
        self._model_lbl = QLabel()
        self._model_lbl.setWordWrap(True)
        self._model_lbl.setStyleSheet(themed(
            "font-size: 13px; font-weight: bold; color: #2c3e50;"
            " padding-left: 8px;"))
        model_row.addWidget(self._model_lbl, stretch=1)
        lay.addLayout(model_row)

        for attr in ("_meta_lbl", "_tech_lbl", "_volume_lbl", "_serial_lbl"):
            lbl = QLabel()
            lbl.setObjectName("cardField")
            lbl.setStyleSheet(themed(
                "font-size: 11px; color: #7f8c8d; padding-left: 8px;"))
            setattr(self, attr, lbl)
            lay.addWidget(lbl)
        self._volume_lbl.setWordWrap(True)
        self._volume_lbl.setTextFormat(Qt.TextFormat.PlainText)  # метку тома пишет кто угодно

        verdict_row = QHBoxLayout()
        verdict_row.setSpacing(6)
        self._status_icon = QLabel()
        self._status_icon.setFixedSize(20, 20)
        self._status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        verdict_row.addWidget(self._status_icon)
        self._title_lbl = QLabel()
        self._title_lbl.setWordWrap(True)
        verdict_row.addWidget(self._title_lbl, stretch=1)
        lay.addLayout(verdict_row)

        self._reason_lbl = QLabel()
        self._reason_lbl.setWordWrap(True)
        self._reason_lbl.setStyleSheet(themed(
            "font-size: 11px; color: #7f8c8d; padding-left: 8px;"))
        self._reason_lbl.hide()
        lay.addWidget(self._reason_lbl)

        # Пометка о съёмном носителе (карте): прошлые ошибки, сбои
        # журнала или «ещё не проверялась» — итерация 2г.
        self._media_lbl = QLabel()
        self._media_lbl.setObjectName("cardMediaNote")
        self._media_lbl.setWordWrap(True)
        self._media_lbl.hide()
        lay.addWidget(self._media_lbl)

        # Вторичные кнопки слева — вертикальной колонкой: при появлении
        # «Проверить сейчас» (статус Caution/Bad) карточка не разъезжается
        # за фиксированную ширину GRID_CARD_WIDTH_PX.
        self._primary_is_check = False
        btn_row = QHBoxLayout()
        left_col = QVBoxLayout()
        left_col.setSpacing(4)
        self._btn_row = btn_row
        self._left_col = left_col
        self._details_btn = QPushButton()
        self._details_btn.setText(_("Подробности"))
        self._details_btn.setObjectName("diskCardDetailsBtn")
        self._details_btn.setAccessibleName(_("Подробности диска"))
        self._details_btn.setStyleSheet(secondary_button_qss(font_size=11))
        self._details_btn.clicked.connect(
            lambda: self.details_requested.emit(self._path)
        )
        self._check_btn = QPushButton()
        self._check_btn.setText(_("Комплексная проверка"))
        self._check_btn.setObjectName("diskCardCheckBtn")
        self._check_btn.setAccessibleName(_("Проверить диск сейчас"))
        self._check_btn.setStyleSheet(secondary_button_qss(font_size=11))
        self._check_btn.clicked.connect(
            lambda: self.action_requested.emit(self._path, "check_now")
        )
        self._check_btn.hide()
        left_col.addWidget(self._check_btn)
        # «Спасти файлы» — только у съёмных носителей (итерация 2б).
        self._rescue_btn = QPushButton(_("Спасти файлы"))
        self._rescue_btn.setObjectName("cardRescueBtn")
        self._rescue_btn.setStyleSheet(secondary_button_qss(font_size=11))
        self._rescue_btn.clicked.connect(
            lambda: self.action_requested.emit(self._path, "rescue_files")
        )
        self._rescue_btn.hide()
        left_col.addWidget(self._rescue_btn)
        self._image_btn = QPushButton(_("Снять образ"))
        self._image_btn.setObjectName("cardImageBtn")
        self._image_btn.setStyleSheet(secondary_button_qss(font_size=11))
        self._image_btn.clicked.connect(
            lambda: self.action_requested.emit(self._path, "backup_now")
        )
        self._image_btn.hide()
        left_col.addWidget(self._image_btn)
        # Последней: «Подробности» на всех карточках стоят внизу, в одном месте.
        left_col.addWidget(self._details_btn)
        btn_row.addLayout(left_col)
        btn_row.addStretch()
        self._cta = QPushButton()
        self._cta.setAccessibleName(_("Действие для диска"))
        self._cta.clicked.connect(self._on_cta_clicked)
        btn_row.addWidget(
            self._cta, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(btn_row)

    def _swap_primary(self, check_primary: bool) -> None:
        """Правый слот — главная кнопка. При check_primary «Проверить
        сейчас» занимает его (как на зелёных карточках), а CTA-копия
        уходит вторичной кнопкой в левую колонку; иначе наоборот."""
        if check_primary == self._primary_is_check:
            return
        self._primary_is_check = check_primary
        # Дефолт (Enter) переезжает на новую главную кнопку.
        old, new = (self._cta, self._check_btn) if check_primary \
            else (self._check_btn, self._cta)
        new.setDefault(old.isDefault())
        old.setDefault(False)
        if check_primary:
            self._left_col.removeWidget(self._check_btn)
            self._btn_row.removeWidget(self._cta)
            self._left_col.insertWidget(0, self._cta)
            self._btn_row.addWidget(
                self._check_btn, 0, Qt.AlignmentFlag.AlignBottom)
        else:
            self._btn_row.removeWidget(self._check_btn)
            self._left_col.removeWidget(self._cta)
            self._left_col.insertWidget(0, self._check_btn)
            self._btn_row.addWidget(
                self._cta, 0, Qt.AlignmentFlag.AlignBottom)

    def _on_cta_clicked(self) -> None:
        self.action_requested.emit(self._path, self._action_key)
