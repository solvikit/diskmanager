"""core/dep_installer.py — QThread worker for privileged package installation.

Invokes the diskmanager helper's install-from-repo / install-from-alt-repo /
install-local-deb commands via pkexec.

Security constraints:
  - All install actions are explicit user-initiated (no auto-install).
  - Only allowlisted packages/paths/URLs reach the helper.
  - No shell=True, no arbitrary arguments constructed from user input.
  - Full operation is logged (command, source_type, package, rc, duration).
  - UI must display a privilege/origin warning before allowing the action.

Signals:
  install_started()            — emitted when the install begins.
  install_progress(str)        — log/stdout lines during install.
  install_finished(bool, str)  — (success, human-readable message).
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

# Source type constants (mirror helper allowlist names)
SOURCE_APT      = "apt"
SOURCE_ALT_REPO = "alt_repo"
SOURCE_LOCAL_DEB = "local_deb"
SOURCE_VERIFIED_DEB = "verified_deb"


class DepInstaller(QThread):
    """Run a privileged package install via pkexec helper in a background thread.

    Parameters:
        package      — package name (apt/alt_repo) or .deb file path (local_deb).
        source_type  — one of SOURCE_APT | SOURCE_ALT_REPO | SOURCE_LOCAL_DEB.
        repo_url     — required for SOURCE_ALT_REPO, ignored otherwise.
        helper_path  — optional override for the helper binary path.
    """

    install_started  = pyqtSignal()
    install_progress = pyqtSignal(str)
    install_finished = pyqtSignal(bool, str)

    def __init__(
        self,
        package: str,
        source_type: str = SOURCE_APT,
        *,
        repo_url: str = "",
        helper_path: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._package     = package
        self._source_type = source_type
        self._repo_url    = repo_url
        self._helper_path = helper_path
        self._finish_emitted = False

    def run(self) -> None:
        try:
            self._run_impl()
        except Exception as exc:  # noqa: BLE001 - never die silently
            logger.exception("DepInstaller: worker crashed")
            self._emit_finished(False, str(exc))

    def _emit_finished(self, ok: bool, msg: str) -> None:
        """Emit install_finished exactly once per run."""
        if self._finish_emitted:
            return
        self._finish_emitted = True
        self.install_finished.emit(ok, msg)

    def _run_impl(self) -> None:
        self.install_started.emit()
        self.install_progress.emit(
            _("Запуск установки {pkg} (источник: {src})…").format(
                pkg=self._package, src=self._source_type
            )
        )

        if not shutil.which("pkexec"):
            msg = _("pkexec не найден — невозможно выполнить привилегированную установку.")
            logger.error("DepInstaller: pkexec not found")
            self._emit_finished(False, msg)
            return

        helper = _resolve_helper_path(self._helper_path)
        if not helper.exists():
            msg = _("Helper не найден: {path}").format(path=helper)
            logger.error("DepInstaller: helper not found: %s", helper)
            self._emit_finished(False, msg)
            return

        cmd = self._build_cmd(helper)
        if cmd is None:
            msg = _("Неизвестный тип источника установки: {src}").format(src=self._source_type)
            logger.error("DepInstaller: unknown source_type=%r", self._source_type)
            self._emit_finished(False, msg)
            return

        logger.info("DepInstaller: running %s", cmd)
        self.install_progress.emit(
            _("Выполняется установка через pkexec (может занять до 5 минут)…")
        )

        result = _run_helper_cmd(cmd, timeout=360, log=logger)

        # One-click flow: helper downloads verified .deb + sidecar, then install-local-deb.
        if self._source_type == SOURCE_VERIFIED_DEB and result.get("ok"):
            deb_path = result.get("deb_path", "").strip()
            if not deb_path:
                self._emit_finished(False, _("Скачивание завершилось без пути к .deb."))
                return
            self.install_progress.emit(_("Пакет скачан и проверен. Запуск установки .deb…"))
            install_cmd = ["pkexec", str(helper), "install-local-deb", "--deb-path", deb_path]
            result = _run_helper_cmd(install_cmd, timeout=360, log=logger)

        if result.get("ok"):
            elapsed = result.get("elapsed_seconds", 0)
            stdout  = result.get("stdout", "").strip()
            msg = _("Пакет {pkg} успешно установлен ({elapsed:.1f}с).").format(
                pkg=self._package, elapsed=elapsed
            )
            if stdout:
                self.install_progress.emit(stdout[:1024])
            logger.info("DepInstaller: success package=%r elapsed=%.1fs", self._package, elapsed)
            self._emit_finished(True, msg)
        else:
            error  = result.get("error", "unknown")
            stderr = result.get("stderr", "").strip()
            stdout = result.get("stdout", "").strip()
            rc     = result.get("returncode", -1)

            msg = self._error_message(error, rc)
            # Первая значимая строка stderr — реальная причина сбоя
            # (например, «Bad return status for module build on kernel»
            # у DKMS-пакетов): иначе в UI остаётся только «rc=1», а
            # диагностика требует копания в helper-логе.
            stderr_first = next(
                (l.strip() for l in stderr.splitlines() if l.strip()), "")
            if stderr_first and stderr_first not in msg:
                msg = f"{msg}\n{stderr_first[:200]}"

            if stderr:
                self.install_progress.emit(f"stderr: {stderr[:512]}")
            if stdout:
                self.install_progress.emit(stdout[:512])
            logger.warning(
                "DepInstaller: failed package=%r error=%s rc=%s",
                self._package, error, rc,
            )
            self._emit_finished(False, msg)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_cmd(self, helper: Path) -> list[str] | None:
        base = ["pkexec", str(helper)]
        if self._source_type == SOURCE_APT:
            return base + ["install-from-repo", "--package", self._package]
        if self._source_type == SOURCE_ALT_REPO:
            if not self._repo_url:
                return None
            return base + [
                "install-from-alt-repo",
                "--package", self._package,
                "--repo-url", self._repo_url,
            ]
        if self._source_type == SOURCE_LOCAL_DEB:
            return base + ["install-local-deb", "--deb-path", self._package]
        if self._source_type == SOURCE_VERIFIED_DEB:
            return base + ["download-verified-deb", "--package", self._package]
        return None

    def _error_message(self, error: str, rc: int) -> str:
        if error == "package_not_allowlisted":
            return _("Пакет {pkg} не разрешён к установке (не в allowlist).").format(
                pkg=self._package
            )
        if error == "repo_url_not_allowlisted":
            return _("Репозиторий не разрешён (не в allowlist URL).")
        if error == "path_not_allowlisted":
            return _("Путь к .deb не разрешён (не в allowlist путей).")
        if error == "file_not_found":
            return _("Файл не найден: {path}").format(path=self._package)
        if error == "apt_not_found":
            return _("apt-get не найден. Установка через APT недоступна.")
        if error == "dpkg_not_found":
            return _("dpkg не найден. Установка .deb недоступна.")
        if error == "apt_failed":
            if self._package == "opensuperclone":
                return _(
                    "apt-get завершился с ошибкой (rc={rc}). Для OpenSuperClone пакет часто отсутствует "
                    "в стандартных репозиториях: выберите источник Alt repo или Local .deb."
                ).format(rc=rc)
            return _("apt-get завершился с ошибкой (rc={rc}).").format(rc=rc)
        if error == "dpkg_failed":
            return _("dpkg завершился с ошибкой (rc={rc}).").format(rc=rc)
        if error == "deb_install_failed":
            return _("apt-get завершился с ошибкой (rc={rc}).").format(rc=rc)
        if error == "timeout":
            return _("Установка завершилась по таймауту.")
        if error == "pkexec_not_found":
            return _("pkexec не найден — невозможно выполнить привилегированную установку.")
        return _("Ошибка установки (rc={rc}): {error}").format(rc=rc, error=error)
