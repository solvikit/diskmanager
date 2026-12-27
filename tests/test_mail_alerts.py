"""Письма о проблемах: настоящий обмен SMTP с локальным сервером, без сети."""
from __future__ import annotations

import base64
import logging
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from email import message_from_bytes, policy
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core import mail_alerts as M  # noqa: E402
from core.app_config import AppConfig  # noqa: E402
from modules.notifications import Notifier  # noqa: E402

_app = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def cert():
    if not shutil.which("openssl"):
        pytest.skip("нет openssl")
    d = Path(tempfile.mkdtemp())
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
         "-keyout", d / "k.pem", "-out", d / "c.pem"],
        check=True, capture_output=True)
    return d


def _serve(cert, mode, password="pw"):
    """Однократный SMTP-сервер; возвращает (порт, журнал)."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert / "c.pem", cert / "k.pem")
    srv = socket.create_server(("localhost", 0))
    log: dict = {"cmds": [], "data": b"", "tls_before_auth": None}

    def run():
        conn, _addr = srv.accept()
        srv.close()
        secure = False
        try:
            if mode == "ssl":
                conn, secure = ctx.wrap_socket(conn, server_side=True), True
            f = conn.makefile("rb")

            def say(x):
                conn.sendall(x + b"\r\n")
            say(b"220 test")
            while line := f.readline():
                cmd = line.strip()
                log["cmds"].append(cmd)
                word = cmd.split(b" ")[0].upper()
                if word == b"EHLO":
                    say(b"250-hi")
                    if not secure:
                        say(b"250-STARTTLS")
                    say(b"250 AUTH PLAIN")
                elif word == b"STARTTLS":
                    say(b"220 go")
                    conn, secure = ctx.wrap_socket(conn, server_side=True), True
                    f = conn.makefile("rb")
                elif word == b"AUTH":
                    log["tls_before_auth"] = secure
                    sent = base64.b64decode(cmd.split(b" ")[2]).split(b"\0")[2]
                    say(b"235 ok" if sent == password.encode() else b"535 no")
                elif word == b"DATA":
                    say(b"354 go")
                    while (row := f.readline()) != b".\r\n":
                        log["data"] += row
                    say(b"250 ok")
                elif word == b"QUIT":
                    say(b"221 bye")
                    return
                else:
                    say(b"250 ok")
        except OSError:
            pass
        finally:
            conn.close()
    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], log


def _set(port, security="ssl", **kw):
    return M.MailSettings(**{**dict(
        enabled=True, host="localhost", port=port, security=security,
        login="me@example.com", to="you@example.com"), **kw})


@pytest.fixture
def trusted(cert, monkeypatch):
    real = ssl.create_default_context
    monkeypatch.setattr(M.ssl, "create_default_context",
                        lambda *a, **k: real(*a, cafile=str(cert / "c.pem"), **k)
                        if not a else real(*a, **k))


@pytest.mark.parametrize("mode", ["ssl", "starttls"])
def test_letter_arrives_encrypted(cert, trusted, mode):
    port, log = _serve(cert, mode)
    M.send_mail(_set(port, mode), "pw", "Диск\nотказывает", "Скопируйте файлы")
    msg = message_from_bytes(log["data"], policy=policy.default)
    assert msg["Subject"] == "Диск отказывает" and msg["To"] == "you@example.com"
    assert "Скопируйте файлы" in msg.get_content()
    assert log["tls_before_auth"] is True
    assert socket.gethostname().encode() not in b"".join(
        c for c in log["cmds"] if c.upper().startswith(b"EHLO"))


def test_untrusted_server_never_gets_password(cert):
    port, log = _serve(cert, "ssl")
    with pytest.raises(M.MailError, match="защищённое"):
        M.send_mail(_set(port), "pw", "t", "b")
    assert not any(c.startswith(b"AUTH") for c in log["cmds"])


def test_wrong_password_and_no_server_are_explained(cert, trusted):
    port, _log = _serve(cert, "ssl")
    with pytest.raises(M.MailError, match="пароль приложения"):
        M.send_mail(_set(port), "bad", "t", "b")
    with socket.create_server(("localhost", 0)) as s:
        free = s.getsockname()[1]
    with pytest.raises(M.MailError, match="не отвечает"):
        M.send_mail(_set(free), "pw", "t", "b")


class _Now:
    """Поток, который выполняется сразу."""
    def __init__(self, target, args=(), **_k):
        self._go = lambda: target(*args)

    def start(self):
        self._go()


@pytest.fixture
def instant(monkeypatch):
    sent = []
    monkeypatch.setattr(M.threading, "Thread", _Now)
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    monkeypatch.setattr(M, "load_password", lambda s: "pw")
    monkeypatch.setattr(M, "send_mail", lambda s, p, t, b: sent.append((t, b)))
    return sent


def test_disk_alerts_go_to_mail_once_an_hour(instant, monkeypatch):
    n = Notifier(cooldown_seconds=0)
    monkeypatch.setattr(n, "_deliver", lambda *a, **k: None)
    n.mail = M.MailAlerts(_set(465))
    n.send_disk_warning("/dev/sda", "требует внимания")
    n.send_disk_warning("/dev/sda", "требует внимания")
    n.send_disk_critical("/dev/sda", "сбой")
    n.send("Режим", "Авто")          # не о дисках — письма нет
    assert len(instant) == 2
    n.mail.settings = _set(465, enabled=False)
    n.send_disk_critical("/dev/sdb")
    assert len(instant) == 2


def test_failed_letter_is_retried_then_allowed_again(instant, monkeypatch):
    tries = []

    def fail(cause):
        def f(*_a):
            tries.append(1)
            raise M.MailError("x") from cause
        return f
    a = M.MailAlerts(_set(465))
    monkeypatch.setattr(M, "send_mail", fail(OSError()))
    assert a.send("k", "t", "b") and len(tries) == 3
    monkeypatch.setattr(M, "send_mail", fail(
        M.smtplib.SMTPAuthenticationError(535, b"no")))
    assert a.send("k", "t", "b") and len(tries) == 4   # пароль неверен: один раз


def test_password_goes_through_stdin_only(monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.store_password(_set(465), "s3cret")
    assert "s3cret" not in " ".join(seen["cmd"]) and seen["input"] == "s3cret"


def test_config_log_has_no_addresses(tmp_path, caplog):
    with caplog.at_level(logging.INFO):
        AppConfig(path=tmp_path / "c.ini").set("mail", "to", "you@example.com")
    assert "you@example.com" not in caplog.text and "mail" in caplog.text


def _dialog(tmp_path, monkeypatch, stored="pw"):
    import ui.widgets.mail_alerts_dialog as D
    monkeypatch.setattr(D.mail_alerts, "can_store_password", lambda: True)
    monkeypatch.setattr(D.mail_alerts, "store_password", lambda s, p: True)
    monkeypatch.setattr(D.mail_alerts, "load_password", lambda s: stored)
    cfg = AppConfig(path=tmp_path / "c.ini")
    dlg = D.MailAlertsDialog(cfg)
    monkeypatch.setattr(dlg, "_run", lambda fn, done: done(fn()))
    return dlg, cfg


def test_dialog_saves_without_password_in_file(tmp_path, monkeypatch):
    dlg, cfg = _dialog(tmp_path, monkeypatch)
    dlg._enabled.setChecked(True)
    dlg._on_save()
    assert dlg._status.level() == "warn"             # поля пустые
    dlg._host.setText("smtp.example.com")
    dlg._login.setText("me@example.com")
    dlg._to.setText("you@example.com")
    dlg._password.setText("s3cret")
    dlg._security.setCurrentIndex(1)
    assert dlg._port.value() == 587
    dlg._on_save()
    assert dlg.result() == dlg.DialogCode.Accepted
    assert "s3cret" not in (tmp_path / "c.ini").read_text()
    s = M.MailSettings.from_config(AppConfig(path=tmp_path / "c.ini"))
    assert s.enabled and s.is_complete() and s.port == 587


def test_dialog_needs_password_to_enable(tmp_path, monkeypatch):
    dlg, cfg = _dialog(tmp_path, monkeypatch, stored=None)
    dlg._enabled.setChecked(True)
    for w, v in ((dlg._host, "h"), (dlg._login, "l"), (dlg._to, "a@b")):
        w.setText(v)
    dlg._on_save()
    assert dlg._status.level() == "error" and not cfg.getbool("mail", "enabled")


def test_dialog_test_letter_reports_result(tmp_path, monkeypatch):
    dlg, _cfg = _dialog(tmp_path, monkeypatch)
    for w, v in ((dlg._host, "h"), (dlg._login, "l"), (dlg._to, "a@b")):
        w.setText(v)
    monkeypatch.setattr(M, "send_mail", lambda *a: None)
    dlg._on_test()
    assert dlg._status.level() == "ok"

    def bad(*_a):
        raise M.MailError("не вышло")
    monkeypatch.setattr(M, "send_mail", bad)
    dlg._on_test()
    assert dlg._status.level() == "error" and dlg._status.text() == "не вышло"


def test_profile_does_not_carry_mail(tmp_path, monkeypatch):
    import json
    import ui.views.expert_settings_dialog as E
    cfg = AppConfig(path=tmp_path / "c.ini")
    cfg.set("mail", "to", "you@example.com")
    dlg = E.ExpertSettingsDialog(app_cfg=cfg)
    f = tmp_path / "p.json"
    monkeypatch.setattr(E, "_info_q", lambda *a: None)
    monkeypatch.setattr(E.QFileDialog, "getSaveFileName", lambda *a: (str(f), ""))
    dlg._export_profile()
    assert "mail" not in json.loads(f.read_text())
    f.write_text(json.dumps({"mail": {"to": "evil@example.com"}}))
    monkeypatch.setattr(E.QFileDialog, "getOpenFileName", lambda *a: (str(f), ""))
    dlg._import_profile()
    assert cfg.get("mail", "to") == "you@example.com"


@pytest.mark.parametrize("new,expected", [
    ({"enabled": False}, ["me@x.test"]),
    ({"to": "new@x.test"}, ["me@x.test", "new@x.test", "new@x.test"]),
])
def test_retries_follow_changed_settings(instant, monkeypatch, new, expected):
    a, tried = M.MailAlerts(_set(465, to="me@x.test")), []

    def fail(s, *_a):
        tried.append(s.to)
        a.settings = _set(465, **{"to": "me@x.test", **new})
        raise M.MailError("x") from OSError()
    monkeypatch.setattr(M, "send_mail", fail)
    a.send("k", "t", "b")
    assert tried == expected


def test_rejected_password_is_not_tried_again(monkeypatch):
    """Каждая новая тревога с тем же паролем могла бы заблокировать ящик."""
    import smtplib
    tries = []

    def reject(*_a):
        tries.append(1)
        try:
            raise smtplib.SMTPAuthenticationError(535, b"no")
        except smtplib.SMTPAuthenticationError as exc:
            raise M.MailError("x") from exc
    monkeypatch.setattr(M, "send_mail", reject)
    monkeypatch.setattr(M, "load_password", lambda s: "bad")
    monkeypatch.setattr(M, "_RETRY_DELAYS_S", (0, 0))
    monkeypatch.setattr(M.threading, "Thread", _Now)
    mail = M.MailAlerts(_set(465))
    for key in "aab":
        mail.send(key, "t", "b")
    assert len(tries) == 1
    mail._run("c", "t", "b")           # уже стояло в очереди
    assert len(tries) == 1
    mail.settings = _set(465)          # настройки сохранили заново
    mail.send("a", "t", "b")
    assert len(tries) == 2
