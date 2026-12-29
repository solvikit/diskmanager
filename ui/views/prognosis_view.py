"""ui/views/prognosis_view.py — Health & Lifetime Prognosis view.

Evidence-based, conservative, worst-case biased. No ML.
Sources: SMART attributes/trends, power-on hours, temperature trend, error rates.

Output:
  - Risk level: Low | Moderate | High | Critical
  - Estimated lifetime: >12 months | 6-12 months | 1-6 months | <1 month | Unknown
  - Confidence level + factor explanation
  - Recommendations: monitor / backup now / prepare replacement / go to Safe Copy
  - Explicit disclaimer: probabilistic estimate
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QGridLayout,
)

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.guided_decision import GuidedDecisionSupport, URGENCY_CSS
from core.i18n import _
from ui.views.confidence_timeline import ConfidenceTimelineWidget
from ui.theme_helpers import themed, primary_button_qss

logger = logging.getLogger(__name__)

_guided = GuidedDecisionSupport()

_RISK_CSS = {
    "Low":      "background: #27ae60; color: white;",
    "Moderate": "background: #f39c12; color: white;",
    "High":     "background: #e67e22; color: white;",
    "Critical": "background: #e74c3c; color: white;",
    "Unknown":  "background: #7f8c8d; color: white;",
}

def _risk_label_text(risk: str) -> str:
    return {
        "Low":      _("Низкий"),
        "Moderate": _("Средний"),
        "High":     _("Высокий"),
        "Critical": _("Критический"),
        "Unknown":  _("Неизвестно"),
    }.get(risk, risk)

def _lifetime_label(key: str) -> str:
    return {
        ">12m":    _("> 12 месяцев"),
        "6-12m":   _("6–12 месяцев"),
        "1-6m":    _("1–6 месяцев"),
        "<1m":     _("< 1 месяца"),
        "Unknown": _("Неизвестно"),
    }.get(key, key)


class PrognosisView(QWidget):
    """Health & Lifetime Prognosis — evidence-based, no ML."""

    def __init__(self, store: DeviceStateStore, app_cfg=None, parent: Optional[QWidget] = None,
                 history_store=None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._current_path: Optional[str] = None
        self._history_store = history_store
        self._llm_gen = 0
        self._llm_worker = None
        self._build_ui()
        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        root.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(10)

        # Risk + lifetime header
        header_row = QHBoxLayout()

        risk_box = QGroupBox(_("Уровень риска"))
        risk_layout = QVBoxLayout(risk_box)
        self._risk_label = QLabel("—")
        self._risk_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._risk_label.setMinimumHeight(40)
        self._risk_label.setStyleSheet(themed(
            "font-size: 18px; font-weight: bold; border-radius: 6px; padding: 6px;"
        ))
        risk_layout.addWidget(self._risk_label)
        header_row.addWidget(risk_box)

        lifetime_box = QGroupBox(_("Ожидаемый ресурс"))
        lifetime_layout = QVBoxLayout(lifetime_box)
        self._lifetime_label = QLabel("—")
        self._lifetime_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lifetime_label.setMinimumHeight(40)
        self._lifetime_label.setStyleSheet(themed(
            "font-size: 16px; font-weight: bold; color: #2c3e50;"
        ))
        lifetime_layout.addWidget(self._lifetime_label)
        header_row.addWidget(lifetime_box)

        confidence_box = QGroupBox(_("Уверенность"))
        confidence_layout = QVBoxLayout(confidence_box)
        self._confidence_label = QLabel("—")
        self._confidence_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._confidence_label.setMinimumHeight(40)
        self._confidence_label.setStyleSheet(themed("font-size: 16px; color: #2c3e50;"))
        confidence_layout.addWidget(self._confidence_label)
        header_row.addWidget(confidence_box)

        cl.addLayout(header_row)

        # Factors
        factors_box = QGroupBox(_("Факторы оценки"))
        factors_layout = QVBoxLayout(factors_box)
        self._factors_label = QLabel(_("Выберите устройство для анализа."))
        self._factors_label.setWordWrap(True)
        self._factors_label.setStyleSheet(themed("font-size: 12px; color: #2c3e50;"))
        self._factors_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        factors_layout.addWidget(self._factors_label)
        cl.addWidget(factors_box)

        # Explainability Tree (TODO 10.4)
        self._explain_box = QGroupBox(_("Почему такой риск?"))
        explain_layout = QVBoxLayout(self._explain_box)
        explain_layout.setSpacing(4)
        self._explain_grid = QWidget()
        self._explain_grid_layout = QGridLayout(self._explain_grid)
        self._explain_grid_layout.setContentsMargins(0, 0, 0, 0)
        self._explain_grid_layout.setSpacing(3)
        self._explain_grid_layout.setColumnStretch(1, 1)
        explain_layout.addWidget(self._explain_grid)
        self._explain_box.setVisible(False)
        cl.addWidget(self._explain_box)

        # LLM explanation (experimental) — заполняется асинхронно,
        # только когда cfg.llm_enabled и Ollama ответила.
        from core.llm_explain import disclaimer as _llm_disclaimer
        self._llm_box = QGroupBox(_("Объяснение ИИ (экспериментально)"))
        llm_layout = QVBoxLayout(self._llm_box)
        llm_layout.setSpacing(4)
        self._llm_text = QLabel("")
        self._llm_text.setWordWrap(True)
        self._llm_text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        llm_layout.addWidget(self._llm_text)
        llm_note = QLabel(_llm_disclaimer())
        llm_note.setWordWrap(True)
        llm_note.setStyleSheet(themed("font-size: 10px; color: #7f8c8d;"))
        llm_layout.addWidget(llm_note)
        self._llm_box.setVisible(False)
        cl.addWidget(self._llm_box)

        # Recommendations
        rec_box = QGroupBox(_("Рекомендации"))
        rec_layout = QVBoxLayout(rec_box)
        self._rec_label = QLabel("—")
        self._rec_label.setWordWrap(True)
        self._rec_label.setStyleSheet(themed("font-size: 12px; color: #2c3e50;"))
        rec_layout.addWidget(self._rec_label)
        cl.addWidget(rec_box)

        # Guided decision block
        self._guided_box = QGroupBox(_("Рекомендуемое действие"))
        guided_layout = QVBoxLayout(self._guided_box)
        guided_layout.setSpacing(6)

        self._guided_badge = QLabel("")
        self._guided_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._guided_badge.setMinimumHeight(28)
        badge_font = QFont()
        badge_font.setBold(True)
        badge_font.setPointSize(11)
        self._guided_badge.setFont(badge_font)
        self._guided_badge.setStyleSheet(themed(
            "border-radius: 4px; padding: 4px 10px; background:#7f8c8d; color:white;"
        ))
        guided_layout.addWidget(self._guided_badge)

        self._guided_msg = QLabel("")
        self._guided_msg.setWordWrap(True)
        self._guided_msg.setStyleSheet(themed("font-size: 12px; color: #2c3e50; padding-top: 4px;"))
        self._guided_msg.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        guided_layout.addWidget(self._guided_msg)

        self._guided_cta = QPushButton("")
        self._guided_cta.setVisible(False)
        self._guided_cta.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        guided_layout.addWidget(self._guided_cta, alignment=Qt.AlignmentFlag.AlignLeft)
        self._guided_box.setVisible(False)
        cl.addWidget(self._guided_box)

        # Confidence Degradation Timeline (TODO 10.5)
        self._timeline_box = QGroupBox(_("Динамика уверенности прогноза"))
        timeline_layout = QVBoxLayout(self._timeline_box)
        timeline_layout.setContentsMargins(6, 6, 6, 6)
        self._timeline_widget = ConfidenceTimelineWidget()
        if self._history_store is not None:
            self._timeline_widget.set_history_store(self._history_store)
        timeline_layout.addWidget(self._timeline_widget)
        self._timeline_box.setVisible(False)
        cl.addWidget(self._timeline_box)

        # Disclaimer
        disclaimer = QLabel(
            _("⚠  <i>Это вероятностная оценка на основе доступных данных SMART и телеметрии. "
            "Она не является гарантией работоспособности или отказа. "
            "Всегда делайте резервные копии важных данных.</i>")
        )
        disclaimer.setWordWrap(True)
        disclaimer.setStyleSheet(themed(
            "color: #7f8c8d; font-size: 11px; padding: 8px;"
            "background: #f8f9fa; border-radius: 4px;"
        ))
        cl.addWidget(disclaimer)
        cl.addStretch()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store) -> None:
        """Inject HistoryStore after construction."""
        self._history_store = store
        self._timeline_widget.set_history_store(store)

    def set_device(self, path: str) -> None:
        self._current_path = path
        self._timeline_widget.set_device(path)
        snap = self._store.device(path)
        if snap:
            self._run_prognosis(snap)
        else:
            self._show_unknown()

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path == self._current_path:
            self._run_prognosis(snap)

    # ------------------------------------------------------------------
    # Prognosis engine (evidence-based, no ML)
    # ------------------------------------------------------------------

    def _run_prognosis(self, snap: DeviceSnapshot) -> None:
        # Respect prognosis.enabled config flag
        if self._app_cfg is not None:
            try:
                if not self._app_cfg.prognosis_enabled:
                    self._show_unknown()
                    return
            except Exception as _exc:
                logger.debug("_run_prognosis: %s", _exc)
        from core.prognosis_engine import compute_prognosis
        conservativeness = "medium"
        auto_recommend_safe_copy = True
        if self._app_cfg is not None:
            try:
                conservativeness = self._app_cfg.conservativeness
            except Exception as _exc:
                logger.debug("_run_prognosis: %s", _exc)
            try:
                auto_recommend_safe_copy = self._app_cfg.auto_recommend_safe_copy
            except Exception as _exc:
                logger.debug("_run_prognosis: %s", _exc)
        history = None
        if self._history_store is not None and self._current_path:
            try:
                history = self._history_store.snapshots(self._current_path, limit=50)
            except Exception:
                logger.exception("History for trend analysis unavailable")
        result = compute_prognosis(
            snap,
            conservativeness=conservativeness,
            auto_recommend_safe_copy=auto_recommend_safe_copy,
            history=history,
        )
        
        # Записываем прогноз в HistoryStore (TODO 13.1/13.5)
        if self._history_store is not None and self._current_path:
            try:
                self._history_store.append_prognosis(self._current_path, result)
            except Exception:
                logger.exception("Failed to append prognosis to HistoryStore")
        
        self._display(result)
        self._llm_explain_async(snap, result)

    def _llm_explain_async(self, snap: DeviceSnapshot, result: dict) -> None:
        """LLM-объяснение в фоне: rule-результат уже показан, ИИ-текст
        догонит, когда модель ответит. Ошибок наружу нет — None → блок
        остаётся скрытым."""
        self._llm_gen += 1
        gen = self._llm_gen
        self._llm_box.setVisible(False)
        cfg = self._app_cfg
        if cfg is None:
            return
        try:
            if not cfg.llm_enabled:
                return
            from core.llm_explain import explain
            from core.maintenance_manager import CallWorker
            from core.ollama_client import OllamaClient, OllamaError
            from ui.widgets.surface_scan_panel import keep_alive
            client = OllamaClient(
                endpoint=cfg.llm_endpoint,
                model=cfg.llm_model,
                timeout_s=cfg.llm_timeout_s,
            )
        except OllamaError:
            return
        except Exception:
            logger.exception("LLM explain setup failed")
            return
        mode = cfg.llm_mode
        w = CallWorker(lambda: (explain(snap, result, client, mode), gen))
        keep_alive(w)
        w.done.connect(self._on_llm_done)
        self._llm_worker = w
        w.start()

    def _on_llm_done(self, payload) -> None:
        if isinstance(payload, Exception):
            return
        text, gen = payload
        if gen != self._llm_gen or not text:
            return
        self._llm_text.setText(text)
        self._llm_box.setVisible(True)

    def _show_unknown(self) -> None:
        # Ответ уже летевшего LLM-запроса прежнего диска не должен
        # пройти проверку поколения и показать чужое объяснение.
        self._llm_gen += 1
        style = _RISK_CSS["Unknown"]
        self._risk_label.setText(_risk_label_text("Unknown"))
        self._risk_label.setStyleSheet(themed(
            f"font-size: 18px; font-weight: bold; border-radius: 6px; padding: 6px; {style}"
        ))
        self._lifetime_label.setText("—")
        self._confidence_label.setText("—")
        self._factors_label.setText(_("Нет данных для прогноза"))
        self._rec_label.setText("—")
        self._guided_box.setVisible(False)
        self._explain_box.setVisible(False)
        self._llm_box.setVisible(False)
        self._timeline_box.setVisible(False)

    def _display(self, result: dict) -> None:
        risk = result.get("risk", "Unknown")
        style = _RISK_CSS.get(risk, _RISK_CSS["Unknown"])
        self._risk_label.setText(_risk_label_text(risk))
        self._risk_label.setStyleSheet(themed(
            f"font-size: 18px; font-weight: bold; border-radius: 6px; padding: 6px; {style}"
        ))

        lifetime_key = result.get("lifetime", "Unknown")
        self._lifetime_label.setText(_lifetime_label(lifetime_key))

        confidence = result.get("confidence", 0)
        self._confidence_label.setText(f"{confidence}%")

        factors = result.get("factors", [])
        if factors:
            self._factors_label.setText("\n".join(f"• {f}" for f in factors))
        else:
            self._factors_label.setText(_("Нет данных для прогноза"))

        recommendations = result.get("recommendations", [])
        if recommendations:
            self._rec_label.setText("\n".join(f"• {r}" for r in recommendations))
        else:
            self._rec_label.setText(_("Нет данных для прогноза"))

        self._update_explainability(result)
        self._update_guided(result)
        self._update_timeline()

    # Weight → CSS colour for factor rows
    _WEIGHT_CSS = {
        5: "background:#e74c3c; color:white;",
        4: "background:#e67e22; color:white;",
        3: "background:#f39c12; color:white;",
        2: "background:#3498db; color:white;",
        1: "background:#7f8c8d; color:white;",
    }

    # Category → icon
    _CAT_ICON = {
        "health":      "🩺",
        "smart":       "📊",
        "temperature": "🌡",
        "wear":        "⏱",
    }

    def _update_explainability(self, result: dict) -> None:
        structured = result.get("structured_factors", [])
        if not structured:
            self._explain_box.setVisible(False)
            return

        # Clear previous rows
        layout = self._explain_grid_layout
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for row, factor in enumerate(structured):
            # Weight badge
            weight_css = self._WEIGHT_CSS.get(factor.weight, self._WEIGHT_CSS[1])
            badge = QLabel(f"{'●' * factor.weight}")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setMinimumWidth(60)
            badge.setStyleSheet(themed(
                f"border-radius: 3px; padding: 2px 4px; font-size: 10px; {weight_css}"
            ))
            layout.addWidget(badge, row, 0)

            # Label + value
            icon = self._CAT_ICON.get(factor.category, "")
            lbl = QLabel(f"{icon} {factor.label}  →  {factor.value}")
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            lbl.setStyleSheet(themed("font-size: 11px; color: #2c3e50; padding: 2px;"))
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(lbl, row, 1)

        self._explain_box.setVisible(True)

    def _update_guided(self, result: dict) -> None:
        snap = self._store.device(self._current_path) if self._current_path else None
        if snap is None:
            self._guided_box.setVisible(False)
            return
        try:
            action = _guided.recommend(result, snap)
        except Exception:
            logger.exception("GuidedDecisionSupport failed")
            self._guided_box.setVisible(False)
            return

        # Badge
        css = URGENCY_CSS.get(action.urgency, URGENCY_CSS["info"])
        self._guided_badge.setText(action.title)
        self._guided_badge.setStyleSheet(themed(
            f"border-radius: 4px; padding: 4px 10px; {css}"
        ))

        # Message
        self._guided_msg.setText(action.message)

        # CTA button
        if action.cta_view and action.cta_label:
            self._guided_cta.setText(action.cta_label)
            self._guided_cta.setVisible(True)
            try:
                self._guided_cta.clicked.disconnect()
            except TypeError:
                pass
            target_view = action.cta_view
            self._guided_cta.clicked.connect(
                lambda _checked=False, v=target_view: self._navigate_to(v)
            )
        else:
            self._guided_cta.setVisible(False)

        self._guided_box.setVisible(True)

    def _update_timeline(self) -> None:
        """Reload and show confidence timeline if HistoryStore has data."""
        if not self._history_store or not self._current_path:
            self._timeline_box.setVisible(False)
            return
        try:
            rows = self._history_store.prognosis_history(self._current_path, limit=2)
        except Exception:
            self._timeline_box.setVisible(False)
            return
        if len(rows) >= 1:
            self._timeline_widget.reload()
            self._timeline_box.setVisible(True)
        else:
            self._timeline_box.setVisible(False)

    def _navigate_to(self, view_name: str) -> None:
        """Request main window to switch to the named view tab."""
        try:
            parent = self.parent()
            while parent is not None:
                if hasattr(parent, "show_view"):
                    parent.show_view(view_name)
                    return
                parent = parent.parent()
        except Exception:
            logger.debug("_navigate_to: could not find main window", exc_info=True)
