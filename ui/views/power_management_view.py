"""ui/views/power_management_view.py — HDD Power & Acoustic management.

Implements:
- System Mount Gatekeeper (block system disks)
- APM slider (1..254) with visual zones
- Spindown timeout presets mapped to hdparm bytes
- Force standby action
- Optional profile persistence (apply on startup)
"""

from __future__ import annotations

import datetime
import logging
from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from ui.theme_helpers import themed

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.i18n import N_, _
from core.power_manager import (
    SYSTEM_BLOCK_MOUNTPOINTS,
    apply_power_settings_via_helper,
    force_standby_via_helper,
    get_power_profile,
    is_system_mount_gate_blocked,
    load_power_profiles,
    read_power_state_via_helper,
    run_anti_wakeup_shield,
    set_power_profile,
    should_apply_power_profiles_on_startup,
    spindown_minutes_to_raw,
)
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import warning as _warn_q

logger = logging.getLogger(__name__)


class _PowerWorker(QThread):
    finished_result = pyqtSignal(dict)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            result = self._fn(*self._args, **self._kwargs)
        except Exception as exc:
            result = {"ok": False, "error": "worker_exception", "details": str(exc)}
        self.finished_result.emit(result)


class PowerManagementView(QWidget):
    """Power management UI for HDD devices only."""

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        helper_path: Optional[str] = None,
        app_cfg=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._helper_path = helper_path
        self._app_cfg = app_cfg
        self._current_path: Optional[str] = None
        self._current_snapshot: Optional[DeviceSnapshot] = None
        self._all_mounts: list[str] = []
        self._controls_enabled = False
        self._worker: Optional[_PowerWorker] = None
        self._worker_device: Optional[str] = None
        # Контекст «Применить»: диск и параметры захватываются при запуске,
        # чтобы запоздалый ответ не записал профиль на другой диск.
        self._apply_device: Optional[str] = None
        self._apply_params: tuple[int, int] = (0, 0)
        self._apply_persist = False

        self._build_ui()
        self._store.device_updated.connect(self._on_device_updated)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        self._gate_banner = QLabel(_("Выберите HDD для управления питанием."))
        self._gate_banner.setWordWrap(True)
        self._gate_banner.setStyleSheet(themed(
            "font-size: 12px; font-weight: bold; padding: 8px; border-radius: 6px; "
            "background: #eaf4fb; color: #1a5276; border: 1px solid #3498db;"
        ))
        root.addWidget(self._gate_banner)

        self._disk_info = QLabel("—")
        self._disk_info.setStyleSheet(themed("font-size: 12px; color: #555;"))
        root.addWidget(self._disk_info)

        self._pm_group = QGroupBox(_("Управление питанием HDD"))
        pm_layout = QVBoxLayout(self._pm_group)
        pm_layout.setSpacing(10)

        apm_box = QFrame()
        apm_layout = QVBoxLayout(apm_box)
        apm_layout.addWidget(QLabel(f"<b>{_('APM (Advanced Power Management)')}</b>"))

        zone_legend = QLabel(
            _("1-127: энергосбережение · 128-253: баланс · 254: максимальная производительность (сон запрещён)")
        )
        zone_legend.setWordWrap(True)
        zone_legend.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        apm_layout.addWidget(zone_legend)

        self._apm_slider = QSlider(Qt.Orientation.Horizontal)
        self._apm_slider.setRange(1, 254)
        self._apm_slider.setValue(128)
        self._apm_slider.setStyleSheet(themed(
            "QSlider::groove:horizontal {"
            "height: 8px; border-radius: 4px;"
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #27ae60, stop:0.50 #27ae60, stop:0.95 #f1c40f, stop:1 #7f8c8d);"
            "}"
            "QSlider::handle:horizontal {"
            "background: #2c3e50; border: 1px solid #1f2d3a; width: 14px; "
            "margin: -5px 0; border-radius: 7px; }"
        ))
        self._apm_slider.valueChanged.connect(self._on_apm_changed)
        apm_layout.addWidget(self._apm_slider)

        self._apm_value = QLabel("APM: 128")
        self._apm_value.setStyleSheet(themed("font-size: 12px; font-weight: bold; color: #2c3e50;"))
        apm_layout.addWidget(self._apm_value)
        pm_layout.addWidget(apm_box)

        spin_box = QFrame()
        spin_layout = QVBoxLayout(spin_box)
        spin_layout.addWidget(QLabel(f"<b>{_('Таймер сна (Spindown)')}</b>"))
        self._spindown_combo = QComboBox()
        for minutes, label in [
            (0, _("Отключено")),
            (10, _("10 минут")),
            (20, _("20 минут")),
            (30, _("30 минут")),
            (60, _("1 час")),
            (120, _("2 часа")),
        ]:
            self._spindown_combo.addItem(label, spindown_minutes_to_raw(minutes))
        self._spindown_combo.currentIndexChanged.connect(self._on_spindown_changed)
        spin_layout.addWidget(self._spindown_combo)

        self._spindown_warn = QLabel("")
        self._spindown_warn.setWordWrap(True)
        self._spindown_warn.setStyleSheet(themed("font-size: 11px; color: #b9770e;"))
        self._spindown_warn.hide()
        spin_layout.addWidget(self._spindown_warn)
        pm_layout.addWidget(spin_box)

        self._persist_checkbox = QCheckBox(_("Применять при старте системы"))
        pm_layout.addWidget(self._persist_checkbox)

        btn_row = QHBoxLayout()
        self._btn_read_state = QPushButton(_("Прочитать с диска"))
        self._btn_read_state.setToolTip(_(
            "Считает текущие APM и таймер сна с диска "
            "и подставляет их в поля выше."))
        self._btn_apply = QPushButton(_("Применить настройки"))
        self._btn_apply.setToolTip(_(
            "Отправляет на диск выбранные APM и таймер сна."))
        self._btn_force = QPushButton(_("Усыпить диск сейчас"))
        self._btn_force.setToolTip(_(
            "Немедленно останавливает шпиндель (standby). "
            "Используйте перед физическим отключением диска."))
        self._btn_read_state.clicked.connect(self._read_current_state)
        self._btn_apply.clicked.connect(self._apply_settings)
        self._btn_force.clicked.connect(self._force_sleep)
        # В окне 900 px ряд влезает впритык (uk, de): подписи не удлинять.
        btn_row.addWidget(self._btn_read_state)
        btn_row.addWidget(self._btn_apply)
        btn_row.addWidget(self._btn_force)
        btn_row.addStretch()
        pm_layout.addLayout(btn_row)

        root.addWidget(self._pm_group)

        self._status_label = QLabel(_("Готово."))
        self._status_label.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        root.addWidget(self._status_label)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(140)
        self._log.setPlaceholderText(_("Журнал операций питания появится здесь."))
        root.addWidget(self._log)

        # ── Inline help panel ──────────────────────────────────────────
        help_box = QGroupBox(_("Справка — Питание и акустика"))
        help_layout = QVBoxLayout(help_box)
        help_layout.setSpacing(4)

        # QTextDocument-таблица в QLabel не подгоняет ширину под виджет —
        # описания упирались в кромку. Простые абзацы переносятся
        # корректно при любом размере окна.
        def _term(name: str, desc: str) -> str:
            return ("<p style='margin:2px 0;'><span style='font-weight:bold;"
                    "color:#2c3e50;'>" + name + "</span> — " + desc + "</p>")
        help_text = QLabel(themed(
            "<div style='font-size:11px;'>"
            + _term("APM 1–127",
                    _("Энергосбережение. Диск снижает обороты в простое. Небольшие задержки при первом обращении."))
            + _term("APM 128–253",
                    _("Баланс производительности и энергопотребления. Рекомендуется для большинства HDD."))
            + _term("APM 254",
                    _("Максимальная производительность. Диск всегда во вращении — сон невозможен."))
            + _term(_("Spindown (таймер сна)"),
                    _("После указанного простоя диск останавливает шпиндель. "
                      "Значение «Отключено» — шпиндель работает всегда. "
                      "⚠ &lt;30 мин ускоряет механический износ."))
            + _term(_("Усыпить диск сейчас"),
                    _("Немедленно переводит диск в режим standby. "
                      "Используйте перед физическим отключением диска."))
            + _term(_("Anti-Wakeup Shield"),
                    _("Перед сном временно приостанавливает индексирование Baloo, "
                      "чтобы диск не разбудили фоновые службы."))
            + _term(_("Применять при старте"),
                    _("Сохраняет профиль APM+Spindown. Helper применит его автоматически при каждой загрузке."))
            + "<p style='margin:6px 0 2px 0;color:#922b21;'>"
            + _("⛔ Системные диски (/, /boot, /home) заблокированы — управление питанием на них "
                "приведёт к зависанию ОС. Поддерживаются только несистемные HDD (SSD/NVMe управляются прошивкой/APST).")
            + "</p></div>"
        ))
        help_text.setWordWrap(True)
        help_text.setTextFormat(Qt.TextFormat.RichText)
        help_text.setStyleSheet(themed(
            "background:#fafafa; border:1px solid #dde; border-radius:4px; padding:6px;"
        ))
        help_layout.addWidget(help_text)
        root.addWidget(help_box)

        root.addStretch()

    def set_device(self, path: str) -> None:
        self._current_path = path
        snap = self._store.device(path)
        self._current_snapshot = snap
        self._apply_gatekeeper()
        self._load_profile()
        if self._controls_enabled:
            self._read_current_state()

    @pyqtSlot(object)
    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path != self._current_path:
            return
        self._current_snapshot = snap
        self._apply_gatekeeper()

    def _apply_gatekeeper(self) -> None:
        path = self._current_path
        snap = self._current_snapshot
        self._all_mounts = []

        if not path or snap is None:
            self._set_controls_enabled(False)
            self._gate_banner.setText(_("Выберите HDD для управления питанием."))
            self._disk_info.setText("—")
            return

        parts = [path]
        if snap.model:
            parts.append(snap.model)
        if snap.serial:
            parts.append(f"S/N: {snap.serial}")
        if snap.transport:
            parts.append(snap.transport)
        self._disk_info.setText(" · ".join(parts))

        if path.startswith("controller:") or snap.health_status == "ControllerFault":
            self._set_controls_enabled(False)
            self._gate_banner.setText(_("Управление отключено: ошибка контроллера (устройство не инициализировалось)."))
            self._set_gate_style("danger")
            return

        if (snap.device_type or "").upper() != "HDD":
            self._set_controls_enabled(False)
            self._gate_banner.setText(_("Управление отключено: для SSD/NVMe параметры питания управляются прошивкой/OS (APST)."))
            self._set_gate_style("neutral")
            return

        blocked, blocking_mounts, all_mounts = is_system_mount_gate_blocked(path)
        self._all_mounts = all_mounts
        if blocked:
            self._set_controls_enabled(False)
            self._gate_banner.setText(
                self._format_blocked_banner(blocking_mounts, all_mounts)
            )
            self._set_gate_style("danger")
            return

        self._set_controls_enabled(True)
        if all_mounts:
            self._gate_banner.setText(
                self._format_safe_mounts_banner(all_mounts)
            )
            self._set_gate_style("warning")
        else:
            self._gate_banner.setText(_("✔ Управление доступно: несистемный HDD без монтированных разделов."))
            self._set_gate_style("ok")

    # ------------------------------------------------------------------
    # Banner text builders
    # ------------------------------------------------------------------

    # Reasons why each system mountpoint is critical
    _MOUNT_REASON: dict[str, str] = {
        "/":     N_("корневая ФС — ОС немедленно зависнет"),
        "/var":  N_("логи, БД, пакетный менеджер — сбой фоновых служб"),
        "/boot": N_("ядро и загрузчик — невозможен перезапуск ОС"),
        "/usr":  N_("системные бинарники — зависание запущенных программ"),
        "/tmp":  N_("временные файлы ОС — сбой активных процессов"),
    }

    def _mount_reason(self, mp: str) -> str:
        """Return human-readable reason why *mp* blocks spindown."""
        # exact match
        if mp in self._MOUNT_REASON:
            return _(self._MOUNT_REASON[mp])
        # prefix match: /var/lib → use /var reason
        for pfx, reason in self._MOUNT_REASON.items():
            if pfx != "/" and mp.startswith(pfx + "/"):
                return _(reason)
        return _("системный каталог")

    def _format_blocked_banner(self, blocking: list[str], all_mounts: list[str]) -> str:
        lines = [
            _("⛔ Управление отключено: на диске смонтированы системные каталоги."),
            _("Остановка шпинделя или изменение APM приведут к зависанию ОС."),
            "",
        ]
        lines.append(_("Блокирующие точки монтирования:"))
        for mp in sorted(blocking):
            reason = self._mount_reason(mp)
            lines.append(f"  • \u2068{mp}\u2069  —  {reason}")
        non_blocking = [m for m in all_mounts if m not in blocking]
        if non_blocking:
            lines.append("")
            lines.append(_("Прочие монтирования на этом диске (не блокируют):"))
            for mp in sorted(non_blocking):
                lines.append(f"  · \u2068{mp}\u2069")
        return "\n".join(lines)

    def _format_safe_mounts_banner(self, all_mounts: list[str]) -> str:
        lines = [
            _("⚠ Управление доступно: несистемный HDD. Смонтированные разделы:"),
        ]
        for mp in sorted(all_mounts):
            # изоляция: в арабском «/» иначе уезжает в конец пути
            lines.append(f"  · \u2068{mp}\u2069  —  {_('данные/медиа (не критично для ОС)')}")
        lines.append("")
        lines.append(_("Перед сном будет применён Anti-Wakeup Shield (приостановка Baloo)."))
        return "\n".join(lines)

    def _set_gate_style(self, mode: str) -> None:
        if mode == "danger":
            self._gate_banner.setStyleSheet(themed(
                "font-size: 12px; font-weight: bold; padding: 8px; border-radius: 6px; "
                "background: #fdecea; color: #922b21; border: 1px solid #e74c3c;"
            ))
        elif mode == "ok":
            self._gate_banner.setStyleSheet(themed(
                "font-size: 12px; font-weight: bold; padding: 8px; border-radius: 6px; "
                "background: #eafaf1; color: #145a32; border: 1px solid #27ae60;"
            ))
        elif mode == "warning":
            self._gate_banner.setStyleSheet(themed(
                "font-size: 12px; font-weight: bold; padding: 8px; border-radius: 6px; "
                "background: #fef9e7; color: #7d6608; border: 1px solid #f39c12;"
            ))
        else:
            self._gate_banner.setStyleSheet(themed(
                "font-size: 12px; font-weight: bold; padding: 8px; border-radius: 6px; "
                "background: #f4f6f6; color: #566573; border: 1px solid #bdc3c7;"
            ))

    def _set_controls_enabled(self, enabled: bool) -> None:
        self._controls_enabled = enabled
        self._pm_group.setEnabled(enabled)

    def _load_profile(self) -> None:
        if self._app_cfg is None or not self._current_path:
            self._persist_checkbox.setChecked(False)
            return
        profile = get_power_profile(self._app_cfg, self._current_path)
        self._persist_checkbox.setChecked(profile is not None)
        if profile:
            apm = int(profile.get("apm_level", 128))
            spin = int(profile.get("spindown_raw", 0))
            self._apm_slider.setValue(max(1, min(254, apm)))
            idx = self._spindown_combo.findData(spin)
            if idx >= 0:
                self._spindown_combo.setCurrentIndex(idx)
        self._on_apm_changed(self._apm_slider.value())
        self._on_spindown_changed(self._spindown_combo.currentIndex())

    def _read_current_state(self) -> None:
        if not self._controls_enabled or not self._current_path:
            return
        self._status_label.setText(_("Чтение текущего состояния hdparm..."))
        self._start_worker(
            read_power_state_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
            callback=self._on_read_state_finished,
        )

    def _apply_settings(self) -> None:
        if not self._controls_enabled or not self._current_path:
            return
        apm = self._apm_slider.value()
        spin_raw = int(self._spindown_combo.currentData())

        if apm == 254 and spin_raw != 0:
            _warn_q(
                self,
                _("Конфликт настроек"),
                _("APM=254 запрещает сон. Установите таймер «Отключено» или уменьшите APM."),
            )
            return

        if spin_raw != 0:
            shield_enabled = True
            if self._app_cfg is not None:
                try:
                    shield_enabled = self._app_cfg.getbool("power_management", "anti_wakeup_shield")
                except Exception:
                    shield_enabled = True
            if shield_enabled and self._all_mounts:
                shield = run_anti_wakeup_shield(self._all_mounts)
                self._append_log(_("Anti-Wakeup Shield: {res}").format(
                    res="OK" if shield.get("ok") else _("не применён")
                ))

        self._apply_device = self._current_path
        self._apply_params = (apm, spin_raw)
        self._apply_persist = self._persist_checkbox.isChecked()
        self._status_label.setText(_("Применение параметров питания..."))
        self._start_worker(
            apply_power_settings_via_helper,
            device=self._current_path,
            apm_level=apm,
            spindown_raw=spin_raw,
            helper_path=self._helper_path,
            logger_in=logger,
            callback=self._on_apply_finished,
        )

    def _force_sleep(self) -> None:
        if not self._controls_enabled or not self._current_path:
            return
        reply = _confirm_q(
            self,
            _("Усыпить диск сейчас"),
            _("Усыпить диск {dev} немедленно?").format(dev=self._current_path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._status_label.setText(_("Отправка команды standby..."))
        self._start_worker(
            force_standby_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
            callback=self._on_force_sleep_finished,
        )

    def _start_worker(self, fn, *args, callback=None, **kwargs) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._worker_device = self._current_path
        self._worker = _PowerWorker(fn, *args, **kwargs)
        if callback is not None:
            self._worker.finished_result.connect(callback)
        self._worker.finished_result.connect(self._on_worker_done)
        self._btn_apply.setEnabled(False)
        self._btn_force.setEnabled(False)
        self._btn_read_state.setEnabled(False)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_read_state_finished(self, result: dict) -> None:
        if self._worker_device != self._current_path:
            return  # ответ прошлого диска — UI показывает уже другой диск
        if result.get("ok"):
            apm = result.get("apm_level")
            if isinstance(apm, int) and 1 <= apm <= 254:
                self._apm_slider.setValue(apm)
                self._append_log(_("Текущее APM прочитано: {v}").format(v=apm))
            self._status_label.setText(_("Состояние прочитано"))
        else:
            err = result.get("error") or result.get("details") or _("неизвестная ошибка")
            self._status_label.setText(_("Ошибка чтения состояния"))
            self._append_log(_("Ошибка чтения hdparm: {err}").format(err=err))

    @pyqtSlot(dict)
    def _on_apply_finished(self, result: dict) -> None:
        device = self._apply_device
        apm, spin_raw = self._apply_params
        if result.get("ok"):
            # Профиль сохраняем для диска, на который реально применяли
            # параметры — текущий выбор мог уже смениться.
            self._save_persistence_profile(
                apm, spin_raw, device=device, persist=self._apply_persist)
            if device != self._current_path:
                return  # UI обновляем только если диск ещё выбран
            self._append_log(_("Применено: APM={a}, SpindownRaw={s}").format(a=apm, s=spin_raw))
            self._status_label.setText(_("Параметры применены"))
        else:
            stage = result.get("stage", "?")
            details = result.get("result") or result.get("error") or {}
            self._status_label.setText(_("Ошибка применения"))
            self._append_log(_("Ошибка на этапе {stage}: {details}").format(stage=stage, details=details))

    @pyqtSlot(dict)
    def _on_force_sleep_finished(self, result: dict) -> None:
        if self._worker_device != self._current_path:
            return
        if result.get("ok"):
            self._status_label.setText(_("Команда standby отправлена"))
            self._append_log(_("Force Sleep: команда отправлена"))
        else:
            err = result.get("error") or result.get("details") or _("неизвестная ошибка")
            self._status_label.setText(_("Ошибка standby"))
            self._append_log(_("Force Sleep ошибка: {err}").format(err=err))

    @pyqtSlot(dict)
    def _on_worker_done(self, _result: dict) -> None:
        self._btn_apply.setEnabled(self._controls_enabled)
        self._btn_force.setEnabled(self._controls_enabled)
        self._btn_read_state.setEnabled(self._controls_enabled)

    def _save_persistence_profile(self, apm: int, spin_raw: int,
                                  device: Optional[str] = None,
                                  persist: Optional[bool] = None) -> None:
        if device is None:
            device = self._current_path
        if persist is None:
            persist = self._persist_checkbox.isChecked()
        if self._app_cfg is None or not device:
            return
        try:
            set_power_profile(
                self._app_cfg,
                device=device,
                apm_level=apm,
                spindown_raw=spin_raw,
                persist=persist,
            )
            if persist:
                self._app_cfg.set("power_management", "apply_on_startup", True)
            else:
                # Disable global startup flag only when no profiles remain.
                profiles = load_power_profiles(self._app_cfg)
                self._app_cfg.set("power_management", "apply_on_startup", bool(profiles))
            self._app_cfg.save()
            self._app_cfg.load()
            if persist and should_apply_power_profiles_on_startup(self._app_cfg):
                self._append_log(_("Профиль сохранён: будет применяться при старте системы"))
            else:
                self._append_log(_("Профиль не будет применяться автоматически"))
        except Exception as exc:
            self._append_log(_("Не удалось сохранить профиль: {err}").format(err=str(exc)))

    @pyqtSlot(int)
    def _on_apm_changed(self, value: int) -> None:
        self._apm_value.setText(f"APM: {value}")
        if value == 254 and int(self._spindown_combo.currentData()) != 0:
            self._spindown_warn.setText(_("⚠ APM=254: сон запрещён. Выберите «Отключено» для таймера."))
            self._spindown_warn.show()

    @pyqtSlot(int)
    def _on_spindown_changed(self, _idx: int) -> None:
        raw = int(self._spindown_combo.currentData())
        label = self._spindown_combo.currentText()
        minutes = None
        for m, r in ((0, 0), (10, 120), (20, 240), (30, 241), (60, 242), (120, 244)):
            if r == raw:
                minutes = m
                break

        if self._apm_slider.value() == 254 and raw != 0:
            self._spindown_warn.setText(_("⚠ APM=254: сон запрещён. Выберите «Отключено» для таймера."))
            self._spindown_warn.show()
            return

        if minutes is not None and 0 < minutes < 30:
            self._spindown_warn.setText(
                _("⚠ Агрессивный сон (<30 мин) может привести к быстрому износу механики")
            )
            self._spindown_warn.show()
        else:
            self._spindown_warn.hide()
        self._status_label.setText(_("Выбран таймер: {label}").format(label=label))

    def _append_log(self, message: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._log.append(f"[{ts}] {message}")

