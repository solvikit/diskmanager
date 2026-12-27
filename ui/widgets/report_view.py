"""ui/widgets/report_view.py — отчёт о проверке внутри программы (задача R4).

``ReportView`` — прокручиваемая область, которая показывает ``Explained``
(``core/check_explain.py``) одной записи истории проверок:

- шапка: итог крупно со значком и цветом вердикта, «вид · диск», дата,
  длительность, наработка, источник;
- «Что это значит» и «Что делать»;
- «Подробности» — сворачиваемые секции показателей (``Collapsible``):
  секции с замечаниями раскрыты, остальные свёрнуты;
- «С прошлой проверки (дата)» — по каждой сырой строке с непустым
  ``compare()``: «было → стало», стрелка ▲/▼ и слово «хуже/лучше»;
- панель действий: каждая кнопка посылает ``action_requested(<имя>)``.

Цвета только через ``semantic()`` — светлая и тёмная темы работают без
веток кода. Цвет никогда не единственный признак: у итога и направления
всегда есть слово и значок.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.check_explain import Explained, compare, places_section
from core.check_kinds import kind_info
from core.check_report import (_arrow, _as_prev_list, _disk_label,
                               _fmt_date, _header_meta)
from core.i18n import N_, _
from ui.theme_helpers import semantic, secondary_button_qss
from ui.widgets.collapsible import Collapsible

# verdict Explained -> (значок, семантическая роль цвета)
_VERDICT_STYLE = {
    "ok":         ("✓", "ok"),
    "attention":  ("!", "warn"),
    "problem":    ("✗", "error"),
    "incomplete": ("◌", "info"),
    "info":       ("ℹ", "info"),
}

# state Section/MetricLine -> (значок, семантическая роль)
_STATE_STYLE = {
    "ok":   ("✓", "ok"),
    "warn": ("!", "warn"),
    "fail": ("✗", "error"),
    "info": ("ℹ", "muted"),
}

# направление из compare() -> (слово, роль): «хуже» всегда красное,
# «лучше» зелёное — как в HTML-отчёте (core/check_report.py).
_DIR_STYLE = {
    "worse":  (N_("хуже"), "error"),
    "better": (N_("лучше"), "ok"),
    "same":   (N_("без изменений"), "muted"),
}


def _rich(text: str) -> QLabel:
    """Текстовая метка отчёта: переносится и выделяется мышью."""
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


class ReportView(QScrollArea):
    """Правая часть раздела «История проверок»: отчёт об одной записи."""

    action_requested = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self._body = QWidget(self)
        self._lay = QVBoxLayout(self._body)
        self._lay.setContentsMargins(16, 12, 16, 12)
        self._lay.setSpacing(6)
        self.setWidget(self._body)

        self._verdict_label: Optional[QLabel] = None
        self._section_widgets: list[Collapsible] = []
        self._compare_box: Optional[QWidget] = None
        self._buttons: dict[str, QPushButton] = {}
        self.clear()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def clear(self) -> None:
        """Пустое состояние: «Ничего не выбрано» (раздел 1.4 плана)."""
        self._reset()
        hint = _rich(_("Выберите проверку слева"))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet(f"color: {semantic('muted')};")
        self._lay.addStretch(1)
        self._lay.addWidget(hint)
        self._lay.addStretch(1)

    def show_report(self, explained: Explained, row: dict,
                    compare_rows=None) -> None:
        """Показать расшифровку проверки.

        ``row`` — строка ``HistoryStore.all_checks()/check_by_id()``
        (``connected == False`` делает «Повторить» неактивной).
        ``compare_rows`` — сырые строки прошлых проверок того же вида:
        итерация диктов, один дикт или ``None``; для каждой с непустым
        ``compare()`` рисуется блок «С прошлой проверки».
        """
        self._reset()
        if not isinstance(row, dict):
            row = {}
        self._add_header(explained, row)
        self._add_meaning(explained)
        self._add_sections(explained)
        self._add_compare(explained, compare_rows)
        self._add_actions(row)
        self._lay.addStretch(1)

    # ------------------------------------------------------------------
    # Rebuild
    # ------------------------------------------------------------------

    def _reset(self) -> None:
        while self._lay.count():
            self._discard_item(self._lay.takeAt(0))
        self._verdict_label = None
        self._section_widgets = []
        self._compare_box = None
        self._buttons = {}

    def _discard_item(self, item) -> None:
        """Снять элемент раскладки: виджет удалить, вложенную раскладку
        разобрать рекурсивно (у неё widget() == None — иначе кнопки
        панели действий оставались видимыми сиротами на _body)."""
        w = item.widget()
        if w is not None:
            # прячем сразу: deleteLater отработает только в цикле
            # событий, а видимый ребёнок _body рисуется до этого
            w.hide()
            w.setParent(None)
            w.deleteLater()
            return
        sub = item.layout()
        if sub is not None:
            while sub.count():
                self._discard_item(sub.takeAt(0))
            sub.deleteLater()

    def _sep(self) -> None:
        line = QFrame(self._body)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {semantic('border')};")
        self._lay.addWidget(line)

    def _heading(self, text: str) -> QLabel:
        lab = QLabel(text, self._body)
        f = lab.font()
        f.setBold(True)
        lab.setFont(f)
        self._lay.addWidget(lab)
        return lab

    # ------------------------------------------------------------------
    # Блоки отчёта (структура — раздел 1.3 плана)
    # ------------------------------------------------------------------

    def _add_header(self, ex: Explained, row: dict) -> None:
        icon, role = _VERDICT_STYLE.get(ex.verdict, _VERDICT_STYLE["info"])
        verdict = _rich(f"{icon} {ex.verdict_title}")
        verdict.setObjectName("reportVerdict")
        f = verdict.font()
        f.setPointSizeF(f.pointSizeF() * 1.4)  # крупно, от системного шрифта
        f.setBold(True)
        verdict.setFont(f)
        verdict.setStyleSheet(f"color: {semantic(role)};")
        self._lay.addWidget(verdict)
        self._verdict_label = verdict

        sub = _rich(f"{ex.kind_title} · {_disk_label(row)}")
        fs = sub.font()
        fs.setBold(True)
        sub.setFont(fs)
        self._lay.addWidget(sub)

        meta_parts = _header_meta(row, ex)
        if row.get("connected") == False:  # noqa: E712 — только явный False
            meta_parts.append(_("диск не подключён"))
        meta = _rich(" · ".join(meta_parts))
        meta.setStyleSheet(f"color: {semantic('muted')};")
        self._lay.addWidget(meta)
        self._sep()

    def _add_meaning(self, ex: Explained) -> None:
        self._heading(_("Что это значит"))
        self._lay.addWidget(_rich(ex.meaning))
        if ex.advice:
            from html import escape
            adv = QLabel("<b>{}:</b> {}".format(
                escape(_("Что делать")), escape(ex.advice)), self._body)
            adv.setTextFormat(Qt.TextFormat.RichText)
            adv.setWordWrap(True)
            adv.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self._lay.addWidget(adv)
        self._sep()

    def _add_sections(self, ex: Explained) -> None:
        if not ex.sections:
            return
        self._heading(_("Подробности"))
        for sec in ex.sections:
            glyph, _role = _STATE_STYLE.get(sec.state, _STATE_STYLE["info"])
            box = Collapsible(f"{glyph} {sec.title}", parent=self._body)
            box.set_content(self._metrics_widget(sec))
            # секции с замечаниями раскрыты, остальные свёрнуты
            box.set_expanded(sec.state in ("warn", "fail"))
            self._section_widgets.append(box)
            self._lay.addWidget(box)
        self._sep()

    def _metrics_widget(self, section) -> QWidget:
        """Таблица «показатель · значение · норма» для одной секции."""
        w = QWidget(self._body)
        grid = QGridLayout(w)
        grid.setContentsMargins(20, 0, 0, 4)
        grid.setHorizontalSpacing(16)
        for c, text in enumerate((_("Показатель"), _("Значение"),
                                  _("Норма"))):
            h = QLabel(text, w)
            h.setStyleSheet(
                f"color: {semantic('muted')}; font-weight: bold;")
            grid.addWidget(h, 0, c)
        for r, line in enumerate(section.lines, start=1):
            cell = QWidget(w)
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(4)
            name = _rich(line.label)
            cl.addWidget(name)
            if line.hint:
                hint = QLabel("ⓘ", cell)
                hint.setToolTip(line.hint)
                hint.setAccessibleName(
                    _("Подсказка: {t}").format(t=line.hint))
                hint.setStyleSheet(f"color: {semantic('muted')};")
                cl.addWidget(hint)
            cl.addStretch(1)
            grid.addWidget(cell, r, 0)
            _g, role = _STATE_STYLE.get(line.state, _STATE_STYLE["info"])
            val = _rich(str(line.value))
            val.setStyleSheet(f"color: {semantic(role)};")
            grid.addWidget(val, r, 1)
            norm = _rich(str(line.norm))
            norm.setStyleSheet(f"color: {semantic('muted')};")
            grid.addWidget(norm, r, 2)
        grid.setColumnStretch(0, 1)
        return w

    def _add_compare(self, ex: Explained, compare_rows) -> None:
        """Блок «С прошлой проверки»: скрыт, если сравнивать не с чем."""
        box = QWidget(self._body)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        shown = 0
        for prev in _as_prev_list(compare_rows):
            rows = compare(ex, prev)
            places = places_section(ex, prev)
            if not rows and places is None:
                continue
            shown += 1
            title = QLabel(
                _("С прошлой проверки ({d})").format(d=_fmt_date(prev)), box)
            f = title.font()
            f.setBold(True)
            title.setFont(f)
            lay.addWidget(title)
            grid_w = QWidget(box)
            grid = QGridLayout(grid_w)
            grid.setContentsMargins(0, 0, 0, 4)
            grid.setHorizontalSpacing(16)
            for r, (line, was, became, direction) in enumerate(rows):
                grid.addWidget(_rich(line.label), r, 0)
                grid.addWidget(_rich(f"{was} → {became}"), r, 1)
                word, role = _DIR_STYLE.get(direction, ("", "muted"))
                arrow = _arrow(was, became)
                d_lab = QLabel(f"{arrow} {_(word)}".strip(), grid_w)
                d_lab.setStyleSheet(f"color: {semantic(role)};")
                grid.addWidget(d_lab, r, 2)
            grid.setColumnStretch(0, 1)
            lay.addWidget(grid_w)
            if places is not None:
                lay.addWidget(self._metrics_widget(places))
        self._compare_box = box
        box.setVisible(shown > 0)
        self._lay.addWidget(box)

    def _add_actions(self, row: dict) -> None:
        bar = QHBoxLayout()
        bar.setSpacing(8)
        for key, text in (
            ("browser", _("Открыть в браузере")),
            ("pdf", _("PDF…")),
            ("json", _("Для поддержки…")),
            ("copy", _("Копировать текст")),
        ):
            bar.addWidget(self._make_button(key, text))
        bar.addStretch(1)
        repeat = self._make_button("repeat", _("Повторить"))
        connected = row.get("connected")
        target = kind_info(str(row.get("kind") or "")).repeat_target
        repeat.setEnabled(bool(target) and connected != False)  # noqa: E712
        if connected == False:  # noqa: E712
            repeat.setToolTip(
                _("Диск не подключён — проверку нельзя повторить"))
        bar.addWidget(repeat)
        self._lay.addLayout(bar)

    def _make_button(self, key: str, text: str) -> QPushButton:
        btn = QPushButton(text, self._body)
        btn.setAccessibleName(text)
        btn.setStyleSheet(secondary_button_qss())
        btn.clicked.connect(
            lambda _checked=False, a=key: self.action_requested.emit(a))
        self._buttons[key] = btn
        return btn
