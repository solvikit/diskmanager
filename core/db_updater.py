"""core/db_updater.py — QThread worker for privileged smartmontools drivedb update.

Invokes the diskmanager helper's ``update-drivedb`` command via pkexec.
Emits Qt signals to allow the UI to remain responsive during the update.

Security constraints:
  - Update is always explicit user action (no auto-run).
  - No arbitrary arguments are passed to the helper.
  - Full operation is logged (command, rc, message, duration).
  - UI must display a privilege warning before allowing the action.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.i18n import _
from core.privileged_helper import _resolve_helper_path, _run_helper_cmd

logger = logging.getLogger(__name__)


class DatabaseUpdater(QThread):
    """Run ``update-drivedb`` via pkexec helper in a background thread.

    Signals:
        update_started()           — emitted when the update begins.
        update_progress(str)       — status message lines during the update.
        update_finished(bool, str) — (success, human-readable message).
    """

    update_started = pyqtSignal()
    update_progress = pyqtSignal(str)
    update_finished = pyqtSignal(bool, str)

    def __init__(
        self,
        helper_path: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._helper_path = helper_path

    def run(self) -> None:
        self.update_started.emit()
        self.update_progress.emit(_("Запуск обновления базы данных smartmontools…"))

        if not shutil.which("pkexec"):
            msg = _("pkexec не найден — невозможно выполнить привилегированное обновление.")
            logger.error("DatabaseUpdater: pkexec not found")
            self.update_finished.emit(False, msg)
            return

        helper = _resolve_helper_path(self._helper_path)
        if not helper.exists():
            msg = _("Helper не найден: {path}").format(path=helper)
            logger.error("DatabaseUpdater: helper not found: %s", helper)
            self.update_finished.emit(False, msg)
            return

        cmd = ["pkexec", str(helper), "update-drivedb"]
        logger.info("DatabaseUpdater: running %s", cmd)
        self.update_progress.emit(_("Выполняется update-smart-drivedb (может занять до 2 минут)…"))

        # update-smart-drivedb itself may run up to ~120s; keep client timeout
        # longer to include polkit auth interaction and helper execution.
        result = _run_helper_cmd(cmd, timeout=240, log=logger)

        if result.get("ok"):
            elapsed = result.get("elapsed_seconds", 0)
            stdout = result.get("stdout", "").strip()
            msg = _("База данных smartmontools успешно обновлена ({elapsed:.1f}с).").format(elapsed=elapsed)
            if stdout:
                self.update_progress.emit(stdout[:1024])
            logger.info("DatabaseUpdater: success elapsed=%.1fs", elapsed)
            self.update_finished.emit(True, msg)
        else:
            error = result.get("error", "unknown")
            stderr = result.get("stderr", "").strip()
            stdout = result.get("stdout", "").strip()
            rc = result.get("returncode", -1)

            if error == "tool_not_found":
                msg = _("update-smart-drivedb не найден. Установите: sudo apt install smartmontools")
            elif error == "timeout":
                msg = _("Обновление завершилось по таймауту (120 с).")
            elif error == "pkexec_not_found":
                msg = _("pkexec не найден — невозможно выполнить привилегированное обновление.")
            elif error in {"update_failed", "helper_nonzero"} and stderr:
                msg = _("Ошибка обновления (rc={rc}): {details}").format(
                    rc=rc,
                    details=stderr[:180],
                )
            else:
                msg = _("Ошибка обновления (rc={rc}): {error}").format(rc=rc, error=error)

            if stderr:
                self.update_progress.emit(f"stderr: {stderr[:512]}")
            if stdout:
                self.update_progress.emit(stdout[:512])
            logger.warning("DatabaseUpdater: failed error=%s rc=%s", error, rc)
            self.update_finished.emit(False, msg)
