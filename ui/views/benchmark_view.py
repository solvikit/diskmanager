"""ui/views/benchmark_view.py — Benchmark Module UI (TODO 10.8).

Layout:
  - Left panel: target path selector, mode, gatekeeper status, controls
  - Center: result matrix (4 tests × Read/Write MB/s, IOPS, Latency)
  - Bottom: progress bar, status line, Safe Copy shortcut

Safety rules enforced here:
  - No raw block device targets
  - Health Gatekeeper evaluated before every run
  - yellow → confirm dialog
  - red    → Manual-mode required + type "STRESS"
  - black/unknown → unconditionally blocked
  - Auto-mode → benchmark start disabled
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.benchmark_manager import (
    BenchmarkWorker,
    _DEFAULT_PROFILE,
    is_cache_bound_fs,
    resolve_target_devices,
    target_fstype,
    validate_target_path,
)
from core.benchmark_norms import judge, transport_class
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.health_gatekeeper import GatekeeperVerdict, evaluate, health_label
from core.i18n import _
from core.mounts import lsblk_mountpoints_all
from ui.theme_helpers import semantic, themed
from ui.widgets.folder_dialog import pick_folder
from ui.widgets.message_box import critical as _crit_q, information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)

_BENCH_DIR_NAME = ".diskmanager-bench"

# Column indices for results table
_COL_TEST    = 0
_COL_READ    = 1
_COL_WRITE   = 2
_COL_IOPS_R  = 3
_COL_IOPS_W  = 4
_COL_LAT     = 5
_NUM_COLS    = 6

_COL_HEADERS = [
    _("Тест"),
    _("Чтение MB/s"),
    _("Запись MB/s"),
    _("IOPS (чт)"),
    _("IOPS (зп)"),
    _("Латентность, мс"),
]


class BenchmarkView(QWidget):
    """Performance Benchmark view.

    Public API:
      set_device(path)   — called by main_window when user switches disk
    """

    navigate_to_safe_copy = pyqtSignal(str)   # emitted when "Safe Copy" shortcut clicked

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        op_mode_mgr=None,
        helper_path: Optional[str] = None,
        app_cfg=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store      = store
        self._op_mode_mgr = op_mode_mgr
        self._helper_path = helper_path
        self._app_cfg    = app_cfg
        self._device: Optional[str] = None
        self._worker: Optional[BenchmarkWorker] = None
        self._run_device: Optional[str] = None
        self._run_selected: Optional[str] = None
        self._auto_dir: Optional[Path] = None
        self._cached_fs = False
        self._raw_mode = False
        self._prog_val = 0.0
        self._prog_timer = QTimer(self)
        self._prog_timer.setInterval(200)
        self._prog_timer.timeout.connect(self._tick_progress)
        self._prog_runtime = 30  # runtime текущей фазы, сек
        self._prog_steps = len(_DEFAULT_PROFILE)  # фаз: чтение + запись

        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        if path == self._device:
            # Перевход на страницу без смены диска: результаты/прогресс
            # оставляем — сброс только при реальной смене устройства.
            return
        self._device = path
        snap = self._store.device(path)
        self._update_gatekeeper_banner(snap)
        self._suggest_target_dir()
        self._clear_results()

    def _clear_results(self) -> None:
        """Сбросить результаты/прогресс при смене диска — иначе на экране
        остаются цифры предыдущего замера чужого диска."""
        for i in range(len(_DEFAULT_PROFILE)):
            for col in range(1, _NUM_COLS):
                item = self._table.item(i, col)
                if item:
                    item.setText("—")
        self._verdict_lbl.setText("")
        self._verdict_lbl.setVisible(False)
        self._stop_progress(0)
        self._status_lbl.setText(_("Готов к запуску."))

    def _suggest_target_dir(self) -> None:
        """По умолчанию — служебная папка .diskmanager-bench на первом
        доступном для записи разделе выбранного диска (создаётся и
        удаляется сама)."""
        mps = (lsblk_mountpoints_all() or {}).get(self._device or "") or []
        for mp in mps:
            if os.access(mp, os.W_OK):
                self._path_edit.setText(str(Path(mp) / _BENCH_DIR_NAME))
                return
        self._path_edit.clear()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 8)
        root.setSpacing(8)

        # Title
        title = QLabel(_("Тест скорости"))
        title.setStyleSheet(themed("font-size: 15px; font-weight: bold; color: #2c3e50;"))
        root.addWidget(title)

        # Gatekeeper banner
        self._gate_banner = QLabel()
        self._gate_banner.setWordWrap(True)
        self._gate_banner.setStyleSheet(themed(
            "padding: 6px 10px; border-radius: 4px; font-size: 12px;"
        ))
        root.addWidget(self._gate_banner)
        self._set_banner(_("Выберите диск для оценки перед запуском теста."), "info")

        # Controls row
        root.addWidget(self._build_controls_group())

        # Results matrix
        root.addWidget(self._build_results_group())

        # Progress + status
        root.addWidget(self._build_progress_group())

        # Safe Copy shortcut (shown for red/black devices)
        self._safe_copy_btn = QPushButton(_("Перейти к копированию данных"))
        self._safe_copy_btn.setStyleSheet(themed(
            "QPushButton{background:#e74c3c;color:white;font-weight:bold;padding:6px 14px;"
            "border-radius:4px;} QPushButton:hover{background:#c0392b;}"
        ))
        self._safe_copy_btn.setVisible(False)
        self._safe_copy_btn.clicked.connect(self._on_safe_copy_clicked)
        root.addWidget(self._safe_copy_btn)

        root.addStretch()

    def _build_controls_group(self) -> QGroupBox:
        grp = QGroupBox(_("Параметры запуска"))
        lay = QVBoxLayout(grp)
        lay.setSpacing(6)

        # Target path row
        path_row = QHBoxLayout()
        path_lbl = QLabel(_("Целевая директория:"))
        path_lbl.setMinimumWidth(160)
        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText(
            _("По умолчанию — папка .diskmanager-bench на разделе диска"))
        browse_btn = QPushButton(_("Обзор…"))
        browse_btn.setMinimumWidth(80)
        browse_btn.clicked.connect(self._on_browse)
        path_row.addWidget(path_lbl)
        path_row.addWidget(self._path_edit)
        path_row.addWidget(browse_btn)
        lay.addLayout(path_row)
        note_lbl = QLabel(_("Запись измеряется на временном файле: он удаляется "
                            "после теста, ваши данные не меняются."))
        note_lbl.setWordWrap(True)
        note_lbl.setStyleSheet(
            f"color: {semantic('muted')}; font-size: 11px;")
        lay.addWidget(note_lbl)

        # Buttons row
        btn_row = QHBoxLayout()
        self._start_btn = QPushButton(_("▶  Старт"))
        self._start_btn.setStyleSheet(themed(
            "QPushButton{background:#27ae60;color:white;font-weight:bold;padding:6px 16px;"
            "border-radius:4px;} QPushButton:hover{background:#2ecc71;}"
            "QPushButton:disabled{background:#bdc3c7;color:#7f8c8d;}"
        ))
        self._start_btn.clicked.connect(self._on_start_clicked)

        self._abort_btn = QPushButton(_("⏹  Остановить"))
        self._abort_btn.setStyleSheet(themed(
            "QPushButton{background:#e67e22;color:white;font-weight:bold;padding:6px 16px;"
            "border-radius:4px;} QPushButton:hover{background:#d35400;}"
            "QPushButton:disabled{background:#bdc3c7;color:#7f8c8d;}"
        ))
        self._abort_btn.setEnabled(False)
        self._abort_btn.clicked.connect(self._on_abort_clicked)

        btn_row.addWidget(self._start_btn)
        btn_row.addWidget(self._abort_btn)
        self._graph_btn = QPushButton(_("Быстрый график скорости…"))
        self._graph_btn.setToolTip(
            _("Читает 188 мест по всему диску и рисует скорость. Около "
              "минуты, ничего не записывает."))
        self._graph_btn.clicked.connect(self._on_graph_clicked)
        btn_row.addWidget(self._graph_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        return grp

    def _build_results_group(self) -> QGroupBox:
        grp = QGroupBox(_("Результаты"))
        lay = QVBoxLayout(grp)

        self._table = QTableWidget(len(_DEFAULT_PROFILE), _NUM_COLS)
        self._table.setHorizontalHeaderLabels(_COL_HEADERS)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setAlternatingRowColors(True)
        self._table.setStyleSheet(themed("font-size: 12px;"))

        # Pre-fill test names
        for i, spec in enumerate(_DEFAULT_PROFILE):
            self._table.setItem(i, _COL_TEST, QTableWidgetItem(spec.label))
            for col in range(1, _NUM_COLS):
                self._table.setItem(i, col, QTableWidgetItem("—"))

        self._table.resizeColumnsToContents()
        self._table.setColumnWidth(_COL_TEST, 160)
        lay.addWidget(self._table)

        # Итог словами рядом с цифрами (нормы по типу диска)
        self._verdict_lbl = QLabel("")
        self._verdict_lbl.setWordWrap(True)
        self._verdict_lbl.setStyleSheet(themed("font-size: 12px; font-weight: bold;"))
        self._verdict_lbl.setVisible(False)
        lay.addWidget(self._verdict_lbl)
        return grp

    def _build_progress_group(self) -> QGroupBox:
        grp = QGroupBox(_("Прогресс"))
        lay = QVBoxLayout(grp)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(True)
        lay.addWidget(self._progress)

        self._status_lbl = QLabel(_("Готов к запуску."))
        self._status_lbl.setStyleSheet(themed("font-size: 11px; color: #555;"))
        lay.addWidget(self._status_lbl)

        return grp

    # ------------------------------------------------------------------
    # Gatekeeper banner
    # ------------------------------------------------------------------

    def _update_gatekeeper_banner(self, snap: Optional[DeviceSnapshot]) -> None:
        if snap is None:
            self._set_banner(_("Выберите диск для оценки перед запуском теста."), "info")
            self._safe_copy_btn.setVisible(False)
            return

        decision = evaluate(snap.health_status)

        if decision.verdict == GatekeeperVerdict.ALLOW:
            self._set_banner(
                _("✔  {model} — Состояние: {status}. Benchmark разрешён.").format(
                    model=snap.model or snap.path, status=health_label(snap.health_status)
                ),
                "ok",
            )
            self._safe_copy_btn.setVisible(False)

        elif decision.verdict == GatekeeperVerdict.CONFIRM:
            self._set_banner(
                _("⚠  {model} — Состояние: {status}. Требуется подтверждение перед запуском.").format(
                    model=snap.model or snap.path, status=health_label(snap.health_status)
                ),
                "warning",
            )
            self._safe_copy_btn.setVisible(False)

        elif decision.verdict == GatekeeperVerdict.STRESS:
            self._set_banner(
                _("🔴  {model} — Состояние: {status}. Benchmark заблокирован. "
                  "Требуется Manual-режим + подтверждение STRESS.").format(
                    model=snap.model or snap.path, status=health_label(snap.health_status)
                ),
                "critical",
            )
            self._safe_copy_btn.setVisible(True)

        else:  # BLOCK
            self._set_banner(
                _("⛔  {model} — Статус «{status}»: Benchmark недоступен.").format(
                    model=snap.model or snap.path, status=health_label(snap.health_status)
                ),
                "critical",
            )
            self._safe_copy_btn.setVisible(True)

    def _set_banner(self, text: str, level: str = "info") -> None:
        colors = {
            "ok":       ("background:#e8f8f0;color:#1e8449;border:1px solid #27ae60;",),
            "info":     ("background:#eaf4fb;color:#1a5276;border:1px solid #2980b9;",),
            "warning":  ("background:#fef9e7;color:#7d6608;border:1px solid #f39c12;",),
            "critical": ("background:#fdf2f2;color:#922b21;border:1px solid #e74c3c;",),
        }
        style = colors.get(level, colors["info"])[0]
        self._gate_banner.setStyleSheet(themed(f"padding:6px 10px;border-radius:4px;font-size:12px;{style}"))
        self._gate_banner.setText(text)

    # ------------------------------------------------------------------
    # Action handlers
    # ------------------------------------------------------------------

    def _on_browse(self) -> None:
        path = pick_folder(
            self,
            _("Выберите директорию для тестового файла"),
            "/home",
        )
        if path:
            self._path_edit.setText(path)

    def _on_graph_clicked(self) -> None:
        if not self._device:
            _warn_q(self, _("Быстрый график скорости"),
                    _("Выберите диск в боковой панели."))
            return
        from ui.widgets.speed_graph_dialog import SpeedGraphDialog
        snap = self._store.device(self._device)
        dlg = SpeedGraphDialog(self._device, snap,
                               helper_path=self._helper_path, parent=self)
        self._graph_dialog = dlg
        dlg.open()
        dlg.start()

    def _on_start_clicked(self) -> None:
        if self._worker and self._worker.isRunning():
            return

        if not self._device:
            _warn_q(self, _("Benchmark"), _("Выберите диск в боковой панели."))
            return

        self._raw_mode = False
        self._cached_fs = False
        self._auto_dir = None

        target_dir = self._path_edit.text().strip()
        if not target_dir:
            self._suggest_target_dir()
            target_dir = self._path_edit.text().strip()

        if not target_dir:
            reply = _warn_q(
                self, _("Benchmark"),
                _("У диска нет доступной для записи ФС — целевую директорию "
                  "указать нельзя. Выполнить прямой замер {dev} "
                  "(только чтение, без ФС)?").format(dev=self._device),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._raw_mode = True
        else:
            p_dir = Path(target_dir)
            if not p_dir.is_dir() and p_dir.name == _BENCH_DIR_NAME:
                try:
                    p_dir.mkdir(parents=True, exist_ok=True)
                    self._auto_dir = p_dir
                except OSError as exc:
                    _crit_q(
                        self, _("Недопустимый путь"),
                        _("Не удалось создать директорию теста: {err}").format(err=exc),
                    )
                    return

            ok, err = validate_target_path(target_dir)
            if not ok:
                _crit_q(self, _("Недопустимый путь"), err)
                return
            self._cached_fs = is_cache_bound_fs(target_dir)

        # Gatekeeper must evaluate the device(s) that actually host target_dir —
        # fio writes there, not necessarily to the disk selected in the panel.
        # A volume may span several physical disks (multi-PV LVM/RAID): check
        # every one and gate on the worst verdict.
        target_devices = ([] if self._raw_mode
                          else resolve_target_devices(target_dir))
        test_devices = target_devices or [self._device]
        test_device = test_devices[0]
        foreign_devs = bool(target_devices and target_devices != [self._device])
        unknown_dev = bool(not target_devices and not self._raw_mode)
        if foreign_devs:
            logger.info(
                "BenchmarkView: target_dir %s backed by %s (selected: %s)",
                target_dir, target_devices, self._device,
            )

        _severity = {
            GatekeeperVerdict.ALLOW: 0,
            GatekeeperVerdict.CONFIRM: 1,
            GatekeeperVerdict.STRESS: 2,
            GatekeeperVerdict.BLOCK: 3,
        }
        decision, health = None, "Unknown"
        for dev in test_devices:
            snap = self._store.device(dev)
            dev_health = snap.health_status if snap else "Unknown"
            d = evaluate(dev_health)
            if decision is None or _severity[d.verdict] > _severity[decision.verdict]:
                decision, health = d, dev_health

        # --- Auto-mode gate ---
        if self._op_mode_mgr is not None:
            if self._op_mode_mgr.is_auto():
                _warn_q(
                    self,
                    _("Benchmark заблокирован"),
                    _("Запуск Benchmark в Auto-режиме запрещён.\n"
                      "Переключитесь в Manual-режиме через трей."),
                )
                return

        # --- Gatekeeper: BLOCK ---
        if decision.verdict == GatekeeperVerdict.BLOCK:
            _crit_q(
                self,
                _("Benchmark недоступен"),
                f"{decision.message}\n\n{decision.detail}",
            )
            return

        # --- Сводный диалог: все предупреждения и подтверждения в ОДНОМ окне ---
        warnings = []
        if self._cached_fs:
            fst = target_fstype(target_dir) or "fuse"
            warnings.append(
                _("Целевая ФС ({fst}) работает через FUSE/кэш — direct-I/O "
                  "игнорируется и результаты будут завышены (скорость ОЗУ, "
                  "не диска).").format(fst=fst))
        if foreign_devs:
            warnings.append(
                _("Целевая директория находится на устройствах: {dev}. "
                  "Проверка состояния выполнена для них.").format(
                    dev=", ".join(target_devices)))
        if unknown_dev:
            warnings.append(
                _("Не удалось определить физическое устройство для {dir} — "
                  "проверка состояния не выполнена.").format(dir=target_dir))
        if decision.verdict == GatekeeperVerdict.CONFIRM:
            warnings.append(f"{decision.message}\n{decision.detail}")

        def _abandon() -> None:
            if self._auto_dir is not None:
                try:
                    self._auto_dir.rmdir()
                except OSError:
                    pass
                self._auto_dir = None

        def _ask_combined(question: str) -> bool:
            reply = _warn_q(
                self,
                _("Benchmark"),
                "\n\n".join(warnings + [question]),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            return reply == QMessageBox.StandardButton.Yes

        # raw_mode тут ещё False: target_devices = диски под целевой папкой
        if target_devices == [test_device]:
            raw_question = _(
                "Выполнить вместо этого прямой замер {dev}? Чтение пойдёт "
                "напрямую с диска, запись — через временный файл.")
        else:
            raw_question = _(
                "Выполнить вместо этого прямой замер {dev} "
                "(только чтение, без ФС)?")
        raw_question = raw_question.format(dev=test_device)

        if decision.verdict == GatekeeperVerdict.STRESS:
            if warnings or self._cached_fs:
                q = raw_question if self._cached_fs else _("Продолжить?")
                if not _ask_combined(q):
                    _abandon()
                    return
                if self._cached_fs:
                    self._raw_mode = True
            if not self._confirm_stress_dialog(decision):
                _abandon()
                return
        elif decision.verdict == GatekeeperVerdict.CONFIRM or unknown_dev:
            q = raw_question if self._cached_fs else _("Продолжить?")
            if not _ask_combined(q):
                _abandon()
                return
            if self._cached_fs:
                self._raw_mode = True
        elif self._cached_fs:
            # ALLOW + кэш-ФС: предлагаем честный raw-замер (без gatekeeper-текста)
            if not _ask_combined(raw_question):
                _abandon()
                return
            self._raw_mode = True

        self._reset_table()
        self._start_worker(decision, target_dir, health, test_device,
                         raw=self._raw_mode)

    def _on_abort_clicked(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.request_abort()
            self._status_lbl.setText(_("Прерывание… ожидайте завершения текущего теста."))

    def _on_safe_copy_clicked(self) -> None:
        self.navigate_to_safe_copy.emit(self._device or "")

    # ------------------------------------------------------------------
    # Confirmation dialogs
    # ------------------------------------------------------------------

    def _confirm_stress_dialog(self, decision) -> bool:
        """Hard-gate dialog: user must type STRESS to proceed."""
        dlg = QDialog(self)
        dlg.setWindowTitle(_("Benchmark — Критическое состояние диска"))
        lay = QVBoxLayout(dlg)

        warn_lbl = QLabel(f"<b>{decision.message}</b>")
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet(themed("color:#c0392b;"))
        lay.addWidget(warn_lbl)

        detail_lbl = QLabel(decision.detail)
        detail_lbl.setWordWrap(True)
        lay.addWidget(detail_lbl)

        prompt_lbl = QLabel(
            _('<br>Для продолжения введите <b>STRESS</b> в поле ниже:')
        )
        prompt_lbl.setWordWrap(True)
        lay.addWidget(prompt_lbl)

        stress_edit = QLineEdit()
        stress_edit.setPlaceholderText("STRESS")
        lay.addWidget(stress_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        for std in (QDialogButtonBox.StandardButton.Ok,
                    QDialogButtonBox.StandardButton.Cancel):
            btn = buttons.button(std)
            if btn is not None:
                btn.setIcon(QIcon())
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setEnabled(False)
        ok_btn.setText(_("Продолжить"))
        buttons.rejected.connect(dlg.reject)
        buttons.accepted.connect(dlg.accept)
        stress_edit.textChanged.connect(
            lambda t: ok_btn.setEnabled(t.strip() == "STRESS")
        )
        lay.addWidget(buttons)

        return dlg.exec() == QDialog.DialogCode.Accepted

    # ------------------------------------------------------------------
    # Worker lifecycle
    # ------------------------------------------------------------------

    def _start_worker(self, decision, target_dir: str, health: str,
                      device: str | None = None, raw: bool = False) -> None:
        # Цель замера может лежать на другом диске (путь на разделе B
        # при выбранном A) — это легальный сценарий. «Стейл» определяем
        # по смене ВЫБОРА в селекторе, а не по фактической цели.
        self._run_selected = self._device
        self._run_device = device or self._device
        self._worker = BenchmarkWorker(
            device=device or self._device,
            health_status=health,
            target_dir=target_dir,
            gatekeeper_decision=decision,
            raw_device=(device or self._device) if raw else None,
            helper_path=self._helper_path,
        )
        self._prog_steps = len(_DEFAULT_PROFILE) * (
            2 if self._worker.write_enabled else 1)
        self._worker.benchmark_started.connect(self._on_started)
        self._worker.benchmark_progress.connect(self._on_progress)
        self._worker.benchmark_finished.connect(self._on_finished)
        self._worker.benchmark_failed.connect(self._on_failed)
        self._worker.benchmark_aborted.connect(self._on_aborted)
        self._worker.start()

        self._start_btn.setEnabled(False)
        self._abort_btn.setEnabled(True)
        # Busy-режим до первого эмита воркера: проверки, создание
        # тестового файла и старт fio занимают секунды — полоса должна
        # показывать, что процесс идёт, а не стоять на 0%.
        self._progress.setRange(0, 0)
        self._status_lbl.setText(_("Запуск бенчмарка…"))

    @pyqtSlot(str, str, str)
    def _on_started(self, device: str, path: str, profile: str) -> None:
        if path == device:
            # raw-режим: helper проверяет устройство и поднимает первый fio —
            # до первого эмита может пройти заметное время
            text = _("Подготовка: проверка устройства и запуск первого теста…")
        else:
            text = _("Подготовка: создание временного файла и запуск первого теста…")
        self._status_lbl.setText(text)
        logger.info("BenchmarkView: started device=%s path=%s", device, path)

    @pyqtSlot(str, int, float, float, float, float)
    def _on_progress(
        self,
        stage: str,
        pct: int,
        iops: float,
        read_mbps: float,
        write_mbps: float,
        temp: float,
    ) -> None:
        if self._run_selected != self._device:
            return  # прогон диска, который уже не выбран — экран не трогаем
        # Первый живой эмит — выходим из busy-режима в обычные 0..100.
        self._progress.setRange(0, 100)
        if pct > 0:
            # эмит на границе фазы = завершение теста: фиксируем значение
            self._prog_val = float(pct)
            self._progress.setValue(pct)
        # ползём внутрь текущей фазы; скорость — по её runtime_secs
        spec = next((s for s in _DEFAULT_PROFILE if s.name == stage), None)
        self._prog_runtime = spec.runtime_secs if spec else 30
        if not self._prog_timer.isActive() and pct < 100:
            self._prog_timer.start()
        parts = [_("Тест: {stage}").format(stage=stage)]
        if read_mbps > 0:
            parts.append(f"R: {read_mbps:.1f} MB/s")
        if write_mbps > 0:
            parts.append(f"W: {write_mbps:.1f} MB/s")
        if iops > 0:
            parts.append(f"IOPS: {iops:.0f}")
        self._status_lbl.setText("  ·  ".join(parts))

    def _tick_progress(self) -> None:
        """Плавное движение полосы внутри фазы теста между эмитами воркера."""
        span = 100.0 / self._prog_steps
        boundary = min(100.0, (int(self._prog_val / span) + 1) * span)
        step = span / (self._prog_runtime * 1000 / self._prog_timer.interval())
        self._prog_val = min(boundary - 0.2, self._prog_val + step)
        self._progress.setValue(int(self._prog_val))
        if self._prog_val >= boundary - 0.25:
            self._prog_timer.stop()  # ждём настоящий эмит на границе

    def _stop_progress(self, value: int) -> None:
        self._prog_timer.stop()
        self._prog_val = float(value)
        self._progress.setRange(0, 100)
        self._progress.setValue(value)

    @pyqtSlot(dict)
    def _on_finished(self, report: dict) -> None:
        if self._run_selected != self._device:
            # Прогон диска, который уже не выбран: экран не трогаем,
            # но в историю пишем — там у записи своё устройство.
            self._record_report(report)
            self._stop_progress(0)
            self._reset_buttons()
            return
        self._populate_table(report)
        self._stop_progress(100)
        n = len(report.get("results", []))
        pf = report.get("partial_failures", 0)
        if pf:
            self._status_lbl.setText(
                _("Тест завершён: {n} результатов, {pf} с ошибкой.").format(n=n, pf=pf)
            )
            _warn_q(
                self,
                _("Benchmark — частичные ошибки"),
                _("{pf} из {n} тестов завершились с ошибкой.\n"
                  "Результаты с ошибками помечены 'ERR' в таблице.").format(pf=pf, n=n),
            )
        else:
            self._status_lbl.setText(
                _("Тест завершён: {n} результатов.").format(n=n)
            )
        if report.get("write_skipped"):
            self._status_lbl.setText(self._status_lbl.text() + " " + _(
                "Запись не измерялась: на этом диске нет папки, куда можно писать."))
        self._record_report(report)
        self._reset_buttons()
        logger.info("BenchmarkView: finished device=%s partial_failures=%d",
                    report.get("device"), pf)

    @staticmethod
    def _record_report(report: dict) -> None:
        """Скорости и задержки по тестам — в историю проверок диска."""
        device = report.get("device")
        # ноль = не измерено (ошибка, запись пропущена): в историю не пишем
        keys = ("read_mbps", "write_mbps", "read_iops", "write_iops", "latency_us")
        metrics = {
            r["label"]: values
            for r in report.get("results", [])
            if r.get("label") and (values := {k: r[k] for k in keys if r.get(k)})
        }
        if not device or not metrics:
            return
        outcome = ("aborted" if report.get("aborted")
                   else "partial" if report.get("partial_failures") else "info")
        from core.check_recorder import record_check
        record_check(device, "benchmark", outcome, metrics)

    @pyqtSlot(str, str)
    def _on_failed(self, error_code: str, message: str) -> None:
        self._stop_progress(0)
        self._status_lbl.setText(_("Ошибка: {msg}").format(msg=message))
        _crit_q(self, _("Ошибка Benchmark"), message)
        self._reset_buttons()
        logger.warning("BenchmarkView: failed code=%s msg=%s", error_code, message)

    @pyqtSlot(dict)
    def _on_aborted(self, report: dict) -> None:
        if report.get("device") != self._device:
            self._reset_buttons()
            return
        self._populate_table(report)
        self._stop_progress(0)
        self._status_lbl.setText(_("Тест прерван пользователем."))
        self._reset_buttons()
        logger.info("BenchmarkView: aborted device=%s", report.get("device"))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _reset_buttons(self) -> None:
        self._start_btn.setEnabled(True)
        self._abort_btn.setEnabled(False)
        if self._auto_dir is not None:
            try:
                self._auto_dir.rmdir()  # только пустую
            except OSError:
                pass
            self._auto_dir = None

    def _reset_table(self) -> None:
        for i in range(len(_DEFAULT_PROFILE)):
            for col in range(1, _NUM_COLS):
                item = self._table.item(i, col)
                if item:
                    item.setText("…")
        self._verdict_lbl.setText("")
        self._verdict_lbl.setVisible(False)

    def _update_verdict(self, report: dict) -> None:
        """Итог словами: лучший последовательный чтение vs норма для типа диска."""
        seq = [
            float(r.get("read_mbps") or 0)
            for r in report.get("results", [])
            if str(r.get("label", "")).startswith("SEQ") and not r.get("error")
        ]
        mbps = max(seq) if seq else 0.0
        if mbps <= 0:
            self._verdict_lbl.setText("")
            self._verdict_lbl.setVisible(False)
            return

        # Тип и подключение берём только у диска из отчёта: цель теста может
        # отличаться от выбранного диска (target_dir на другом устройстве).
        dev = str(report.get("device") or self._device or "")
        snap = self._store.device(dev) if dev else None
        kind = snap.device_type if snap else ""
        raw_transport = snap.transport if snap else ""
        transport = transport_class(dev, kind, raw_transport) or raw_transport
        # read_mbps из fio — MiB/s: показываем то же число, что и таблица,
        # а сравнение с десятичными нормами делает judge(mib=True).
        verdict, text = judge(kind, transport, mbps, mib=True)

        tone = {"ok": "ok", "slow": "warn",
                "suspicious": "warn"}.get(verdict, "muted")
        self._verdict_lbl.setStyleSheet(themed(
            f"font-size: 12px; font-weight: bold; color: {semantic(tone)};"
        ))
        suffix = ""
        if self._raw_mode:
            suffix = _(" (прямой замер устройства)")
        elif self._cached_fs:
            suffix = _(" (через кэш ФС — ориентировочно)")
        self._verdict_lbl.setText(
            _("Итог: {mbps} МБ/с — {verdict}").format(
                mbps=f"{mbps:.0f}", verdict=text) + suffix
        )
        self._verdict_lbl.setVisible(True)

    def _populate_table(self, report: dict) -> None:
        results = report.get("results", [])
        label_map = {r["label"]: r for r in results}

        for row, spec in enumerate(_DEFAULT_PROFILE):
            r = label_map.get(spec.label)
            if r is None:
                continue

            def _fmt(val: float) -> str:
                return f"{val:.1f}" if val > 0 else "—"

            def _fmt_lat(us: float) -> str:
                if us <= 0:
                    return "—"
                ms = us / 1000.0
                return f"{ms:.2f}" if ms < 10 else f"{ms:.0f}"

            self._table.item(row, _COL_READ).setText(_fmt(r.get("read_mbps", 0)))
            self._table.item(row, _COL_WRITE).setText(_fmt(r.get("write_mbps", 0)))
            self._table.item(row, _COL_IOPS_W).setText(_fmt(r.get("write_iops", 0)))
            self._table.item(row, _COL_IOPS_R).setText(_fmt(r.get("read_iops", 0)))
            self._table.item(row, _COL_LAT).setText(_fmt_lat(r.get("latency_us", 0)))

            # чтение и запись — отдельные замеры: неудача одного не прячет другой
            if r.get("error"):
                for col in (_COL_READ, _COL_IOPS_R, _COL_LAT):
                    self._table.item(row, col).setText("ERR")
            if r.get("write_error"):
                for col in (_COL_WRITE, _COL_IOPS_W):
                    self._table.item(row, col).setText("ERR")
            errors = [r[k] for k in ("error", "write_error") if r.get(k)]
            if errors:
                self._table.item(row, _COL_TEST).setToolTip("\n".join(errors))

        self._update_verdict(report)
