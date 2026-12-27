"""ui/widgets/slow_blocks_box.py — кнопка «Освежить медленные блоки».

Стоит рядом с SurfaceScanPanel («Диагностика» и «Полная проверка»):
медленные места, найденные сканом, перезаписываются своими же данными
(helper refresh-run), потом helper их перечитывает. Подключённые разделы
на это время отключаются и подключаются обратно.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QMessageBox, QPushButton, QVBoxLayout, QWidget

from core import mount_guard, privileged_helper
from core.full_check import is_system_disk
from core.i18n import _
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.status_line import StatusLine

logger = logging.getLogger(__name__)


def _error_text(res) -> str:
    err = str(res.get("error") or "") if isinstance(res, dict) else ""
    return {
        "device_mounted": _("разделы диска подключены — отключите их"),
        "unmount_failed": _("раздел занят другой программой — закройте файлы "
                            "на этом диске и повторите"),
        "device_busy": _("диск занят другой операцией"),
        "refresh_busy": _("уже идёт освежение другого диска"),
        "usb_bridge": _("диск подключён через USB — нужен прямой кабель SATA"),
        "serial_mismatch": _("серийный номер не совпал — обновите данные"),
        "no_slow_blocks": _("медленных мест в последней проверке нет"),
        "flush_failed": _("диск не подтвердил запись — проверьте кабель"),
    }.get(err, err or (str(res) if isinstance(res, Exception) else "—"))


def _can_mount_back(mounts: list) -> bool:
    """Вернём всё как было? Только обычные подключения файлового менеджера:
    свою папку, bind или несколько мест udisksctl не восстановит."""
    return (len({m.device for m in mounts}) == len(mounts)
            and all(m.mountpoint.startswith(("/media/", "/run/media/"))
                    for m in mounts))


def _run(device: str, serial: str, mounts: list, helper_path) -> dict:
    """Отключить разделы, освежить, подключить их обратно (в потоке)."""
    unmounted = []
    res: dict = {}
    # Пока человек отвечал на вопрос, подключения могли измениться.
    now = mount_guard.get_mount_points(device)
    if not _can_mount_back(now) or {m.device for m in now} != set(mounts):
        return {"error": "device_mounted"}
    try:
        for part in mounts:
            error = mount_guard.udisksctl_error("unmount", part)
            if error:
                # «Закройте файлы» — только когда раздел и правда занят.
                res = {"error": "unmount_failed" if "DeviceBusy" in error
                       else error, "details": part}
                break
            unmounted.append(part)
        else:
            res = dict(privileged_helper.refresh_run_via_helper(
                device, serial, threshold_ms=150.0, max_blocks=500,
                no_backup_ack=True, helper_path=helper_path,
                logger_in=logger) or {})
    except Exception as exc:  # pylint: disable=broad-except
        logger.exception("refresh crashed")
        res = {"error": str(exc)}
    lost = [part for part in unmounted
            if mount_guard.udisksctl_error("mount", part)]
    if lost:
        logger.warning("refresh: not mounted back: %s", lost)
        res["not_mounted_back"] = lost
    return res


def _run_to_the_end(*args) -> dict:
    """_run в обычном потоке Python: выход из программы обрывает потоки Qt,
    а этого дожидается — диски подключатся обратно и после закрытия окна."""
    out: list = []
    worker = threading.Thread(target=lambda: out.append(_run(*args)),
                              name="refresh-blocks", daemon=False)
    worker.start()
    worker.join()
    return out[0] if out else {"error": "refresh crashed"}


class SlowBlocksBox(QWidget):
    busy_changed = pyqtSignal()

    def __init__(self, panel, store, *, call_async: Callable,
                 helper_path: Optional[str] = None, op_mode_mgr=None,
                 app_cfg=None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._panel = panel
        self._store = store
        self._call_async = call_async
        self._helper_path = helper_path
        self._op_mode_mgr = op_mode_mgr
        self._app_cfg = app_cfg
        self._device: Optional[str] = None
        self._running = ""       # диск, который освежаем прямо сейчас
        self._cured = False      # после перечитки медленных не осталось
        self._blocked = False    # хост занят (идёт полная проверка)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.button = QPushButton()
        self.button.setAccessibleName(
            _("Перезаписать медленные блоки своими данными"))
        self.button.setToolTip(
            _("Каждый медленный блок читается и записывается обратно теми же "
              "данными: диск заново оценивает это место и при необходимости "
              "заменяет его запасным. Опасно при отключении питания."))
        self.button.clicked.connect(self.start)
        lay.addWidget(self.button)
        self.status = StatusLine(_("Статус освежения блоков"))
        lay.addWidget(self.status)
        self.reset()
        panel.state_changed.connect(self.update_state)

    def set_device(self, path: Optional[str]) -> None:
        self._device = path
        self.reset()

    def reset(self) -> None:
        self._cured = False
        self.status.set_status("info", "")
        self.status.setVisible(False)
        self.update_state()

    def is_busy(self) -> bool:
        return bool(self._running)

    def set_blocked(self, blocked: bool) -> None:
        self._blocked = blocked
        self.update_state()

    def update_state(self) -> None:
        """Кнопка — только после законченного скана с медленными местами."""
        finished = self._panel.is_finished()
        slow = self._panel.slow_block_count()
        if not finished and self._panel.is_running() and not self._running:
            # Новый скан: прошлый итог относится к старым данным.
            self._cured = False
            self.status.set_status("info", "")
            self.status.setVisible(False)
        self.button.setText(
            _("Освежить медленные блоки ({n})…").format(n=slow))
        self.button.setVisible(finished and slow > 0 and not self._cured)
        self.button.setEnabled(not self._running and not self._blocked
                               and not self._panel.is_running())

    def _say(self, level: str, text: str) -> None:
        self.status.setVisible(True)
        self.status.set_status(level, text)

    def start(self) -> None:
        device = self._device
        if not device or self._running:
            return
        snap = self._store.device(device) if self._store is not None else None
        serial = ((snap.serial if snap else "") or "").strip()
        if not serial:
            self._say("error", _("Серийник неизвестен — refresh отменён"))
            return
        # Запись на диск — только ручной режим (гейт как у мастеров
        # в «Обслуживании»).
        if (bool(getattr(self._app_cfg, "manual_mode_only", True))
                and not (self._op_mode_mgr is not None
                         and self._op_mode_mgr.is_manual())):
            self._say("error", _("Только в ручном режиме — переключите его "
                                 "в «Настройках»."))
            return
        if is_system_disk(snap):
            self._say("error", _("Это системный диск: освежить его можно "
                                 "только с загрузочной флешки."))
            return
        mounts = mount_guard.get_mount_points(device)
        if not _can_mount_back(mounts):
            self._say("error", _("Освежить не удалось: {e}").format(
                e=_error_text({"error": "device_mounted"})))
            return
        text = _("Будут перезаписаны теми же данными {n} медленных блоков "
                 "(≥150 мс), затем программа их перечитает.\n\n"
                 "Сначала сделайте резервную копию. Не выключайте компьютер: "
                 "при отключении питания записываемый блок пропадёт."
                 ).format(n=self._panel.slow_block_count())
        if mounts:
            text += "\n\n" + _(
                "Разделы на это время отключатся, потом подключатся снова: "
                "{names}. Закройте файлы на этом диске.").format(
                    names=", ".join(m.mountpoint for m in mounts))
        text += "\n\n" + _("Продолжить?")
        if _confirm_q(self, _("Освежить медленные блоки"), text,
                      QMessageBox.StandardButton.Yes
                      | QMessageBox.StandardButton.No
                      ) != QMessageBox.StandardButton.Yes:
            return
        self._running = device
        self.busy_changed.emit()
        self._say("info", _("Перезаписываю блоки…"))
        self.update_state()
        parts = [m.device for m in mounts]
        self._call_async(
            lambda: _run_to_the_end(device, serial, parts, self._helper_path),
            lambda res, d=device: self.on_done(res, d))

    def on_done(self, res, device: str) -> None:
        self._running = ""
        if device == self._device:
            self._panel.reload_result()  # карта — уже с новыми замерами
            self._show_result(res)
            lost = res.get("not_mounted_back") if isinstance(res, dict) else None
            if lost:
                level = self.status.level()
                self._say("error" if level == "error" else "warn",
                          self.status.text() + " " + _(
                    "Не удалось снова подключить: {names}. Подключите их "
                    "в файловом менеджере.").format(names=", ".join(lost)))
        self.update_state()
        self.busy_changed.emit()

    def _show_result(self, res) -> None:
        if not isinstance(res, dict) or not res.get("ok"):
            logger.warning("refresh failed: %r", res)
            self._say("error", _("Освежить не удалось: {e}").format(
                e=_error_text(res)))
            return
        done = int(res.get("refreshed") or 0)
        failed = int(res.get("failed") or 0)
        total = int(res.get("blocks") or done + failed)
        still = res.get("still_slow")
        trunc = _(" · список усечён") if res.get("truncated") else ""
        if res.get("aborted"):
            text = (_("Остановлено по запросу — перезаписано {n} из {t} "
                      "блоков (ошибок: {e}). Повторите при необходимости.")
                    if res.get("stop_requested") else
                    _("Остановлено защитой: обнаружено монтирование раздела — "
                      "перезаписано {n} из {t} (ошибок: {e}). Размонтируйте "
                      "диск и повторите."))
            self._say("warn", text.format(n=done, t=total, e=failed))
        elif failed:
            self._say("warn" if done else "error",
                      _("Перезаписано {n} из {t} блоков (ошибок: {e}{x})")
                      .format(n=done, t=total, e=failed, x=trunc))
        elif still is None:
            self._say("ok", _("Перезаписано {n} блоков{x}").format(
                n=done, x=trunc))
        elif still:
            self._say("warn", _(
                "Перезаписано {n} блоков{x}. Стали быстрыми: {good}, "
                "остались медленными: {bad}. Повторите проверку поверхности "
                "через месяц: если медленных станет больше, меняйте диск."
                ).format(n=done, x=trunc, good=done - int(still), bad=still))
        else:
            self._cured = not res.get("truncated")
            self._say("ok", _(
                "Перезаписано {n} блоков{x}. При перечитке все ответили "
                "быстро.").format(n=done, x=trunc))
