"""ui/views/settings_view.py — Простая страница «Настройки» (W4.1).

По макету s11_settings.png + блок «Компоненты и обновления»:

    Настройки
      Язык / Оформление
      Запуск: (•) вместе с системой, значок в трее  ( ) окно  ( ) не запускать
      Проверять диски: [каждые 5 минут ▾]
      [✓] Уведомлять, если с диском что-то не так
      [✓] Проверять обновления программы
      Компоненты и обновления (ComponentsPanel)
      [Для специалистов…]            [По умолчанию] [Применить]

Все технические группы (таймаут, история, прогноз, права доступа,
«Дополнительно», MCP, «Зависимости и База знаний») живут в
``ui.views.expert_settings_dialog.ExpertSettingsDialog`` — вход через
ExpertModeGate, как раньше.
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QGroupBox,
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QRadioButton,
    QScrollArea, QVBoxLayout, QWidget,
)
from PyQt6.QtCore import pyqtSignal

from core.i18n import N_, _, LANGUAGE_CHOICES, LANGUAGE_DISPLAY_NAMES, detect_system_language
from core.app_config import AppConfig
from core.autostart_manager import AutostartManager
from ui.theme_helpers import themed, semantic, primary_button_qss, secondary_button_qss
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)

# Фиксированные шаги опроса дисков (секунды) — по спецификации W4.1.
_INTERVAL_STEPS: tuple[tuple[str, int], ...] = (
    (N_("каждую минуту"), 60),
    (N_("каждые 5 минут"), 300),
    (N_("каждые 15 минут"), 900),
    (N_("каждый час"), 3600),
)


def _btn(label: str, slot, color: Optional[str] = None) -> QPushButton:
    # Default resolved per call — semantic() freezes at default-eval time.
    if color is None:
        color = semantic("info")
    b = QPushButton(label)
    b.setStyleSheet(primary_button_qss(color))
    b.clicked.connect(slot)
    return b


class SettingsView(QWidget):
    settings_saved = pyqtSignal()
    # Просьба перезапустить приложение для применения языка —
    # обрабатывает main.py (os.execv); в тестах подписчиков нет.
    language_restart_requested = pyqtSignal()

    def __init__(self, app_cfg=None, expert_gate=None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._app_cfg = app_cfg if app_cfg is not None else AppConfig()
        self._expert_gate = expert_gate
        self._autostart_manager = AutostartManager(AutostartManager.get_current_executable())

        # The expert dialog is built eagerly (hidden): the simple page keeps
        # aliases to its widgets for the legacy expert-mode tests, and its
        # tabs 1–2 stay gated by ExpertModeGate.
        from ui.views.expert_settings_dialog import ExpertSettingsDialog
        self._expert_dialog = ExpertSettingsDialog(
            app_cfg=self._app_cfg, expert_gate=self._expert_gate,
            parent=self)

        # Compatibility aliases — widgets now live inside the dialog.
        self._tabs = self._expert_dialog._tabs
        self._grp_helper = self._expert_dialog._grp_helper
        self._grp_prognosis = self._expert_dialog._grp_prognosis
        self._grp_recovery = self._expert_dialog._grp_recovery
        self._grp_tray = self._expert_dialog._grp_tray
        self._btn_export = self._expert_dialog._btn_export
        self._btn_import = self._expert_dialog._btn_import
        self._expert_mode_panel = self._expert_dialog._expert_mode_panel

        self._expert_dialog.settings_saved.connect(self._on_expert_saved)
        self._expert_dialog.profile_imported.connect(self._on_profile_imported)
        # Импорт эмитит ОБА сигнала подряд — второй (settings_saved) после
        # profile_imported пропускаем, иначе autostart-sync и refresh
        # прогоняются дважды. Emit в Qt синхронный — порядок гарантирован.
        self._import_just_applied = False

        # Dirty-флаги: ключи пишутся только при реальном действии
        # пользователя — «Применить» без правок не затирает сохранённые
        # нестандартные значения (interval_seconds=296, window_mode=hybrid,
        # language=auto). Expert-save обновляет только «нетронутые»
        # виджеты (флаги False); импорт/сброс — всё (force).
        self._interval_src_secs = 0
        self._interval_dirty = False
        self._lang_dirty = False
        self._launch_dirty = False
        self._theme_dirty = False
        self._font_dirty = False
        self._alerts_dirty = False
        self._updates_dirty = False
        self._window_dirty = False

        self._build_ui()
        self._load()
        if self._expert_gate is not None:
            self._expert_gate.changed.connect(self._on_gate_changed)
        self._apply_mode()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        root.addWidget(QLabel(f"<b>{_('Настройки')}</b>"))

        self._grp_ui = self._build_main_group()
        root.addWidget(self._grp_ui)

        self._grp_ai = self._build_ai_group()
        root.addWidget(self._grp_ai)

        # Компоненты и обновления (заголовок + «Проверить сейчас» — внутри панели)
        helper_path = self._app_cfg.get("permissions", "helper_path")
        from ui.views.components_panel import ComponentsPanel
        self._components_panel = ComponentsPanel(
            helper_path=helper_path or None, parent=content)
        root.addWidget(self._components_panel)
        root.addStretch()

        # Bottom button row: [Для специалистов…] … [По умолчанию] [Применить]
        btn_row = QHBoxLayout()
        self._btn_expert = QPushButton(_("Для специалистов…"))
        self._btn_expert.setStyleSheet(secondary_button_qss())
        self._btn_expert.clicked.connect(self._open_expert_dialog)
        btn_row.addWidget(self._btn_expert)
        btn_row.addStretch()
        btn_row.addWidget(_btn(_("По умолчанию"), self._restore_all_defaults,
                               semantic("muted")))
        self._btn_apply = _btn(_("Применить"), self._save, semantic("info"))
        self._btn_apply.setDefault(True)
        btn_row.addWidget(self._btn_apply)
        root.addLayout(btn_row)

    def _build_main_group(self) -> QGroupBox:
        box = QGroupBox("")
        lay = QVBoxLayout(box)
        lay.setSpacing(8)

        # Язык / Оформление — одна строка, как в макете
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel(_("Язык:")))
        self._lang_combo = QComboBox()
        system = LANGUAGE_DISPLAY_NAMES[detect_system_language()]
        self._lang_combo.addItem(_("Язык системы") + f" ({system})", "auto")
        for code, label in LANGUAGE_CHOICES:
            self._lang_combo.addItem(label, code)
        self._lang_combo.currentIndexChanged.connect(
            lambda _i: setattr(self, "_lang_dirty", True))
        row1.addWidget(self._lang_combo)
        row1.addSpacing(24)
        row1.addWidget(QLabel(_("Оформление:")))
        self._theme_combo = QComboBox()
        for val, label in [("system", _("Как в системе")), ("light", _("Светлая")),
                           ("dark", _("Тёмная"))]:
            self._theme_combo.addItem(label, val)
        self._theme_combo.currentIndexChanged.connect(
            lambda _i: setattr(self, "_theme_dirty", True))
        row1.addWidget(self._theme_combo)
        row1.addStretch()
        lay.addLayout(row1)

        # Размер шрифта — отдельная строка, чтобы на крупном масштабе
        # (для слабовидящих) комбо не уезжало за правый край.
        row1b = QHBoxLayout()
        row1b.setSpacing(8)
        row1b.addWidget(QLabel(_("Размер шрифта:")))
        self._font_combo = QComboBox()
        for scale, label in [(100, _("Обычный (100%)")),
                             (125, _("Крупный (125%)")),
                             (150, _("Очень крупный (150%)")),
                             (200, _("Максимальный (200%)"))]:
            self._font_combo.addItem(label, scale)
        self._font_combo.currentIndexChanged.connect(
            lambda _i: setattr(self, "_font_dirty", True))
        row1b.addWidget(self._font_combo)
        row1b.addStretch()
        lay.addLayout(row1b)

        # Запуск — три радиокнопки
        # Столбиком: в ряд не помещались в окно 900 px (французский).
        row2 = QVBoxLayout()
        row2.setSpacing(4)
        row2.addWidget(QLabel(_("Запуск:")))
        self._launch_group = QButtonGroup(box)
        self._radio_auto_tray = QRadioButton(_("вместе с системой, значок в трее"))
        self._radio_auto_window = QRadioButton(_("окно"))
        self._radio_no_autostart = QRadioButton(_("не запускать"))
        for i, r in enumerate(
                (self._radio_auto_tray, self._radio_auto_window,
                 self._radio_no_autostart)):
            self._launch_group.addButton(r, i)
            row2.addWidget(r)
        self._launch_group.buttonToggled.connect(
            lambda *_a: setattr(self, "_launch_dirty", True))
        lay.addLayout(row2)

        # Поведение окна/трея — простые опции, видны всем (не только
        # в диалоге «Для специалистов»).
        self._minimize_to_tray = QCheckBox(
            _("Сворачивать в трей при сворачивании окна"))
        self._minimize_to_tray.toggled.connect(
            lambda _c: setattr(self, "_window_dirty", True))
        lay.addWidget(self._minimize_to_tray)

        self._remember_last_device = QCheckBox(
            _("Запоминать последний выбранный диск"))
        self._remember_last_device.toggled.connect(
            lambda _c: setattr(self, "_window_dirty", True))
        lay.addWidget(self._remember_last_device)

        # Скрытый чекбокс — единая модель «запускать с системой»:
        # дублирует состояние радиокнопок (совместимость со старыми
        # интеграционными тестами автозапуска).
        self._start_with_system = QCheckBox(box)
        self._start_with_system.setVisible(False)

        # Проверять диски — фиксированные интервалы
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(QLabel(_("Проверять диски:")))
        self._interval_combo = QComboBox()
        for label, secs in _INTERVAL_STEPS:
            self._interval_combo.addItem(_(label), secs)
        # Любая смена выбора пользователем — реальное редактирование:
        # тогда Save пишет выбранный шаг, а не исходные секунды.
        self._interval_combo.currentIndexChanged.connect(
            lambda _i: setattr(self, "_interval_dirty", True))
        row3.addWidget(self._interval_combo)
        row3.addStretch()
        lay.addLayout(row3)

        self._status_change_alerts = QCheckBox(
            _("Уведомлять, если с диском что-то не так"))
        self._status_change_alerts.toggled.connect(
            lambda _c: setattr(self, "_alerts_dirty", True))
        lay.addWidget(self._status_change_alerts)

        mail_row = QHBoxLayout()
        self._btn_mail = QPushButton(_("Письма на почту…"))
        self._btn_mail.setStyleSheet(secondary_button_qss())
        self._btn_mail.clicked.connect(self._open_mail_dialog)
        mail_row.addWidget(self._btn_mail)
        mail_row.addStretch()
        lay.addLayout(mail_row)

        self._updates_check = QCheckBox(_("Проверять обновления программы"))
        self._updates_check.toggled.connect(
            lambda _c: setattr(self, "_updates_dirty", True))
        lay.addWidget(self._updates_check)

        return box

    def _build_ai_group(self) -> QGroupBox:
        """Выключатель доступа ИИ (MCP). Действует сразу, без «Применить»."""
        box = QGroupBox(_("Доступ ИИ"))
        lay = QVBoxLayout(box)
        self._ai_access = QCheckBox(
            _("Разрешить ИИ-помощникам пользоваться программой"))
        self._ai_access.toggled.connect(self._on_ai_access_toggled)
        lay.addWidget(self._ai_access)
        self._ai_access_hint = QLabel()
        self._ai_access_hint.setWordWrap(True)
        lay.addWidget(self._ai_access_hint)
        self._ai_levels = {
            "allow_r1": QCheckBox(_("Тесты без записи: самотест, проверка поверхности")),
            "allow_r2": QCheckBox(_("Ремонт файловой системы и тест badblocks")),
            "allow_r3": QCheckBox(_("Опасные действия: перезапись секторов и сброс диска")),
        }
        for key, cb in self._ai_levels.items():
            cb.toggled.connect(
                lambda on, k=key: self._on_ai_level_toggled(k, on))
            lay.addWidget(cb)
        hint = QLabel(_("Эти пункты только позволяют ИИ просить. Каждый раз программа "
                        "покажет запрос, и разрешение выдадите вы — паролем и на время."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addWidget(_btn(_("Отозвать все разрешения ИИ"), self._on_revoke_ai))
        return box

    def _on_revoke_ai(self, _checked: bool = False) -> None:
        from ui.ai_permit_dialog import revoke_all_with_message
        revoke_all_with_message(self)

    def _on_ai_level_toggled(self, key: str, on: bool) -> None:
        if not self._save_ai_flag(key, on, self._ai_levels[key]):
            return
        if not on:
            self._revoke_ai_after_switch_off()

    def _revoke_ai_after_switch_off(self) -> None:
        """Выключили доступ — действующие разрешения больше не нужны."""
        from core import mcp_access
        _done, failed = mcp_access.revoke_all()
        if failed:
            _warn_q(self, _("Доступ ИИ"), _(
                "Не удалось отозвать разрешений: {n}. Перезагрузка компьютера "
                "отменит их наверняка.").format(n=failed))

    def _set_ai_hint(self, on: bool) -> None:
        self._ai_access_hint.setText(
            _("Включено: подключённый ИИ может запрашивать данные о дисках.")
            if on else
            _("Выключено: ИИ ничего не видит и ничего не может запустить. "
              "Уже подключённые ИИ-клиенты теряют доступ сразу."))

    def _on_ai_access_toggled(self, on: bool) -> None:
        if self._save_ai_flag("enabled", on, self._ai_access):
            self._set_ai_hint(on)
            self._sync_ai_levels(on)
            if not on:
                self._revoke_ai_after_switch_off()

    def _sync_ai_levels(self, ai_on: bool) -> None:
        for key, cb in self._ai_levels.items():
            cb.blockSignals(True)
            cb.setChecked(self._app_cfg.getbool("mcp", key))
            cb.blockSignals(False)
            cb.setEnabled(ai_on)

    def _save_ai_flag(self, key: str, on: bool, box: QCheckBox) -> bool:
        prev = self._app_cfg.getbool("mcp", key)
        self._app_cfg.set("mcp", key, on)
        try:
            self._app_cfg.save()
        except Exception as exc:
            logger.error("Failed to save MCP switch: %s", exc)
            # Откат: на диске доступ остался прежним — переключатель и
            # конфиг в памяти не должны показывать несуществующее состояние.
            self._app_cfg.set("mcp", key, prev)
            box.blockSignals(True)
            box.setChecked(prev)
            box.blockSignals(False)
            _warn_q(self, _("Ошибка сохранения настроек"), str(exc))
            return False
        return True

    # ------------------------------------------------------------------
    # Load / Save
    # ------------------------------------------------------------------
    def _load(self) -> None:
        self._load_simple()
        # Диалог держит собственную загрузку — синхронизируем при reload.
        self._expert_dialog._load()

    def _load_simple(self) -> None:
        """Полная перезагрузка полей простой страницы из cfg."""
        self._refresh_simple_from_cfg(force=True)

    def _refresh_simple_from_cfg(self, *, force: bool = False) -> None:
        """Перечитать поля простой страницы из cfg.

        force=False — трогаем только виджеты БЕЗ несохранённых правок
        (dirty-флаги): сохранение в expert-диалоге не сбивает то, что
        пользователь правил, но ещё не применил. force=True (загрузка/
        импорт/сброс) — перезаписываем всё и сбрасываем dirty-флаги.
        """
        cfg = self._app_cfg

        # Доступ ИИ — без dirty-флага: переключатель применяется сразу
        ai_on = cfg.getbool("mcp", "enabled")
        self._ai_access.blockSignals(True)
        self._ai_access.setChecked(ai_on)
        self._ai_access.blockSignals(False)
        self._set_ai_hint(ai_on)
        self._sync_ai_levels(ai_on)

        # Язык / оформление
        if force or not self._lang_dirty:
            _set_combo_by_data(self._lang_combo, cfg.language or "auto")
            self._lang_dirty = False
        if force or not self._theme_dirty:
            _set_combo_by_data(self._theme_combo, cfg.theme)
            self._theme_dirty = False
        if force or not self._font_dirty:
            _set_combo_by_data(self._font_combo, cfg.font_scale)
            self._font_dirty = False

        # Запуск
        if force or not self._launch_dirty:
            if not cfg.start_with_system:
                self._radio_no_autostart.setChecked(True)
            elif cfg.window_mode == "window-first" and not cfg.start_minimized:
                self._radio_auto_window.setChecked(True)
            else:
                self._radio_auto_tray.setChecked(True)
            self._start_with_system.setChecked(cfg.start_with_system)
            self._launch_dirty = False

        # Интервал: ближайший шаг; исходные секунды сохраняем отдельно —
        # нестандартное значение не перезаписывается без правки пользователя.
        if force or not self._interval_dirty:
            secs = cfg.interval_seconds
            self._select_nearest_interval(secs)
            self._interval_src_secs = secs
            self._interval_dirty = False

        if force or not self._alerts_dirty:
            self._status_change_alerts.setChecked(cfg.status_change_alerts)
            self._alerts_dirty = False

        if force or not self._updates_dirty:
            raw_updates = cfg.get("updates", "check_enabled")
            enabled = raw_updates.strip().lower() not in ("false", "0", "no")
            self._updates_check.setChecked(enabled)
            self._updates_dirty = False

        if force or not self._window_dirty:
            self._minimize_to_tray.setChecked(cfg.minimize_to_tray)
            self._remember_last_device.setChecked(cfg.remember_last_device)
            self._window_dirty = False

    def _select_nearest_interval(self, secs: int) -> None:
        best = min(range(self._interval_combo.count()),
                   key=lambda i: abs(self._interval_combo.itemData(i) - secs))
        self._interval_combo.setCurrentIndex(best)

    def _current_interval_seconds(self) -> int:
        return int(self._interval_combo.currentData())

    def _save(self) -> None:
        cfg = self._app_cfg
        old_lang = cfg.language
        old_theme = cfg.theme

        # Язык / оформление — пишем только при реальном изменении:
        # language=auto не должен превращаться в «ru» от Apply без правок.
        if self._lang_dirty:
            cfg.set("ui", "language", self._lang_combo.currentData() or "auto")
        lang_written = self._lang_dirty
        # Тему пишем только после реальной правки — Apply без неё не должен
        # затирать нестандартное значение, которое комбо не смог отобразить.
        new_theme = self._theme_combo.currentData() or "system"
        theme_changed = self._theme_dirty and new_theme != old_theme
        if theme_changed:
            cfg.set("ui", "theme", new_theme)
        # Масштаб шрифта — только после реальной правки комбо.
        font_changed = False
        if self._font_dirty:
            new_scale = int(self._font_combo.currentData() or 100)
            font_changed = new_scale != cfg.font_scale
            if font_changed:
                cfg.set("ui", "font_scale", new_scale)

        # Запуск — ключи пишем только если радиокнопки менялись:
        # hybrid и window-first+minimized не должны переписываться tray-first.
        start_with_system = cfg.start_with_system
        if self._launch_dirty:
            if self._radio_no_autostart.isChecked():
                start_with_system = False
            else:
                start_with_system = True
                if self._radio_auto_window.isChecked():
                    cfg.set("ui", "start_minimized", False)
                    cfg.set("ui", "window_mode", "window-first")
                else:
                    cfg.set("ui", "start_minimized", True)
                    cfg.set("ui", "window_mode", "tray-first")
            cfg.set("ui", "start_with_system", start_with_system)
        # Compat-мост: скрытый _start_with_system дублирует радиокнопки для
        # старых тестов — если он расходится с конфигом и радио не трогали,
        # это ручная правка (старое значение не должно перекрывать радио).
        if (not self._launch_dirty
                and self._start_with_system.isChecked() != start_with_system):
            start_with_system = self._start_with_system.isChecked()
            cfg.set("ui", "start_with_system", start_with_system)
        self._start_with_system.setChecked(start_with_system)

        # Интервал: пишем только при реальном изменении пользователем;
        # нестандартное сохранённое значение (напр. 296 с) иначе сохраняется.
        secs = (self._current_interval_seconds() if self._interval_dirty
                else self._interval_src_secs)
        cfg.set("monitoring", "interval_seconds", secs)

        # Уведомления и обновления
        cfg.set("notifications", "status_change_alerts",
                self._status_change_alerts.isChecked())
        cfg.set("updates", "check_enabled", self._updates_check.isChecked())
        cfg.set("ui", "minimize_to_tray", self._minimize_to_tray.isChecked())
        cfg.set("ui", "remember_last_device",
                self._remember_last_device.isChecked())

        try:
            cfg.save()
            cfg.load()  # reload so runtime objects sharing this instance see changes immediately

            # Правки применены — сбрасываем dirty-флаги: дальнейший
            # expert-save refresh считает поля «чистыми» и может их
            # перечитывать из cfg.
            self._lang_dirty = False
            self._launch_dirty = False
            self._interval_dirty = False
            self._interval_src_secs = secs
            self._theme_dirty = False
            self._font_dirty = False
            self._alerts_dirty = False
            self._updates_dirty = False
            self._window_dirty = False

            # Sync autostart with config (TODO 10)
            try:
                autostart_success = self._autostart_manager.sync_with_config(start_with_system)
                # enable()/disable() могут вернуть True, не записав файл — сверяем с диском.
                if not autostart_success or self._autostart_manager.is_enabled() != start_with_system:
                    raise OSError("autostart state does not match the setting")
            except Exception as e:
                logger.exception("Autostart sync error: %s", e)
                _warn_q(
                    self,
                    _("Автозапуск"),
                    _("Не удалось изменить автозапуск. Проверьте права на папку ~/.config/autostart."),
                )

            self.settings_saved.emit()
            # Окно «нужен перезапуск» — только если язык был реально записан.
            if lang_written and cfg.language != old_lang:
                reply = _confirm_q(
                    self,
                    _("Настройки сохранены"),
                    _("Для применения языка нужен перезапуск. "
                      "Перезапустить сейчас?"),
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes)
                if reply == QMessageBox.StandardButton.Yes:
                    self.language_restart_requested.emit()
                else:
                    _info_q(
                        self,
                        _("Настройки сохранены"),
                        _("Язык применится при следующем запуске."),
                    )
            elif theme_changed or font_changed:
                _info_q(
                    self,
                    _("Настройки сохранены"),
                    _("Тема и размер шрифта применены."),
                )
            else:
                _info_q(self, _("Настройки сохранены"), _("Настройки успешно сохранены."))
        except Exception as exc:
            logger.error("Failed to save settings: %s", exc)
            _warn_q(self, _("Ошибка сохранения настроек"), str(exc))

    # ------------------------------------------------------------------
    # Expert dialog
    # ------------------------------------------------------------------
    def _open_expert_dialog(self) -> None:
        self._expert_dialog._load()
        self._apply_mode()
        self._expert_dialog.exec()

    def _open_mail_dialog(self) -> None:
        from ui.widgets.mail_alerts_dialog import MailAlertsDialog
        dlg = MailAlertsDialog(self._app_cfg, parent=self)
        if dlg.exec() == MailAlertsDialog.DialogCode.Accepted:
            self.settings_saved.emit()
        dlg.deleteLater()

    def _on_expert_saved(self) -> None:
        """Обычный save в expert-диалоге трогает только expert-секции —
        обновляем лишь виджеты без несохранённых правок пользователя."""
        if self._import_just_applied:
            # settings_saved, идущий парой с profile_imported, — уже
            # обработан с force=True; повторный прогон не нужен.
            self._import_just_applied = False
            return
        self._apply_expert_side_effects(force=False)

    def _on_profile_imported(self) -> None:
        """Импорт профиля может переписать ЛЮБЫЕ ключи, включая простые
        (ui.language, ui.start_with_system…) — полная перезагрузка."""
        self._import_just_applied = True
        self._apply_expert_side_effects(force=True)

    def _apply_expert_side_effects(self, *, force: bool) -> None:
        self._refresh_simple_from_cfg(force=force)
        try:
            self._autostart_manager.sync_with_config(
                self._app_cfg.start_with_system)
        except Exception as e:
            logger.exception("Autostart sync error: %s", e)
        self.settings_saved.emit()

    # ------------------------------------------------------------------
    # Simple / Expert mode (ExpertModeGate — как раньше)
    # ------------------------------------------------------------------
    def _is_expert(self) -> bool:
        return self._expert_gate.enabled if self._expert_gate is not None else True

    @property
    def _interval_minutes(self) -> bool:
        """Compat: старая семантика «упрощённый интерфейс активен» —
        True, пока ExpertModeGate выключен."""
        return not self._is_expert()

    def _on_gate_changed(self, _on: bool) -> None:
        # bound-method receiver — когда view умирает, Qt выбрасывает
        # queued delivery; лямбда (PyQtSlotProxy) всё равно выполнилась
        # бы на удалённом виджете → exception → abort.
        self._apply_mode()

    def _apply_mode(self) -> None:
        expert = self._is_expert()
        # Глубоко технические вкладки диалога (Зависимости, MCP) остаются
        # за ExpertModeGate; вкладка «Расширенные» доступна всегда — в ней
        # ExpertModePanel позволяет включить режим.
        self._tabs.setTabVisible(1, expert)
        self._tabs.setTabVisible(2, expert)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _restore_all_defaults(self) -> None:
        reply = _confirm_q(
            self,
            _("Сбросить все настройки"),
            _("Сбросить ВСЕ настройки до значений по умолчанию? Это действие необратимо."),
        )
        if reply == QMessageBox.StandardButton.Yes:
            from core.app_config import _DEFAULTS
            for section in _DEFAULTS:
                self._app_cfg.restore_section_defaults(section)
            try:
                self._app_cfg.save()
                self._app_cfg.load()
                self.settings_saved.emit()
            except Exception as exc:
                logger.error("Failed to save after restore: %s", exc)
            self._load()


# ------------------------------------------------------------------
# Utility helpers
# ------------------------------------------------------------------
def _set_combo_by_data(combo: QComboBox, data: str) -> None:
    for i in range(combo.count()):
        if combo.itemData(i) == data:
            combo.setCurrentIndex(i)
            return
