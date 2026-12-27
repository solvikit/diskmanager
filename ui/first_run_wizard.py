"""ui/first_run_wizard.py — first-run wizard for DiskManager.

Shown once (ui.first_run_done in config) before the main window:

1. Language + theme pickers (persisted to AppConfig).
2. Component check via core.dependency_checker.list_dependencies —
   friendly display names only, no raw package names on the surface.
3. «Установить недостающее» — queued privileged installs through
   core.dep_installer.DepInstaller (pkexec); failures (e.g. password
   cancelled) keep the wizard open and never block «Начать работу».

Monitoring itself starts in main.py right after the wizard closes —
the wizard only writes settings.
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.app_config import AppConfig
from core.dependency_checker import (
    DepStatus,
    DependencyItem,
    list_dependencies,
)
from core.dep_installer import DepInstaller
from core.i18n import _, LANGUAGE_CHOICES
from ui.theme_helpers import semantic

logger = logging.getLogger(__name__)

_INSTALLABLE = {"apt", "alt_repo", "local_deb", "verified_deb"}

_LANGUAGES = (
    ("auto", _("Язык системы")),
    *LANGUAGE_CHOICES,
)
_THEMES = (
    ("system", "system"),
    ("light", "light"),
    ("dark", "dark"),
)


class FirstRunWizard(QDialog):
    """One-screen first-run wizard: language, theme, components."""

    def __init__(
        self,
        app_cfg: AppConfig,
        *,
        helper_path: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = app_cfg
        self._helper_path = helper_path
        self._items: list[DependencyItem] = []
        self._install_queue: list[tuple[DependencyItem, object]] = []
        self._installer: Optional[DepInstaller] = None
        self._install_failed = False
        self._last_install_error = ""

        self.setWindowTitle(_("Первый запуск DiskManager"))
        self.setMinimumWidth(560)
        self.setModal(True)

        root = QVBoxLayout(self)

        greeting = QLabel(
            _("Добро пожаловать в DiskManager!\n"
              "Проверим компоненты и настроим базовые параметры — это займёт минуту."))
        greeting.setWordWrap(True)
        root.addWidget(greeting)

        # --- language / theme ------------------------------------------------
        prefs = QGroupBox(_("Язык и тема"))
        form = QFormLayout(prefs)
        self._lang_combo = QComboBox()
        for key, label in _LANGUAGES:
            self._lang_combo.addItem(label, key)
        cur_lang = self._cfg.get("ui", "language") or "auto"
        idx = self._lang_combo.findData(cur_lang)
        self._lang_combo.setCurrentIndex(max(0, idx))
        form.addRow(_("Язык интерфейса:"), self._lang_combo)

        self._theme_combo = QComboBox()
        theme_labels = {
            "system": _("Системная"), "light": _("Светлая"), "dark": _("Тёмная"),
        }
        for key, _label in _THEMES:
            self._theme_combo.addItem(theme_labels.get(key, key), key)
        cur_theme = self._cfg.get("ui", "theme") or "system"
        idx = self._theme_combo.findData(cur_theme)
        self._theme_combo.setCurrentIndex(max(0, idx))
        form.addRow(_("Тема:"), self._theme_combo)
        root.addWidget(prefs)

        # --- components ------------------------------------------------------
        deps = QGroupBox(_("Компоненты"))
        dv = QVBoxLayout(deps)
        self._dep_list = QListWidget()
        self._dep_list.setMaximumHeight(180)
        self._dep_list.setWordWrap(True)
        dv.addWidget(self._dep_list)

        row = QHBoxLayout()
        self._install_btn = QPushButton(_("Установить недостающее"))
        self._install_btn.clicked.connect(self._install_missing)
        row.addWidget(self._install_btn)
        self._dep_status = QLabel("")
        self._dep_status.setWordWrap(True)
        row.addWidget(self._dep_status, 1)
        dv.addLayout(row)
        root.addWidget(deps)

        note = QLabel(
            _("Мониторинг дисков запустится автоматически после закрытия мастера.")
        )
        note.setWordWrap(True)
        root.addWidget(note)

        start_row = QHBoxLayout()
        start_row.addStretch(1)
        self._start_btn = QPushButton(_("Начать работу"))
        self._start_btn.setDefault(True)
        self._start_btn.clicked.connect(self._finish)
        start_row.addWidget(self._start_btn)
        root.addLayout(start_row)

        self.refresh_components()

    # ------------------------------------------------------------------
    # Components
    # ------------------------------------------------------------------
    def refresh_components(self) -> None:
        """Re-read dependency statuses and rebuild the list."""
        try:
            self._items = list_dependencies(helper_path=self._helper_path)
        except Exception as exc:
            logger.error("FirstRunWizard: dependency scan failed: %s", exc)
            self._items = []
            self._dep_status.setText(
                _("Не удалось проверить компоненты — проверьте в разделе «Зависимости».")
            )
        self._dep_list.clear()
        missing_installable = False
        for it in self._items:
            ok = it.status == DepStatus.INSTALLED
            mark = "✓" if ok else "✗"
            text = f"{mark}  {it.display_name}"
            if not ok and it.impact:
                text += f" — {it.impact}"
            row = QListWidgetItem(text)
            if not ok:
                row.setForeground(QColor(semantic("error")))
            self._dep_list.addItem(row)
            if not ok and any(s.source_type in _INSTALLABLE
                              for s in it.install_sources):
                missing_installable = True
        all_ok = all(i.status == DepStatus.INSTALLED for i in self._items)
        if self._items and all_ok:
            self._dep_status.setText(_("Все компоненты на месте."))
        elif self._items:
            self._dep_status.setText(
                _("Есть недостающие компоненты — часть функций будет недоступна.")
            )
        self._install_btn.setEnabled(missing_installable
                                     and self._installer is None)

    # ------------------------------------------------------------------
    # Installation (queued, pkexec via DepInstaller)
    # ------------------------------------------------------------------
    def _install_missing(self) -> None:
        if self._installer is not None or self._install_queue:
            return
        self._install_btn.setEnabled(False)
        self._start_btn.setEnabled(False)
        self._install_queue = []
        for it in self._items:
            if it.status == DepStatus.INSTALLED:
                continue
            src = next(
                (s for s in it.install_sources if s.source_type in _INSTALLABLE),
                None,
            )
            if src is not None:
                self._install_queue.append((it, src))
        self._install_failed = False
        self._run_next_install()

    def _run_next_install(self) -> None:
        if not self._install_queue:
            self._installer = None
            self._start_btn.setEnabled(True)
            self.refresh_components()
            if self._install_failed:
                tail = f" — {self._last_install_error}" if self._last_install_error else ""
                self._dep_status.setText(
                    _("Установка завершена с ошибками — недостающее можно "
                      "установить позже в разделе «Зависимости».") + tail
                )
            return
        item, src = self._install_queue.pop(0)
        self._dep_status.setText(
            _("Установка {name}…").format(name=item.display_name)
        )
        self._installer = DepInstaller(
            src.package,
            src.source_type,
            repo_url=src.repo_url,
            helper_path=self._helper_path,
            parent=self,
        )
        self._installer.install_finished.connect(self._on_install_finished)
        self._installer.finished.connect(self._on_install_thread_done)
        self._installer.start()

    def _on_install_thread_done(self) -> None:
        """Safety net: if the worker died before emitting install_finished
        (crash), unblock the wizard — every exit path is gated on
        ``self._installer is not None``.
        """
        dead = self.sender()
        if dead is not self._installer or self._installer.isRunning():
            return
        # install_finished was never delivered — treat as failure.
        self._installer = None
        self._install_queue = []
        self._install_failed = True
        self._dep_status.setText(
            _("Установка завершена с ошибками — недостающее можно "
              "установить позже в разделе «Зависимости».")
        )
        self._start_btn.setEnabled(True)
        self._install_btn.setEnabled(True)

    def _on_install_finished(self, ok: bool, message: str) -> None:
        if not ok:
            self._install_failed = True
            self._last_install_error = message
            logger.warning("FirstRunWizard: install failed: %s", message)
            self._dep_status.setText(message)
        self._run_next_install()

    # ------------------------------------------------------------------
    # Finish
    # ------------------------------------------------------------------
    def _finish(self) -> None:
        if self._installer is not None:
            # Never destroy the dialog while a worker thread runs —
            # Qt aborts the app on a live QThread child.
            self._dep_status.setText(
                _("Дождитесь завершения установки компонентов.")
            )
            return
        self._cfg.set("ui", "language", self._lang_combo.currentData())
        self._cfg.set("ui", "theme", self._theme_combo.currentData())
        self._cfg.set("ui", "first_run_done", True)
        try:
            self._cfg.save()
        except Exception as exc:
            logger.error("FirstRunWizard: config save failed: %s", exc)
        self.accept()

    def reject(self) -> None:
        if self._installer is not None:
            self._dep_status.setText(
                _("Дождитесь завершения установки компонентов.")
            )
            return
        # Skipped, but still mark done — otherwise the wizard nags on
        # every launch.  Language/theme stay untouched.
        self._cfg.set("ui", "first_run_done", True)
        try:
            self._cfg.save()
        except Exception as exc:
            logger.error("FirstRunWizard: config save failed: %s", exc)
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._installer is not None:
            self._dep_status.setText(
                _("Дождитесь завершения установки компонентов.")
            )
            event.ignore()
            return
        super().closeEvent(event)
