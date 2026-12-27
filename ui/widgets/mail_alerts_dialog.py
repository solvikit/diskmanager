"""ui/widgets/mail_alerts_dialog.py — настройка писем о проблемах с дисками."""
from __future__ import annotations

from typing import Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import mail_alerts
from core.i18n import _
from core.mail_alerts import MailError, MailSettings
from core.maintenance_manager import CallWorker
from ui.widgets import surface_scan_panel as _workers
from ui.widgets.status_line import StatusLine

_PORTS = {"ssl": 465, "starttls": 587}


class MailAlertsDialog(QDialog):
    def __init__(self, app_cfg, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = app_cfg
        self._worker = None
        self.setWindowTitle(_("Письма о проблемах с дисками"))
        self.setMinimumWidth(520)
        s = MailSettings.from_config(app_cfg)

        lay = QVBoxLayout(self)
        intro = QLabel(_(
            "Программа пришлёт письмо, если диск начнёт отказывать. В письме "
            "будут название диска и описание беды. Письма уходят, только пока "
            "программа запущена и включены уведомления."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self._enabled = QCheckBox(_("Присылать письма"))
        self._enabled.setChecked(s.enabled)
        lay.addWidget(self._enabled)

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._to = QLineEdit(s.to)
        self._host = QLineEdit(s.host)
        self._host.setPlaceholderText("smtp.example.com")
        self._security = QComboBox()
        self._security.addItem("SSL/TLS", "ssl")
        self._security.addItem("STARTTLS", "starttls")
        self._security.setCurrentIndex(
            max(0, self._security.findData(s.security)))
        self._port = QSpinBox()
        self._port.setRange(1, 65535)
        self._port.setValue(s.port)
        self._security.currentIndexChanged.connect(
            lambda _i: self._port.setValue(_PORTS[self._security.currentData()]))
        self._login = QLineEdit(s.login)
        self._password = QLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setPlaceholderText(
            _("пусто — оставить сохранённый") if s.host else "")
        for label, w in ((_("Кому:"), self._to),
                         (_("Почтовый сервер (SMTP):"), self._host),
                         (_("Защита соединения:"), self._security),
                         (_("Порт:"), self._port),
                         (_("Логин:"), self._login),
                         (_("Пароль:"), self._password)):
            form.addRow(label, w)
            w.setAccessibleName(label.rstrip(":"))
        lay.addLayout(form)

        hint = QLabel(_(
            "Пароль хранится в системном хранилище паролей, а не в файле "
            "настроек. Адрес сервера и порт есть в справке вашей почты."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self._status = StatusLine(_("Состояние отправки"))
        lay.addWidget(self._status)

        buttons = QDialogButtonBox()
        self._btn_test = QPushButton(_("Отправить пробное письмо"))
        self._btn_test.clicked.connect(self._on_test)
        buttons.addButton(self._btn_test, QDialogButtonBox.ButtonRole.ActionRole)
        self._btn_save = QPushButton(_("Сохранить"))
        self._btn_save.clicked.connect(self._on_save)
        buttons.addButton(self._btn_save, QDialogButtonBox.ButtonRole.ActionRole)
        cancel = QPushButton(_("Закрыть"))
        cancel.clicked.connect(self.reject)
        buttons.addButton(cancel, QDialogButtonBox.ButtonRole.RejectRole)
        lay.addWidget(buttons)

        if not mail_alerts.can_store_password():
            self._btn_save.setEnabled(False)
            self._status.set_status("warn", _(
                "Нет программы для хранения паролей. Установите пакет "
                "libsecret-tools и откройте это окно снова."))

    def _settings(self) -> MailSettings:
        return MailSettings(
            self._enabled.isChecked(), self._host.text().strip(),
            self._port.value(), self._security.currentData(),
            self._login.text().strip(), self._to.text().strip())

    def _check(self, s: MailSettings) -> bool:
        if s.is_complete():
            return True
        self._status.set_status("warn", _(
            "Заполните адрес получателя, сервер и логин."))
        return False

    def _run(self, fn, on_done) -> None:
        if self._worker is not None:
            return
        for b in (self._btn_test, self._btn_save):
            b.setEnabled(False)
        w = CallWorker(fn)
        # Окно можно закрыть раньше ответа сервера: поток держит общий реестр.
        _workers._LIVE_PANEL_WORKERS.add(w)
        _workers._hook_about_to_quit()
        w.finished.connect(lambda: _workers._LIVE_PANEL_WORKERS.discard(w))
        self._on_result = on_done
        w.done.connect(self._finish)
        self._worker = w
        w.start()

    def _finish(self, res) -> None:
        self._worker = None
        self._btn_test.setEnabled(True)
        self._btn_save.setEnabled(mail_alerts.can_store_password())
        self._on_result(res)

    def _on_test(self) -> None:
        s, typed = self._settings(), self._password.text()
        if not self._check(s):
            return
        self._status.set_status("info", _("Отправляю письмо…"))
        title = _("DiskManager: пробное письмо")
        body = _("Письма о проблемах с дисками настроены правильно.")

        def job() -> str:
            password = typed or mail_alerts.load_password(s)
            if not password:
                return _("Введите пароль.")
            try:
                mail_alerts.send_mail(s, password, title, body)
            except MailError as exc:
                return str(exc)
            return ""

        self._run(job, lambda err: self._status.set_status(
            *(("error", str(err)) if err else
              ("ok", _("Письмо отправлено. Проверьте почту, в том числе "
                       "папку «Спам».")))))

    def _on_save(self) -> None:
        s, typed = self._settings(), self._password.text()
        if s.enabled and not self._check(s):
            return

        def job() -> str:
            if typed and not mail_alerts.store_password(s, typed):
                return _("Не удалось сохранить пароль в системном хранилище. "
                         "Настройки не изменены.")
            if s.enabled and not typed and not mail_alerts.load_password(s):
                return _("Введите пароль.")
            return ""

        self._run(job, lambda err: self._saved(s, err))

    def _saved(self, s: MailSettings, err) -> None:
        if err:
            self._status.set_status("error", str(err))
            return
        try:
            for key in ("enabled", "host", "port", "security", "login", "to"):
                self._cfg.set("mail", key, getattr(s, key))
            self._cfg.save()
        except (OSError, ValueError) as exc:
            self._cfg.load()
            self._status.set_status(
                "error", _("Не удалось сохранить настройки: {e}").format(e=exc))
            return
        self._password.clear()
        self.accept()
