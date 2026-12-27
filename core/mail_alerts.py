"""core/mail_alerts.py — письма о проблемах с дисками.

Адрес и сервер лежат в настройках, пароль — только в системном хранилище
паролей (secret-tool). Ни пароль, ни адреса в журнал не пишутся.
"""
from __future__ import annotations

import logging
import shutil
import smtplib
import ssl
import subprocess
import threading
import time
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Optional

from core.i18n import _

logger = logging.getLogger(__name__)

_TIMEOUT_S = 20
_RETRY_DELAYS_S = (0, 60, 600)     # сеть после пробуждения появляется не сразу
_REPEAT_AFTER_S = 3600             # об одной беде — не чаще раза в час


@dataclass(frozen=True)
class MailSettings:
    enabled: bool = False
    host: str = ""
    port: int = 465
    security: str = "ssl"          # "ssl" | "starttls"
    login: str = ""
    to: str = ""

    @classmethod
    def from_config(cls, cfg) -> "MailSettings":
        try:
            port = cfg.getint("mail", "port")
        except ValueError:
            port = 465
        return cls(cfg.getbool("mail", "enabled"), cfg.get("mail", "host"),
                   port, cfg.get("mail", "security"),
                   cfg.get("mail", "login"), cfg.get("mail", "to"))

    def is_complete(self) -> bool:
        return bool(self.host and self.login and "@" in self.to
                    and 0 < self.port < 65536
                    and self.security in ("ssl", "starttls"))


class MailError(Exception):
    """Текст ошибки готов к показу пользователю."""


# --- пароль ----------------------------------------------------------------

def can_store_password() -> bool:
    return shutil.which("secret-tool") is not None


def _secret_attrs(s: MailSettings) -> list[str]:
    # Сервер и логин входят в ключ: после смены сервера старый пароль
    # не уйдёт на чужой адрес.
    return ["application", "diskmanager", "server", s.host, "login", s.login]


def store_password(s: MailSettings, password: str) -> bool:
    try:
        return subprocess.run(
            ["secret-tool", "store", "--label=DiskManager", *_secret_attrs(s)],
            input=password, text=True, capture_output=True, timeout=60,
            check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def load_password(s: MailSettings) -> Optional[str]:
    try:
        res = subprocess.run(
            ["secret-tool", "lookup", *_secret_attrs(s)],
            text=True, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout if res.returncode == 0 and res.stdout else None


# --- отправка --------------------------------------------------------------

def send_mail(s: MailSettings, password: str, title: str, body: str) -> None:
    """Отправить письмо; при неудаче — MailError с понятным текстом."""
    msg = EmailMessage()
    try:
        msg["Subject"] = " ".join(title.split())
        msg["From"] = s.login if "@" in s.login else s.to
        msg["To"] = s.to
        msg.set_content(body)
        tls = ssl.create_default_context()
        # local_hostname: имя компьютера в письмо не попадает.
        if s.security == "ssl":
            smtp = smtplib.SMTP_SSL(s.host, s.port, timeout=_TIMEOUT_S,
                                    context=tls, local_hostname="localhost")
        else:
            smtp = smtplib.SMTP(s.host, s.port, timeout=_TIMEOUT_S,
                                local_hostname="localhost")
        with smtp:
            if s.security != "ssl":
                smtp.starttls(context=tls)
            smtp.login(s.login, password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError(_(
            "Почтовый сервер не принял логин или пароль. Многим почтовым "
            "службам нужен отдельный «пароль приложения»: он создаётся в "
            "настройках почты.")) from exc
    except ssl.SSLError as exc:
        raise MailError(_(
            "Не удалось установить защищённое соединение. Проверьте порт и "
            "вид защиты.")) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError(_("Сервер не принял адрес получателя.")) from exc
    except smtplib.SMTPException as exc:
        raise MailError(_("Почтовый сервер отказал в отправке.")) from exc
    except OSError as exc:
        raise MailError(_(
            "Почтовый сервер не отвечает. Проверьте его адрес, порт и "
            "подключение к интернету.")) from exc
    except ValueError as exc:
        raise MailError(_(
            "Проверьте адрес почты, логин и пароль: в них есть "
            "недопустимые знаки.")) from exc


class MailAlerts:
    """Письма в фоне: Notifier зовёт send() и сразу идёт дальше."""

    def __init__(self, settings: MailSettings) -> None:
        self.settings = settings
        self._last: dict[str, float] = {}
        self._rejected: MailSettings | None = None   # сервер не принял пароль
        self._lock = threading.Lock()
        self._sending = threading.Lock()   # письма по одному: см. _rejected

    def send(self, key: str, title: str, body: str) -> bool:
        if not (self.settings.enabled and self.settings.is_complete()):
            return False
        if self._rejected is self.settings:
            return False           # ждём, пока человек сохранит настройки заново
        now = time.monotonic()
        with self._lock:
            if now - self._last.get(key, -_REPEAT_AFTER_S) < _REPEAT_AFTER_S:
                return False
            self._last[key] = now
        threading.Thread(target=self._run, args=(key, title, body),
                         name="mail-alert", daemon=True).start()
        return True

    def _run(self, key: str, title: str, body: str) -> None:
        for delay in _RETRY_DELAYS_S:
            time.sleep(delay)
            if self._attempt(title, body):
                return
        with self._lock:
            self._last.pop(key, None)      # следующий сигнал попробует снова

    def _attempt(self, title: str, body: str) -> bool:
        """Одна попытка отправить; True — письмо ушло."""
        with self._sending:
            s = self.settings      # за время ожидания их могли сменить
            if not (s.enabled and s.is_complete()) or self._rejected is s:
                return False
            password = load_password(s)
            if not password:
                logger.warning("mail alert: password is unavailable")
                return False
            try:
                send_mail(s, password, title, body)
                logger.info("mail alert sent")
                return True
            except MailError as exc:
                logger.warning("mail alert failed: %s", type(exc.__cause__).__name__)
                if isinstance(exc.__cause__, smtplib.SMTPAuthenticationError):
                    self._rejected = s     # повторы с ним блокируют ящик
                return False
