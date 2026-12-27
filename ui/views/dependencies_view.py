"""ui/views/dependencies_view.py — Dependency Center view (TODO 10.5).

Shows all system dependency groups with live install status and allows
privileged installation via pkexec helper (allowlisted packages only).

Security: UI never calls apt/dpkg directly — all installs go through
DepInstaller QThread -> pkexec -> diskmanager-helper.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from core.dependency_checker import (
    DepSeverity,
    DepStatus,
    DependencyItem,
    list_dependencies,
)
from core.dep_installer import (
    SOURCE_ALT_REPO,
    SOURCE_APT,
    SOURCE_LOCAL_DEB,
    DepInstaller,
)
from core.i18n import _
from ui.theme_helpers import themed, semantic
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import information as _info_q

logger = logging.getLogger(__name__)

# Column indices
_COL_NAME    = 0
_COL_BINARY  = 1
_COL_PROFILE = 2
_COL_STATUS  = 3
_COL_IMPACT  = 4
_COL_SOURCE  = 5
_COL_ACTION  = 6
_NCOLS       = 7

# Resolved per call — the palette can change when the theme does.
def _severity_color() -> dict:
    return {
        DepSeverity.HARD:     semantic("error"),
        DepSeverity.FLOW:     semantic("warn"),
        DepSeverity.WARNING:  semantic("warn"),
        DepSeverity.OPTIONAL: semantic("muted"),
    }

def _status_color() -> dict:
    return {
        DepStatus.INSTALLED: semantic("ok"),
        DepStatus.MISSING:   semantic("error"),
        DepStatus.UNKNOWN:   semantic("muted"),
    }


class DependenciesView(QWidget):
    """Full dependency table with Refresh / Install / Install All controls."""

    def __init__(
        self,
        *,
        helper_path: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._helper_path  = helper_path
        self._items: list[DependencyItem] = []
        self._active_installer: Optional[DepInstaller] = None
        self._apt_candidate_cache: dict[str, bool] = {}

        self._build_ui()
        self._refresh()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 2, 8, 2)  # Reduced vertical margins

        # Warning banner
        warn = QLabel(_(
            "⚠ Установка пакетов является привилегированным системным действием. "
            "Будет запрошен пароль администратора через pkexec. "
            "Устанавливайте только пакеты из доверенных источников."
        ))
        warn.setWordWrap(True)
        warn.setStyleSheet(themed(
            "background:#fff3cd;color:#856404;padding:8px;border-radius:4px;font-size:11px;"
        ))
        root.addWidget(warn)

        # Status bar
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setStyleSheet(themed("color:#2c3e50;font-size:11px;padding:2px 0;"))
        root.addWidget(self._status_label)

        # Quick reference legend
        legend_box = QGroupBox(_("Справка по столбцам"))
        legend_layout = QVBoxLayout(legend_box)
        legend_layout.setContentsMargins(12, 8, 12, 8)
        legend_layout.setSpacing(4)

        legend_text = QLabel(_(
            "<b>Компонент</b>: Название пакета или утилиты<br>"
            "<b>Бинарь</b>: Имя исполняемого файла для проверки в системе<br>"
            "<b>Профиль</b>: Группа зависимостей (monitoring, recovery, benchmark и т.д.)<br>"
            "<b>Статус</b>: ✔ Установлен | ✘ Отсутствует | ? Неизвестно<br>"
            "<b>Влияние</b>: Что произойдёт, если пакет отсутствует<br>"
            "<b>Источник</b>: Откуда можно установить (APT, Alt-репозиторий, локальный .deb)<br>"
            "<b>Действие</b>: Кнопка установки или инструкция"
        ))
        legend_text.setWordWrap(True)
        legend_text.setStyleSheet(themed(
            "color:#5d6d7e;font-size:10px;line-height:14px;padding:4px;"
        ))
        legend_layout.addWidget(legend_text)

        # Severity indicators
        severity_text = QLabel(
            _("<b>Цветовая индикация важности:</b> ")
            + themed("<span style='color:#c0392b;font-weight:bold;'>● ") + _("Критичный") + "</span> | "
            + themed("<span style='color:#e67e22;font-weight:bold;'>● ") + _("Важный") + "</span> | "
            + themed("<span style='color:#f39c12;font-weight:bold;'>● ") + _("Рекомендуемый") + "</span> | "
            + themed("<span style='color:#7f8c8d;font-weight:bold;'>● ") + _("Опциональный") + "</span>"
        )
        severity_text.setWordWrap(True)
        severity_text.setStyleSheet(themed("color:#5d6d7e;font-size:10px;line-height:14px;padding:4px;"))
        legend_layout.addWidget(severity_text)

        root.addWidget(legend_box)

        # Legend toggle button
        legend_toggle = QPushButton(_("📋 Скрыть справку"))
        legend_toggle.setStyleSheet(themed(
            "QPushButton{font-size:10px;padding:3px 8px;"
            "border:1px solid #bdc3c7;border-radius:3px;}"
        ))
        legend_toggle.clicked.connect(lambda: self._toggle_legend(legend_box, legend_toggle))
        root.addWidget(legend_toggle)

        # Table
        self._table = QTableWidget(0, _NCOLS)
        self._table.setHorizontalHeaderLabels([
            _("Компонент"), _("Бинарь"), _("Профиль"),
            _("Статус"), _("Влияние"), _("Источник"), _("Действие"),
        ])
        self._table.horizontalHeader().setStretchLastSection(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        # Disable vertical scrolling to show all rows
        self._table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Set row height to fit text content exactly
        self._table.verticalHeader().setDefaultSectionSize(20)
        self._table.verticalHeader().setMinimumSectionSize(18)
        self._table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_BINARY, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_PROFILE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_IMPACT, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_SOURCE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_ACTION, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self._table)

        # Button row - no spacing
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)  # No margins
        btn_row.setSpacing(8)
        self._btn_refresh = QPushButton(_("↻ Проверить снова"))
        self._btn_refresh.setStyleSheet(themed(
            "QPushButton{background:#2980b9;color:white;font-weight:bold;"
            "padding:5px 14px;border-radius:4px;}"
            "QPushButton:hover{background:#3498db;}"
            "QPushButton:disabled{background:#bdc3c7;}"
        ))
        self._btn_refresh.clicked.connect(self._refresh)
        btn_row.addWidget(self._btn_refresh)

        self._btn_install_all = QPushButton(_("⬇ Установить всё рекомендуемое"))
        self._btn_install_all.setStyleSheet(themed(
            "QPushButton{background:#8e44ad;color:white;font-weight:bold;"
            "padding:5px 14px;border-radius:4px;}"
            "QPushButton:hover{background:#9b59b6;}"
            "QPushButton:disabled{background:#bdc3c7;}"
        ))
        self._btn_install_all.clicked.connect(self._install_all_recommended)
        btn_row.addWidget(self._btn_install_all)

        btn_row.addStretch()
        root.addLayout(btn_row)

        # Progress label - compact
        self._progress_label = QLabel("")
        self._progress_label.setWordWrap(True)
        self._progress_label.setStyleSheet(themed("color:#7f8c8d;font-size:11px;padding:2px 0;"))
        self._progress_label.hide()
        root.addWidget(self._progress_label)

    # ------------------------------------------------------------------
    # Data / refresh
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        self._btn_refresh.setEnabled(False)
        self._status_label.setText(_("Проверка зависимостей…"))
        self._items = list_dependencies(helper_path=self._helper_path)
        self._populate_table()
        missing_hard = sum(
            1 for i in self._items
            if i.status == DepStatus.MISSING and i.severity == DepSeverity.HARD
        )
        missing_flow = sum(
            1 for i in self._items
            if i.status == DepStatus.MISSING and i.severity == DepSeverity.FLOW
        )
        installed = sum(1 for i in self._items if i.status == DepStatus.INSTALLED)
        total = len(self._items)
        parts = [f"{installed}/{total} {_('установлено')}"]
        if missing_hard:
            parts.append(f"🔴 {missing_hard} {_('критических')}")
        if missing_flow:
            parts.append(f"🟠 {missing_flow} {_('flow-блокирующих')}")
        status_text = "  •  ".join(parts)
        osc_note = self._opensuperclone_install_note()
        if osc_note:
            status_text += "\n" + osc_note
        self._status_label.setText(status_text)
        self._btn_refresh.setEnabled(True)

    def _populate_table(self) -> None:
        self._table.setRowCount(0)
        for item in self._items:
            row = self._table.rowCount()
            self._table.insertRow(row)

            # Name
            name_cell = QTableWidgetItem(item.display_name)
            sev_color = _severity_color().get(item.severity, semantic("muted"))
            name_cell.setForeground(QColor(sev_color))
            self._table.setItem(row, _COL_NAME, name_cell)

            # Binary
            self._table.setItem(row, _COL_BINARY, QTableWidgetItem(item.binary))

            # Profile
            self._table.setItem(row, _COL_PROFILE, QTableWidgetItem(item.profile))

            # Status
            status_text = {
                DepStatus.INSTALLED: _("✔ Установлен"),
                DepStatus.MISSING:   _("✘ Отсутствует"),
                DepStatus.UNKNOWN:   _("? Неизвестно"),
            }.get(item.status, str(item.status))
            status_cell = QTableWidgetItem(status_text)
            status_cell.setForeground(QColor(_status_color().get(item.status, semantic("muted"))))
            self._table.setItem(row, _COL_STATUS, status_cell)

            # Impact
            impact_cell = QTableWidgetItem(item.impact)
            impact_cell.setToolTip(item.impact)
            self._table.setItem(row, _COL_IMPACT, impact_cell)

            # Source selector (combobox) — only if missing and has installable sources
            installable_sources = [
                s for s in item.install_sources if s.source_type != "setup_script"
            ]
            installable_sources = self._filter_unavailable_apt_sources(installable_sources)
            setup_script_sources = [
                s for s in item.install_sources if s.source_type == "setup_script"
            ]

            if item.status == DepStatus.MISSING and installable_sources:
                combo = QComboBox()
                for src in installable_sources:
                    combo.addItem(src.label, userData=src)
                combo.setToolTip(
                    "\n".join(f"{s.label}: {s.risk_note}" for s in installable_sources)
                )
                self._table.setCellWidget(row, _COL_SOURCE, combo)

                # Install button
                btn = QPushButton(_("Установить"))
                btn.setStyleSheet(themed(
                    "QPushButton{background:#27ae60;color:white;font-weight:bold;"
                    "padding:3px 10px;border-radius:3px;}"
                    "QPushButton:hover{background:#2ecc71;}"
                    "QPushButton:disabled{background:#bdc3c7;}"
                ))
                btn.clicked.connect(
                    lambda checked, r=row, it=item, cb=combo: self._install_item(it, cb)
                )
                self._table.setCellWidget(row, _COL_ACTION, btn)
            elif item.status == DepStatus.MISSING and setup_script_sources:
                # setup_script: no automated install possible — show manual instruction
                src = setup_script_sources[0]
                self._table.setItem(row, _COL_SOURCE, QTableWidgetItem(src.label))
                btn = QPushButton(_("Инструкция"))
                btn.setToolTip(src.risk_note)
                btn.setStyleSheet(themed(
                    "QPushButton{background:#7f8c8d;color:white;font-weight:bold;"
                    "padding:3px 10px;border-radius:3px;}"
                    "QPushButton:hover{background:#95a5a6;}"
                ))
                btn.clicked.connect(
                    lambda checked, note=src.risk_note, name=item.display_name:
                        self._show_manual_instruction(name, note)
                )
                self._table.setCellWidget(row, _COL_ACTION, btn)
            else:
                self._table.setItem(row, _COL_SOURCE, QTableWidgetItem("—"))
                self._table.setItem(row, _COL_ACTION, QTableWidgetItem(""))

        # Ensure rows are sized to text content exactly
        self._table.resizeRowsToContents()
        
        # Auto-adjust table height to show all rows without scroll
        total_height = self._table.horizontalHeader().height()
        for row in range(self._table.rowCount()):
            row_height = self._table.rowHeight(row)
            # Ensure minimum readable height but allow compact sizing
            if row_height < 18:
                row_height = 18
            total_height += row_height
        self._table.setMinimumHeight(total_height)
        self._table.setMaximumHeight(total_height)

    # ------------------------------------------------------------------
    # Install actions
    # ------------------------------------------------------------------

    def _install_item(self, item: DependencyItem, combo: QComboBox) -> None:
        if self._active_installer and self._active_installer.isRunning():
            _info_q(
                self, _("Установка"),
                _("Дождитесь завершения текущей установки.")
            )
            return

        src = combo.currentData()
        if src is None:
            return

        # Show origin warning
        reply = _confirm_q(
            self,
            _("Подтвердите установку"),
            _(
                "Установить: {name}\n"
                "Источник: {label}\n"
                "Происхождение: {note}\n\n"
                "Операция изменит системные пакеты и потребует прав root."
            ).format(
                name=item.display_name,
                label=src.label,
                note=src.risk_note or _("—"),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._start_install(item.binary, src.package, src.source_type,
                            repo_url=getattr(src, "repo_url", ""))

    def _install_all_recommended(self) -> None:
        if self._active_installer and self._active_installer.isRunning():
            _info_q(
                self, _("Установка"),
                _("Дождитесь завершения текущей установки.")
            )
            return

        targets = [
            i for i in self._items
            if i.status == DepStatus.MISSING
            and i.severity in (DepSeverity.HARD, DepSeverity.FLOW, DepSeverity.WARNING)
            and any(s.source_type != "setup_script" for s in i.install_sources)
        ]
        if not targets:
            _info_q(
                self, _("Установка"), _("Все рекомендуемые пакеты уже установлены.")
            )
            return

        names = "\n".join(f"• {t.display_name}" for t in targets)
        reply = _confirm_q(
            self,
            _("Установить всё рекомендуемое"),
            _(
                "Будут установлены следующие пакеты:\n{names}\n\n"
                "Операция потребует прав root через pkexec."
            ).format(names=names),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # Queue sequential installs via QTimer
        self._install_queue = list(targets)
        self._process_install_queue()

    def _show_manual_instruction(self, name: str, note: str) -> None:
        """Show a non-modal info dialog with manual setup instructions."""
        msg = QMessageBox(self)
        msg.setWindowTitle(_("Ручная установка: {name}").format(name=name))
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setText(_("Автоматическая установка недоступна. Выполните вручную:"))
        msg.setDetailedText(note)
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.exec()

    def _process_install_queue(self) -> None:
        if not self._install_queue:
            self._on_queue_done()
            return
        item = self._install_queue.pop(0)
        src = item.install_sources[0]  # use primary source
        self._start_install(
            item.binary, src.package, src.source_type,
            repo_url=getattr(src, "repo_url", ""),
            on_done=self._process_install_queue,
        )

    def _on_queue_done(self) -> None:
        self._set_busy(False)
        self._progress_label.hide()
        _info_q(
            self, _("Установка завершена"),
            _("Все пакеты обработаны. Нажмите «Проверить снова» для обновления статуса.")
        )
        QTimer.singleShot(500, self._refresh)

    def _start_install(
        self,
        binary: str,
        package: str,
        source_type: str,
        *,
        repo_url: str = "",
        on_done=None,
    ) -> None:
        self._set_busy(True)
        installer = DepInstaller(
            package,
            source_type,
            repo_url=repo_url,
            helper_path=self._helper_path,
            parent=self,
        )
        self._active_installer = installer
        self._on_done_callback = on_done

        installer.install_progress.connect(self._on_install_progress)
        installer.install_finished.connect(
            lambda ok, msg: self._on_install_finished(ok, msg, binary)
        )
        installer.start()

    def _on_install_progress(self, msg: str) -> None:
        self._progress_label.setText(msg[:300])
        self._progress_label.show()

    def _on_install_finished(self, success: bool, msg: str, binary: str) -> None:
        color = semantic("ok") if success else semantic("error")
        self._status_label.setStyleSheet(themed(f"color:{color};font-size:11px;padding:2px 0;"))
        self._status_label.setText(msg)
        logger.info("DepInstaller finished binary=%r success=%s msg=%s", binary, success, msg)

        if self._on_done_callback:
            cb = self._on_done_callback
            self._on_done_callback = None
            cb()
        else:
            self._set_busy(False)
            self._progress_label.hide()
            QTimer.singleShot(500, self._refresh)

    def _set_busy(self, busy: bool) -> None:
        self._btn_refresh.setEnabled(not busy)
        self._btn_install_all.setEnabled(not busy)
        # Disable all Install buttons in the table
        for row in range(self._table.rowCount()):
            w = self._table.cellWidget(row, _COL_ACTION)
            if isinstance(w, QPushButton):
                w.setEnabled(not busy)
        if not busy:
            self._status_label.setStyleSheet(themed(
                "color:#2c3e50;font-size:11px;padding:2px 0;"
            ))

    def _filter_unavailable_apt_sources(self, sources: list) -> list:
        """Hide APT source when package has no candidate in current apt cache."""
        apt_pkgs = [src.package for src in sources
                    if src.source_type == SOURCE_APT]
        self._apt_probe_batch(apt_pkgs, force=True)
        return [src for src in sources
                if src.source_type != SOURCE_APT
                or self._apt_candidate_cache.get(src.package, True)]

    def _apt_probe_batch(self, packages: list[str], *,
                         force: bool = False) -> None:
        """One `apt-cache policy` call for all packages — not one
        subprocess each (per-package probing took timeout×N on a slow
        disk). On failure every package keeps candidate=True so sources
        stay visible. LC_ALL=C: apt output is localized (Кандидат:)."""
        pkgs = [p for p in dict.fromkeys(packages)
                if force or p not in self._apt_candidate_cache]
        if not pkgs:
            return
        try:
            proc = subprocess.run(
                ["apt-cache", "policy", *pkgs],
                capture_output=True, text=True, timeout=10, check=False,
                env={**os.environ, "LC_ALL": "C"},
            )
            out = proc.stdout or ""
            # Блоки вида "pkg:\n  Installed: ...\n  Candidate: ..."
            found: set[str] = set()
            for m in re.finditer(
                    r"^([^\s:]+):\n(?:^[ \t].*\n)*?^[ \t]+Candidate:[ \t]*(\S+)",
                    out, re.M):
                found.add(m.group(1))
                self._apt_candidate_cache[m.group(1)] = m.group(2) != "(none)"
            for p in pkgs:
                if p not in found:
                    self._apt_candidate_cache[p] = False
        except Exception:
            for p in pkgs:
                self._apt_candidate_cache[p] = True

    def _apt_has_candidate(self, package: str, *, use_cache: bool = True) -> bool:
        if use_cache:
            cached = self._apt_candidate_cache.get(package)
            if cached is not None:
                return cached
        try:
            proc = subprocess.run(
                ["apt-cache", "policy", package],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env={**os.environ, "LC_ALL": "C"},
            )
            out = proc.stdout or ""
            has_candidate = "Candidate: (none)" not in out and "Candidate:" in out
        except Exception:
            # If we cannot probe apt cache, keep APT source visible.
            has_candidate = True
        self._apt_candidate_cache[package] = has_candidate
        return has_candidate

    def _opensuperclone_install_note(self) -> str:
        """Return a short actionable note when OpenSuperClone cannot be installed via APT."""
        osc_missing = any(
            i.binary == "opensuperclone" and i.status == DepStatus.MISSING
            for i in self._items
        )
        if not osc_missing:
            return ""
        if self._apt_has_candidate("opensuperclone", use_cache=False):
            return ""

        dns_note = ""
        try:
            proc = subprocess.run(
                ["getent", "ahosts", "www.opensuperclone.com"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode != 0 or not (proc.stdout or "").strip():
                dns_note = _(" Также не разрешается DNS для www.opensuperclone.com.")
        except Exception as _exc:
            logger.debug("_opensuperclone_install_note: %s", _exc)

        return _(
            "OpenSuperClone: пакет отсутствует в текущих APT-репозиториях. "
            "Используйте источник Local .deb (рекомендовано: GitHub release "
            "opensuperclone_2.5.0-1_amd64.deb) или Alt repo.{dns_note}"
        ).format(dns_note=dns_note)

    def _toggle_legend(self, legend_box: QGroupBox, toggle_btn: QPushButton) -> None:
        """Toggle visibility of the legend panel."""
        if legend_box.isVisible():
            legend_box.hide()
            toggle_btn.setText(_("📋 Показать справку"))
        else:
            legend_box.show()
            toggle_btn.setText(_("📋 Скрыть справку"))
