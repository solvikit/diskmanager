"""core/sleep_inhibit.py — запрет перехода в сон на время долгой проверки.

Обёртка над ``systemd-inhibit``: пока жив порождённый процесс

    systemd-inhibit --what=sleep:idle --who=DiskManager --why=<why>
                    --mode=block cat

logind не уводит машину в сон и не даёт её бездействовать до suspend.

``cat`` ждёт конца ввода из трубы, которую держит программа: если она упадёт
или её убьют, труба закроется и блокировка снимется сама.

Без Qt — вызывается из любого слоя. Типичный цикл (раздел 6.8 плана):
``acquire`` при старте прогона, ``release`` на PAUSED/FINISHED/STOPPED
и при закрытии экрана.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Optional

logger = logging.getLogger(__name__)

_INHIBIT_CMD = "systemd-inhibit"
_WHO = "DiskManager"


class SleepInhibitor:
    """Держит блокировку сна через systemd-inhibit.

    Идемпотентен: повторный ``acquire`` не плодит процессы, ``release``
    без ``acquire`` безопасен.

    ``which``/``popen`` инъецируемы для тестов; ``None`` — берутся
    ``shutil.which``/``subprocess.Popen`` в момент вызова, поэтому
    работает monkeypatch этих модулей.
    """

    def __init__(self, *, which=None, popen=None) -> None:
        self._which = which
        self._popen = popen
        self._proc: Optional[subprocess.Popen] = None

    def available(self) -> bool:
        """Есть ли в системе systemd-inhibit."""
        which = self._which or shutil.which
        return which(_INHIBIT_CMD) is not None

    def acquire(self, why: str) -> bool:
        """Запускает блокировку сна. True — блокировка удерживается."""
        if self._proc is not None and self._proc.poll() is None:
            return True  # уже держим — второй процесс не нужен
        self._proc = None
        if not self.available():
            logger.info("systemd-inhibit не найден — сон не блокируем")
            return False
        popen = self._popen or subprocess.Popen
        try:
            self._proc = popen([
                _INHIBIT_CMD,
                "--what=sleep:idle",
                "--who={who}".format(who=_WHO),
                "--why={why}".format(why=why),
                "--mode=block",
                "cat",
            ], stdin=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            logger.warning("не удалось запустить systemd-inhibit: %s", exc)
            self._proc = None
            return False
        return True

    def release(self) -> None:
        """Снимает блокировку. Повторный вызов безопасен.

        Процесс запущен в своей группе (start_new_session): killpg
        добивает и systemd-inhibit, и дочерний `cat` —
        без него ребёнок остался бы сиротой. Короткий wait: SIGTERM
        убивает мгновенно, долгого ожидания в UI-потоке нет.
        """
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            import os, signal
            # killpg(1, …) == kill(-1, …): сигнал ВСЕМ процессам пользователя
            # (выкидывает из сессии). Только реальный pid > 1.
            if not isinstance(proc.pid, int) or proc.pid <= 1:
                raise OSError("небезопасный pid для killpg")
            os.killpg(proc.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                proc.terminate()
            except Exception as _exc:
                logger.debug("release: %s", _exc)
        try:
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.kill()
            except Exception:  # pragma: no cover - процесс уже мёртв
                pass
