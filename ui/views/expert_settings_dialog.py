"""ui/views/expert_settings_dialog.py — «Для специалистов…» (W4.1).

QDialog с расширенными настройками, открываемый кнопкой «Для специалистов…»
на простой странице настроек. Сюда без изменения логики перенесены
из старой SettingsView:

  - «Интерфейс» (технические поля), «Трей ↔ Окно», «Мониторинг»
    (таймаут, телеметрия, длина истории), «Прогноз здоровья»,
    «Уведомления», «Восстановление и безопасность»,
    «Helper / Права доступа», «Дополнительно» (с ExpertModePanel);
  - вкладка «Зависимости и База знаний» (ленивая сборка);
  - вкладка «MCP сервер».

``window_mode`` и ``start_minimized`` намеренно остаются на простой
странице (там ими управляют радиокнопки «Запуск») — двойных писателей
в один ключ конфига нет.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
from PyQt6.QtCore import Qt, pyqtSignal

from core.i18n import _
from core.app_config import AppConfig
from ui.theme_helpers import themed, semantic, primary_button_qss
from ui.widgets.folder_dialog import pick_folder
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)


def _btn(label: str, slot, color: Optional[str] = None) -> QPushButton:
    if color is None:
        color = semantic("info")
    b = QPushButton(label)
    b.setStyleSheet(primary_button_qss(color))
    b.clicked.connect(slot)
    return b


class ExpertSettingsDialog(QDialog):
    """Расширенные настройки для специалистов."""

    settings_saved = pyqtSignal()
    # Импорт профиля переписывает ЛЮБЫЕ секции — простая страница
    # должна перечитаться принудительно (отдельно от обычного save).
    profile_imported = pyqtSignal()

    def __init__(self, app_cfg=None, expert_gate=None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._app_cfg = app_cfg if app_cfg is not None else AppConfig()
        self._expert_gate = expert_gate
        self._deps_built = False
        self._db_updater = None
        self.setWindowTitle(_("Для специалистов"))
        self.resize(720, 640)
        self._build_ui()
        self._load()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        self._tabs = QTabWidget()
        root.addWidget(self._tabs)

        main_scroll = QScrollArea()
        main_scroll.setWidgetResizable(True)
        main_content = QWidget()
        cl = QVBoxLayout(main_content)
        cl.setSpacing(12)
        main_scroll.setWidget(main_content)

        self._grp_ui = self._build_ui_group()
        self._grp_tray = self._build_tray_window_group()
        self._grp_monitoring = self._build_monitoring_group()
        self._grp_prognosis = self._build_prognosis_group()
        self._grp_notifications = self._build_notifications_group()
        self._grp_recovery = self._build_recovery_group()
        self._grp_helper = self._build_helper_group()
        self._grp_advanced = self._build_advanced_group()
        for box in (self._grp_ui, self._grp_tray, self._grp_monitoring,
                    self._grp_prognosis, self._grp_notifications,
                    self._grp_recovery, self._grp_helper, self._grp_advanced):
            cl.addWidget(box)
        cl.addStretch()

        # Dependencies tab content is built lazily on first activation:
        # DependenciesView runs synchronous apt-cache checks that can block
        # the UI for many seconds.
        deps_scroll = QScrollArea()
        deps_scroll.setWidgetResizable(True)
        self._deps_content = QWidget()
        self._deps_layout = QVBoxLayout(self._deps_content)
        self._deps_layout.setSpacing(12)
        deps_scroll.setWidget(self._deps_content)

        mcp_scroll = QScrollArea()
        mcp_scroll.setWidgetResizable(True)
        mcp_content = QWidget()
        mcp_layout = QVBoxLayout(mcp_content)
        mcp_layout.setSpacing(12)
        mcp_scroll.setWidget(mcp_content)
        mcp_layout.addWidget(self._build_mcp_group())
        mcp_layout.addStretch()

        self._tabs.addTab(main_scroll, _("Расширенные"))
        self._tabs.addTab(deps_scroll, _("Зависимости и База знаний"))
        self._tabs.addTab(mcp_scroll, _("MCP сервер"))
        self._tabs.currentChanged.connect(self._ensure_tab_built)

        # Bottom button row
        btn_row = QHBoxLayout()
        self._btn_export = _btn(_("📤  Экспорт профиля"), self._export_profile, semantic("ok"))
        self._btn_import = _btn(_("📥  Импорт профиля"), self._import_profile, semantic("accent"))
        btn_row.addWidget(self._btn_export)
        btn_row.addWidget(self._btn_import)
        btn_row.addStretch()
        self._btn_apply = _btn(_("💾  Применить"), self._save, semantic("info"))
        btn_row.addWidget(self._btn_apply)
        btn_row.addWidget(_btn(_("Закрыть"), self.accept, semantic("muted")))
        root.addLayout(btn_row)

    # --- Group builders (перенесены из прежней SettingsView без изменения
    #     логики; состав групп отражает новую границу simple/expert) ---

    def _build_ui_group(self) -> QGroupBox:
        box = QGroupBox(_("Интерфейс"))
        form = QFormLayout(box)

        # «Сворачивать в трей» и «Запоминать последний диск» живут
        # в основных Настройках — это простые пользовательские опции.
        self._ui_mode = QComboBox()
        self._ui_mode.addItems(["auto", "tray", "window"])
        form.addRow(_("Режим UI:"), self._ui_mode)

        return box

    def _build_tray_window_group(self) -> QGroupBox:
        box = QGroupBox(_("Трей ↔ Окно"))
        form = QFormLayout(box)

        self._open_window_on_critical = QCheckBox(_("Открывать окно при критической ошибке диска"))
        form.addRow("", self._open_window_on_critical)

        self._open_window_on_recovery = QCheckBox(_("Открывать окно при старте/завершении recovery"))
        form.addRow("", self._open_window_on_recovery)

        return box

    def _build_monitoring_group(self) -> QGroupBox:
        box = QGroupBox(_("Мониторинг"))
        form = QFormLayout(box)

        self._smartctl_timeout = QSpinBox()
        self._smartctl_timeout.setRange(5, 120)
        self._smartctl_timeout.setSuffix(_(" сек"))
        form.addRow(_("Таймаут smartctl:"), self._smartctl_timeout)

        self._telemetry_enabled = QCheckBox(_("Включить сбор телеметрии"))
        form.addRow("", self._telemetry_enabled)

        self._history_length = QSpinBox()
        self._history_length.setRange(100, 100000)
        self._history_length.setSingleStep(100)
        form.addRow(_("Длина истории (записей):"), self._history_length)

        return box

    def _build_prognosis_group(self) -> QGroupBox:
        box = QGroupBox(_("Прогноз здоровья"))
        form = QFormLayout(box)

        self._prognosis_enabled = QCheckBox(_("Включить прогнозирование"))
        form.addRow("", self._prognosis_enabled)

        self._conservativeness = QComboBox()
        for val, label in [
            ("low",    _("Низкая (меньше предупреждений)")),
            ("medium", _("Средняя (рекомендуется)")),
            ("high",   _("Высокая (максимальная чувствительность)")),
        ]:
            self._conservativeness.addItem(label, val)
        form.addRow(_("Консервативность:"), self._conservativeness)

        self._auto_recommend_safe_copy = QCheckBox(_("Автоматически рекомендовать Safe Copy"))
        form.addRow("", self._auto_recommend_safe_copy)

        llm_label = QLabel(
            themed(f"<b style='color:#e67e22'>{_('Экспериментально')}</b> — LLM")
        )
        form.addRow(llm_label)

        self._llm_enabled = QCheckBox(_("Включить LLM-слой (объяснения и рекомендации)"))
        form.addRow("", self._llm_enabled)

        self._llm_mode = QComboBox()
        for val, label in [
            ("explain_only", _("Только объяснения")),
            ("recommend",    _("Объяснения + рекомендации")),
        ]:
            self._llm_mode.addItem(label, val)
        form.addRow(_("Режим LLM:"), self._llm_mode)

        self._llm_endpoint = QLineEdit()
        self._llm_endpoint.setPlaceholderText("http://127.0.0.1:11434")
        self._llm_endpoint.setToolTip(
            _("Адрес локального Ollama. Только 127.0.0.1 / localhost — "
              "внешние сервисы запрещены: факты о диске не должны уходить в сеть."))
        form.addRow(_("Ollama endpoint:"), self._llm_endpoint)

        model_row = QHBoxLayout()
        self._llm_model = QComboBox()
        self._llm_model.setEditable(True)
        self._llm_model.setToolTip(
            _("Модель Ollama. Список загружается кнопкой «Обновить». "
              "Пусто — первая установленная."))
        refresh_btn = QPushButton(_("Обновить список"))
        refresh_btn.clicked.connect(self._refresh_llm_models)
        model_row.addWidget(self._llm_model, 1)
        model_row.addWidget(refresh_btn)
        model_w = QWidget()
        model_w.setLayout(model_row)
        form.addRow(_("Модель:"), model_w)

        test_row = QHBoxLayout()
        self._llm_test_btn = _btn(_("Проверить подключение"), self._test_llm_connection)
        test_row.addWidget(self._llm_test_btn)
        test_row.addStretch(1)
        test_w = QWidget()
        test_w.setLayout(test_row)
        form.addRow("", test_w)

        self._llm_status = QLabel("")
        self._llm_status.setWordWrap(True)
        form.addRow("", self._llm_status)

        self._llm_controls = [
            self._llm_mode, self._llm_endpoint, self._llm_model,
            refresh_btn, self._llm_test_btn,
        ]
        self._llm_enabled.toggled.connect(self._update_llm_controls_enabled)

        return box

    def _update_llm_controls_enabled(self) -> None:
        on = self._llm_enabled.isChecked()
        for w in self._llm_controls:
            w.setEnabled(on)

    def _llm_client(self):
        from core.ollama_client import OllamaClient, OllamaError
        try:
            return OllamaClient(
                endpoint=self._llm_endpoint.text().strip(),
                model=self._llm_model.currentText().strip(),
            )
        except OllamaError as exc:
            self._llm_status.setText(
                themed(f"<span style='color:#e74c3c'>{exc}</span>"))
            return None

    def _refresh_llm_models(self) -> None:
        """Подтянуть список установленных моделей из /api/tags."""
        from core.ollama_client import OllamaError, RECOMMENDED_MODELS
        client = self._llm_client()
        if client is None:
            return
        try:
            models = client.list_models()
        except OllamaError as exc:
            self._llm_status.setText(
                themed(f"<span style='color:#e74c3c'>{exc}</span>"))
            return
        current = self._llm_model.currentText().strip()
        self._llm_model.clear()
        if models:
            self._llm_model.addItems(models)
            if current:
                self._llm_model.setCurrentText(current)
            self._llm_status.setText(
                f"<span style='color:{semantic('ok')}'>"
                f"{_('Найдено моделей: {n}').format(n=len(models))}</span>")
        else:
            hint = ", ".join(RECOMMENDED_MODELS)
            self._llm_status.setText(
                themed(f"<span style='color:#e67e22'>"
                       f"{_('Ollama работает, но моделей нет. Лёгкие варианты:')}"
                       f" {hint}</span>"))

    def _test_llm_connection(self) -> None:
        """Проверить endpoint и наличие хотя бы одной модели."""
        from core.ollama_client import OllamaError
        client = self._llm_client()
        if client is None:
            return
        try:
            model = client.resolved_model()
        except OllamaError as exc:
            self._llm_status.setText(
                themed(f"<span style='color:#e74c3c'>{exc}</span>"))
            return
        self._llm_status.setText(
            f"<span style='color:{semantic('ok')}'>"
            f"{_('Подключено. Модель: {m}').format(m=model)}</span>")

    def _build_notifications_group(self) -> QGroupBox:
        box = QGroupBox(_("Уведомления"))
        form = QFormLayout(box)

        self._controller_error_alerts = QCheckBox(_("Уведомлять об ошибках контроллера"))
        form.addRow("", self._controller_error_alerts)

        self._delivery_channel = QComboBox()
        for val, label in [
            ("tray",              _("Трей (системные уведомления)")),
            ("notification",      _("Системные уведомления (notify-send)")),
            ("tray+notification", _("Трей и системные уведомления")),
        ]:
            self._delivery_channel.addItem(label, val)
        form.addRow(_("Канал доставки:"), self._delivery_channel)

        return box

    def _build_recovery_group(self) -> QGroupBox:
        box = QGroupBox(_("Восстановление и безопасность"))
        form = QFormLayout(box)

        self._manual_mode_only = QCheckBox(_("Разрешать деструктивные операции только в Ручном режиме"))
        form.addRow("", self._manual_mode_only)

        self._triple_confirmation = QCheckBox(_("Требовать тройное подтверждение для опасных операций"))
        form.addRow("", self._triple_confirmation)

        log_row = QHBoxLayout()
        self._log_path = QLineEdit()
        self._log_path.setPlaceholderText(_("По умолчанию: ~/.local/share/diskmanager/"))
        log_row.addWidget(self._log_path)
        browse_btn = QPushButton("…")
        browse_btn.setFixedWidth(40)
        browse_btn.clicked.connect(self._browse_log_path)
        log_row.addWidget(browse_btn)
        form.addRow(_("Путь к логам:"), log_row)

        return box

    def _build_helper_group(self) -> QGroupBox:
        box = QGroupBox(_("Helper / Права доступа"))
        form = QFormLayout(box)

        self._helper_path = QLineEdit()
        self._helper_path.setPlaceholderText("/usr/libexec/diskmanager-helper.py")
        form.addRow(_("Путь к helper:"), self._helper_path)

        return box

    def _build_dependencies_group(self) -> QGroupBox:
        box = QGroupBox(_("Зависимости (Dependency Center)"))
        layout = QVBoxLayout(box)
        try:
            from ui.views.dependencies_view import DependenciesView
            helper_path = (
                self._app_cfg.get("permissions", "helper_path")
                if self._app_cfg else None
            )
            deps_view = DependenciesView(helper_path=helper_path or None, parent=box)
            layout.addWidget(deps_view)
        except Exception as _e:
            layout.addWidget(QLabel(_(
                "Dependency Center недоступен: {err}"
            ).format(err=str(_e))))
        return box

    def _build_knowledge_base_group(self) -> QGroupBox:
        box = QGroupBox(_("База знаний"))
        layout = QVBoxLayout(box)

        # Update drivedb section
        sep = QLabel(f"<b>{_('Обновление базы данных smartmontools (drivedb)')}</b>")
        layout.addWidget(sep)

        warn = QLabel(_(
            "⚠ Это привилегированное системное действие. "
            "Будет запрошен пароль администратора через pkexec."
        ))
        warn.setStyleSheet(themed("color: #e67e22;"))
        warn.setWordWrap(True)
        layout.addWidget(warn)

        self._drivedb_status = QLabel("")
        self._drivedb_status.setWordWrap(True)
        self._drivedb_status.setStyleSheet(themed("color: #2c3e50; font-size: 11px;"))
        layout.addWidget(self._drivedb_status)

        self._drivedb_progress = QLabel("")
        self._drivedb_progress.setWordWrap(True)
        self._drivedb_progress.setStyleSheet(themed("color: #7f8c8d; font-size: 11px;"))
        self._drivedb_progress.hide()
        layout.addWidget(self._drivedb_progress)

        btn_row = QHBoxLayout()
        self._btn_update_drivedb = QPushButton(_("Обновить базу smartmontools (update-smart-drivedb)"))
        self._btn_update_drivedb.setStyleSheet(primary_button_qss("#8e44ad", "#9b59b6"))
        self._btn_update_drivedb.clicked.connect(self._on_update_drivedb)
        btn_row.addWidget(self._btn_update_drivedb)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        return box

    def _on_update_drivedb(self) -> None:
        from core.db_updater import DatabaseUpdater
        if self._db_updater and self._db_updater.isRunning():
            return
        self._btn_update_drivedb.setEnabled(False)
        self._drivedb_status.setText(_("Запуск обновления…"))
        self._drivedb_progress.setText("")
        self._drivedb_progress.show()
        helper_path = self._app_cfg.get("permissions", "helper_path") if self._app_cfg else None
        self._db_updater = DatabaseUpdater(helper_path=helper_path or None, parent=self)
        self._db_updater.update_progress.connect(self._on_drivedb_progress)
        self._db_updater.update_finished.connect(self._on_drivedb_finished)
        self._db_updater.start()

    def _on_drivedb_progress(self, msg: str) -> None:
        self._drivedb_progress.setText(msg[:256])

    def _on_drivedb_finished(self, success: bool, msg: str) -> None:
        self._btn_update_drivedb.setEnabled(True)
        self._drivedb_progress.hide()
        color = semantic("ok") if success else semantic("error")
        self._drivedb_status.setStyleSheet(themed(f"color: {color}; font-size: 11px;"))
        self._drivedb_status.setText(msg)

    def _build_advanced_group(self) -> QGroupBox:
        box = QGroupBox(_("Дополнительно"))
        form = QFormLayout(box)
        self._form_advanced = form

        self._debug_logging = QCheckBox(_("Включить отладочное логирование"))
        form.addRow("", self._debug_logging)

        self._show_raw_smart = QCheckBox(_("Показывать сырые блоки SMART в диагностике"))
        form.addRow("", self._show_raw_smart)

        # Expert Mode Gate panel (TODO 10.6)
        if self._expert_gate is not None:
            from ui.views.expert_mode_panel import ExpertModePanel
            self._expert_mode_panel = ExpertModePanel(self._expert_gate)
            form.addRow(self._expert_mode_panel)
        else:
            self._expert_mode_panel = None

        reset_row = QHBoxLayout()
        reset_row.addStretch()
        reset_row.addWidget(_btn(_("Сбросить раздел «Дополнительно»"), lambda: self._restore_section("advanced"), semantic("muted")))
        form.addRow(reset_row)

        return box

    def _build_mcp_group(self) -> QGroupBox:
        box = QGroupBox(_("MCP / AI-интеграция"))
        form = QFormLayout(box)

        note = QLabel(_(
            "MCP работает как отдельный headless-процесс (`diskmanager-mcp`). "
            "GUI не запускает сервер автоматически."
        ))
        note.setWordWrap(True)
        note.setStyleSheet(themed("color:#7f8c8d;font-size:11px;"))
        form.addRow(note)

        self._mcp_enabled = QCheckBox(_("Разрешить использование MCP-конфигурации"))
        form.addRow("", self._mcp_enabled)

        self._mcp_entrypoint = QLineEdit()
        self._mcp_entrypoint.setPlaceholderText("diskmanager-mcp")
        form.addRow(_("Entrypoint:"), self._mcp_entrypoint)

        self._mcp_transport = QComboBox()
        self._mcp_transport.addItem("stdio", "stdio")
        self._mcp_transport.addItem("tcp", "tcp")
        form.addRow(_("Транспорт:"), self._mcp_transport)
        self._mcp_transport.currentIndexChanged.connect(self._update_mcp_transport_ui)

        self._mcp_host = QLineEdit()
        self._mcp_host.setPlaceholderText("127.0.0.1")
        form.addRow(_("TCP host:"), self._mcp_host)

        self._mcp_port = QSpinBox()
        self._mcp_port.setRange(1, 65535)
        self._mcp_port.setValue(8765)
        form.addRow(_("TCP порт:"), self._mcp_port)

        self._mcp_log_level = QComboBox()
        for level in ("debug", "info", "warning", "error"):
            self._mcp_log_level.addItem(level, level)
        form.addRow(_("Уровень логов:"), self._mcp_log_level)

        self._mcp_strict_jsonrpc = QCheckBox(_("Строгий MCP JSON-RPC (initialize/tools/list/tools/call)"))
        form.addRow("", self._mcp_strict_jsonrpc)

        self._mcp_allow_batch = QCheckBox(_("Разрешить batch JSON-RPC запросы"))
        form.addRow("", self._mcp_allow_batch)

        self._mcp_tools_list_changed = QCheckBox(_("Включить notifications/tools/list_changed"))
        form.addRow("", self._mcp_tools_list_changed)

        cfg_hint = QLabel(_(
            "Клиентский пример конфигурации: docs/mcp_client_config.json"
        ))
        cfg_hint.setWordWrap(True)
        cfg_hint.setStyleSheet(themed("color:#7f8c8d;font-size:11px;"))
        form.addRow(cfg_hint)

        return box

    # ------------------------------------------------------------------
    # Load / Save (та же логика, что была в прежней SettingsView,
    # для всех перенесённых ключей)
    # ------------------------------------------------------------------
    def _load(self) -> None:
        cfg = self._app_cfg

        # UI (технические поля)
        _set_combo_by_text(self._ui_mode, cfg.ui_mode)

        # Tray ↔ Window
        self._open_window_on_critical.setChecked(cfg.open_window_on_critical)
        self._open_window_on_recovery.setChecked(cfg.open_window_on_recovery)

        # Monitoring
        self._smartctl_timeout.setValue(cfg.smartctl_timeout)
        self._telemetry_enabled.setChecked(cfg.telemetry_enabled)
        self._history_length.setValue(cfg.history_length)

        # Prognosis
        self._prognosis_enabled.setChecked(cfg.prognosis_enabled)
        _set_combo_by_data(self._conservativeness, cfg.conservativeness)
        self._auto_recommend_safe_copy.setChecked(cfg.auto_recommend_safe_copy)
        self._llm_enabled.setChecked(cfg.llm_enabled)
        _set_combo_by_data(self._llm_mode, cfg.llm_mode)
        self._llm_endpoint.setText(cfg.llm_endpoint)
        self._llm_model.setCurrentText(cfg.llm_model)
        self._update_llm_controls_enabled()

        # Notifications
        self._controller_error_alerts.setChecked(cfg.controller_error_alerts)
        _set_combo_by_data(self._delivery_channel, cfg.delivery_channel)

        # Recovery
        self._manual_mode_only.setChecked(cfg.manual_mode_only)
        self._triple_confirmation.setChecked(cfg.triple_confirmation)
        self._log_path.setText(cfg.log_path)

        # Helper
        self._helper_path.setText(cfg.get("permissions", "helper_path"))

        # Advanced
        self._debug_logging.setChecked(cfg.debug_logging)
        self._show_raw_smart.setChecked(cfg.show_raw_smart)

        # MCP
        self._mcp_enabled.setChecked(cfg.getbool("mcp", "enabled"))
        self._mcp_entrypoint.setText(cfg.get("mcp", "entrypoint"))
        _set_combo_by_data(self._mcp_transport, cfg.get("mcp", "transport"))
        _set_combo_by_data(self._mcp_log_level, cfg.get("mcp", "log_level"))
        self._mcp_strict_jsonrpc.setChecked(cfg.getbool("mcp", "strict_jsonrpc"))
        self._mcp_allow_batch.setChecked(cfg.getbool("mcp", "allow_batch_requests"))
        self._mcp_tools_list_changed.setChecked(cfg.getbool("mcp", "list_changed_notifications"))
        self._mcp_host.setText(cfg.get("mcp", "host"))
        self._mcp_port.setValue(cfg.getint("mcp", "port"))
        self._update_mcp_transport_ui()

    def _save(self) -> None:
        cfg = self._app_cfg

        # UI (технические поля)
        cfg.set("ui", "mode", self._ui_mode.currentText())

        # Tray ↔ Window
        cfg.set("ui", "open_window_on_critical", self._open_window_on_critical.isChecked())
        cfg.set("ui", "open_window_on_recovery", self._open_window_on_recovery.isChecked())

        # Monitoring
        cfg.set("monitoring", "smartctl_timeout", self._smartctl_timeout.value())
        cfg.set("monitoring", "telemetry_enabled", self._telemetry_enabled.isChecked())
        cfg.set("monitoring", "history_length", self._history_length.value())

        # Prognosis
        cfg.set("prognosis", "enabled", self._prognosis_enabled.isChecked())
        cfg.set("prognosis", "conservativeness", self._conservativeness.currentData() or "medium")
        cfg.set("prognosis", "auto_recommend_safe_copy", self._auto_recommend_safe_copy.isChecked())
        cfg.set("prognosis", "llm_enabled", self._llm_enabled.isChecked())
        cfg.set("prognosis", "llm_mode", self._llm_mode.currentData() or "explain_only")
        cfg.set("prognosis", "llm_endpoint",
                self._llm_endpoint.text().strip() or "http://127.0.0.1:11434")
        cfg.set("prognosis", "llm_model", self._llm_model.currentText().strip())

        # Notifications
        cfg.set("notifications", "controller_error_alerts", self._controller_error_alerts.isChecked())
        cfg.set("notifications", "delivery_channel", self._delivery_channel.currentData() or "tray")

        # Recovery
        cfg.set("recovery", "manual_mode_only", self._manual_mode_only.isChecked())
        cfg.set("recovery", "triple_confirmation", self._triple_confirmation.isChecked())
        cfg.set("recovery", "log_path", self._log_path.text().strip())

        # Helper
        cfg.set("permissions", "helper_path", self._helper_path.text().strip())

        # Advanced
        cfg.set("advanced", "debug_logging", self._debug_logging.isChecked())
        cfg.set("advanced", "show_raw_smart", self._show_raw_smart.isChecked())

        # MCP
        cfg.set("mcp", "enabled", self._mcp_enabled.isChecked())
        cfg.set("mcp", "entrypoint", self._mcp_entrypoint.text().strip() or "diskmanager-mcp")
        cfg.set("mcp", "transport", self._mcp_transport.currentData() or "stdio")
        cfg.set("mcp", "host", self._mcp_host.text().strip() or "127.0.0.1")
        cfg.set("mcp", "port", self._mcp_port.value())
        cfg.set("mcp", "log_level", self._mcp_log_level.currentData() or "info")
        cfg.set("mcp", "strict_jsonrpc", self._mcp_strict_jsonrpc.isChecked())
        cfg.set("mcp", "allow_batch_requests", self._mcp_allow_batch.isChecked())
        cfg.set("mcp", "list_changed_notifications", self._mcp_tools_list_changed.isChecked())

        try:
            cfg.save()
            cfg.load()  # reload so runtime objects sharing this instance see changes immediately
            self.settings_saved.emit()
            _info_q(self, _("Настройки сохранены"), _("Настройки успешно сохранены."))
        except Exception as exc:
            logger.error("Failed to save settings: %s", exc)
            _warn_q(self, _("Ошибка сохранения настроек"), str(exc))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _browse_log_path(self) -> None:
        path = pick_folder(self, _("Выберите папку для логов"))
        if path:
            self._log_path.setText(path)

    def _restore_section(self, section: str) -> None:
        reply = _confirm_q(
            self,
            _("Сбросить настройки"),
            _("Сбросить раздел «{section}» до значений по умолчанию?").format(section=section),
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._app_cfg.restore_section_defaults(section)
            self._load()

    def _export_profile(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self, _("Экспорт профиля настроек"), "diskmanager_settings.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            from core.app_config import _DEFAULTS
            profile: dict = {}
            for section in _DEFAULTS:
                if section == "mail":
                    continue  # личные адреса в файл профиля не попадают
                profile[section] = {}
                for key in _DEFAULTS[section]:
                    profile[section][key] = self._app_cfg.get(section, key)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(profile, fh, ensure_ascii=False, indent=2)
            _info_q(self, _("Экспорт"), _("Профиль сохранён: {path}").format(path=path))
        except Exception as exc:
            _warn_q(self, _("Ошибка экспорта"), str(exc))

    def _import_profile(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, _("Импорт профиля настроек"), "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                profile: dict = json.load(fh)
            for section, keys in profile.items():
                if section == "mail":
                    continue  # чужой профиль не должен менять получателя писем
                for key, value in keys.items():
                    self._app_cfg.set(section, key, value)
            self._app_cfg.save()
            self._app_cfg.load()
            # Оба сигнала: profile_imported → принудительная перезагрузка
            # простых полей; settings_saved — для остальных подписчиков,
            # которым важно само изменение настроек.
            self.profile_imported.emit()
            self.settings_saved.emit()
            self._load()
            _info_q(self, _("Импорт"), _("Профиль загружен: {path}").format(path=path))
        except Exception as exc:
            _warn_q(self, _("Ошибка импорта"), str(exc))

    def _ensure_tab_built(self, index: int) -> None:
        if index == 1 and not self._deps_built:
            self._deps_built = True
            from PyQt6.QtWidgets import QApplication
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._deps_layout.addWidget(self._build_dependencies_group())
                self._deps_layout.addWidget(self._build_knowledge_base_group())
                self._deps_layout.addStretch()
            finally:
                QApplication.restoreOverrideCursor()

    def _update_mcp_transport_ui(self) -> None:
        is_tcp = (self._mcp_transport.currentData() == "tcp")
        self._mcp_host.setEnabled(is_tcp)
        self._mcp_port.setEnabled(is_tcp)


# ------------------------------------------------------------------
# Utility helpers
# ------------------------------------------------------------------
def _set_combo_by_text(combo: QComboBox, text: str) -> None:
    idx = combo.findText(text)
    if idx >= 0:
        combo.setCurrentIndex(idx)


def _set_combo_by_data(combo: QComboBox, data: str) -> None:
    for i in range(combo.count()):
        if combo.itemData(i) == data:
            combo.setCurrentIndex(i)
            return
