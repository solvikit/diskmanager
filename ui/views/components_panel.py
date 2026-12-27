"""ui/views/components_panel.py — «Компоненты и обновления» (W4.1).

Блок настроек по макету s11_settings.png: одна строка на компонент из
``core.components.build_components()``.

Каждая строка:
  - значок статуса (✔ установлен / ⚠ нет),
  - название простыми словами + «нужно для: …»,
  - «обновляет: система / программа / автоматически / вручную»,
  - кнопка «Установить» для отсутствующих компонентов, у которых есть
    автоматический источник установки (``core.dep_installer.DepInstaller``).

Для «Базы моделей дисков» дополнительно: «обновлена <возраст>» и чекбокс
еженедельного автообновления (systemd-таймер, включается через helper).
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from core.components import Component, DRIVEDB_PATHS, build_components, _timer_active
from core.i18n import _
from ui.theme_helpers import themed, semantic, primary_button_qss, secondary_button_qss
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)

_TIMER_UNIT = "diskmanager-drivedb-update.timer"

# Порядок = приоритет выбора «Установить»: verified_deb (one-click,
# проверенный .deb с SHA-256 через helper) надёжнее apt — например,
# opensuperclone в стандартных репозиториях отсутствует, и выбор apt
# гарантированно давал ошибку rc=100.
_INSTALLABLE_SOURCE_TYPES = ("verified_deb", "apt", "alt_repo", "local_deb")

# GC-protection для отвязанных воркеров: панель может умереть раньше
# завершения потока — держим Python-ссылку до сигнала finished,
# иначе wrapper умрёт посреди run() (аналог _LIVE_PRECHECK_WORKERS
# в recovery_hub_view).
_KEEP_ALIVE_WORKERS: set = set()


def _updated_by_label(key: str) -> str:
    """updated_by → человеческая подпись «обновляет: …» (лениво, не на import)."""
    return {
        "system": _("система"),
        "app": _("программа"),
        "timer": _("автоматически"),
        "manual": _("вручную"),
    }.get(key, _("система"))


def _drivedb_age_text(now: Optional[float] = None) -> str:
    """Возраст свежей drivedb по mtime файлов — «сегодня»/«вчера»/«N дн. назад»."""
    mtimes = []
    for p in DRIVEDB_PATHS:
        try:
            if p.exists():
                mtimes.append(p.stat().st_mtime)
        except OSError:
            continue
    if not mtimes:
        return _("нет данных")
    days = int(((now or time.time()) - max(mtimes)) // 86400)
    if days <= 0:
        return _("сегодня")
    if days == 1:
        return _("вчера")
    return _("{n} дн. назад").format(n=days)


def _build_source_map(helper_path: Optional[str] = None) -> dict:
    """binary (и его basename) → первый автоматический InstallSource."""
    from core.dependency_checker import list_dependencies
    from pathlib import Path as _P
    out: dict = {}
    for dep in list_dependencies(helper_path=helper_path):
        src = next(
            (s for st in _INSTALLABLE_SOURCE_TYPES
             for s in dep.install_sources if s.source_type == st),
            None,
        )
        if src is not None:
            out[dep.binary] = src
            out[_P(dep.binary).name] = src
    return out


class _ComponentRow(QFrame):
    """Одна строка «✔ название … нужно для: …» + вторая строка деталей."""

    def __init__(self, comp: Component, source, *, drivedb_auto: bool = False,
                 drivedb_busy: bool = False,
                 on_install=None, on_timer=None, parent=None):
        super().__init__(parent)
        self.component = comp
        self.install_btn: Optional[QPushButton] = None
        self.auto_checkbox: Optional[QCheckBox] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 6)
        outer.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.status_icon = QLabel("✔" if comp.installed else "⚠")
        self.status_icon.setStyleSheet(themed(
            "color:{c};font-weight:bold;".format(
                c=semantic("ok") if comp.installed else semantic("warn"))))
        top.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignTop)

        title = comp.title or comp.id
        if not comp.installed:
            title = _("{title} — не установлено").format(title=title)
        self.title_label = QLabel(f"<b>{title}</b>")
        self.title_label.setToolTip(comp.purpose)
        top.addWidget(self.title_label)
        if comp.sections:
            need = QLabel(_("нужно для: {sections}").format(
                sections=", ".join(comp.sections)))
            need.setStyleSheet(themed("color:{c};font-size:11px;".format(
                c=semantic("muted"))))
            need.setWordWrap(True)
            need.setAlignment(Qt.AlignmentFlag.AlignRight)
            top.addWidget(need, 1, Qt.AlignmentFlag.AlignTop)
        else:
            top.addStretch()
        outer.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(28, 0, 0, 0)
        bottom.setSpacing(10)

        if comp.id == "drivedb":
            how = _updated_by_label(comp.updated_by)
            info = QLabel(_("обновлена {age}, {how}").format(
                age=_drivedb_age_text(), how=how))
            info.setStyleSheet(themed("color:{c};font-size:11px;".format(
                c=semantic("muted"))))
            bottom.addWidget(info)
            self.auto_checkbox = QCheckBox(
                _("Обновлять автоматически раз в неделю"))
            self.auto_checkbox.setChecked(drivedb_auto)
            # Пока toggle-воркер в полёте — чекбокс заблокирован,
            # иначе повторный клик породит параллельный pkexec.
            if drivedb_busy:
                self.auto_checkbox.setEnabled(False)
            if on_timer is not None:
                self.auto_checkbox.toggled.connect(on_timer)
            bottom.addWidget(self.auto_checkbox)
        else:
            who = _updated_by_label(comp.updated_by)
            info = QLabel(_("обновляет: {who}").format(who=who))
            info.setStyleSheet(themed("color:{c};font-size:11px;".format(
                c=semantic("muted"))))
            bottom.addWidget(info)

        if not comp.installed and source is not None and on_install is not None:
            self.install_btn = QPushButton(_("Установить"))
            self.install_btn.setStyleSheet(primary_button_qss(semantic("info"), font_size=11))
            self.install_btn.clicked.connect(lambda _c=False: on_install(comp))
            bottom.addWidget(self.install_btn)

        bottom.addStretch()
        outer.addLayout(bottom)


class ComponentsPanel(QWidget):
    """Панель «Компоненты и обновления» с кнопкой «Проверить сейчас».

    Параметры (для тестов):
        components      — готовый список Component; None → build_components().
        dep_sources     — map binary → InstallSource; None → _build_source_map().
        timer_active_fn — фабрика статуса systemd-таймера drivedb
                          (вызывается в worker-потоке).
    """

    def __init__(self, *, helper_path: Optional[str] = None,
                 components=None, dep_sources=None, timer_active_fn=None,
                 parent=None):
        super().__init__(parent)
        self._helper_path = helper_path
        self._injected_components = components
        self._injected_sources = dep_sources
        self._timer_active_fn = timer_active_fn or (
            lambda: _timer_active(_TIMER_UNIT))
        self._installer = None
        self._status_worker = None
        self._toggle_worker = None
        self._timer_gen = 0          # поколение — отбрасываем stale-ответы
        self._toggle_in_flight = False  # toggle запущен, done ещё не обработан
        self._toggle_abandoned_gen = -1  # поколение, «брошенное» reconcile
        self._build_gen = 0            # поколение async-сборки компонентов
        self._build_worker = None
        self._timer_slot_guard = False
        self._drivedb_auto = False
        # destroy-слот НЕ используем: destroyed эмитится из ~QObject, когда
        # sip-обёртка уже отцеплена, и bound-метод не доставляется.
        # Вместо этого воркеры создаются БЕЗ parent и сразу попадают в
        # _KEEP_ALIVE_WORKERS — удаление панели поток не убивает, а
        # слоты bound-method Qt сам не доставит на мёртвый receiver.
        # closeEvent ниже лишь просит interruption.

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.addWidget(QLabel(f"<b>{_('Компоненты и обновления')}</b>"))
        header.addStretch()
        self._btn_check_now = QPushButton(_("Проверить сейчас"))
        self._btn_check_now.setStyleSheet(secondary_button_qss())
        self._btn_check_now.clicked.connect(self.refresh)
        header.addWidget(self._btn_check_now)
        root.addLayout(header)

        self._rows_frame = QFrame()
        self._rows_frame.setObjectName("componentsRowsBox")
        self._rows_frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._rows_frame.setStyleSheet(themed(
            "QFrame#componentsRowsBox {border:1px solid %s;border-radius:6px;}"
            % semantic("border")))
        self._rows_layout = QVBoxLayout(self._rows_frame)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        root.addWidget(self._rows_frame)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setStyleSheet(themed(
            "color:{c};font-size:11px;".format(c=semantic("muted"))))
        self._status_label.hide()
        root.addWidget(self._status_label)

        self._rows: list[_ComponentRow] = []
        self.refresh()

    # ------------------------------------------------------------------
    # Rows
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Перестроить строки из build_components() (кнопка «Проверить сейчас»)."""
        # close() во время полёта toggle мог оставить флаг взведённым без
        # живого воркера — сверяемся с реальным состоянием до пересборки.
        self._reconcile_toggle_state()
        self._build_gen += 1
        gen = self._build_gen
        if self._injected_components is not None:
            # Инъекция (тесты) — сборка синхронная, systemctl не вызывается.
            self._apply_rows(self._injected_components,
                             self._sources_safe())
            return
        # build_components() дёргает systemctl is-active (до 5 с) — только
        # воркер: открытие настроек не должно морозить весь GUI, включая
        # управление текущими операциями.
        # Busy-индикатор: без него клик по «Проверить сейчас» выглядел
        # «мёртвым» — проверка шла в фоне без какой-либо реакции UI.
        self._set_check_busy(True)
        w = self._launch_callworker(
            lambda: self._build_payload(gen),
            self._on_components_built)
        self._build_worker = w
        w.start()

    def _set_check_busy(self, busy: bool) -> None:
        self._btn_check_now.setEnabled(not busy)
        self._btn_check_now.setText(
            _("Проверяю…") if busy else _("Проверить сейчас"))
        if busy:
            self._status_label.setStyleSheet(themed(
                "color:{c};font-size:11px;".format(c=semantic("muted"))))
            self._status_label.setText(_("Проверяю компоненты…"))
            self._status_label.show()
        elif self._status_label.text() == _("Проверяю компоненты…"):
            self._status_label.hide()

    def _build_payload(self, gen: int):
        """(payload, gen) для worker-потока; payload — tuple или Exception."""
        try:
            comps = build_components()
            return (comps, self._sources_safe()), gen
        except Exception as exc:  # noqa: BLE001
            logger.exception("ComponentsPanel: build_components failed")
            return exc, gen

    def _sources_safe(self) -> dict:
        if self._injected_sources is not None:
            return self._injected_sources
        try:
            return _build_source_map(helper_path=self._helper_path)
        except Exception:  # noqa: BLE001
            logger.exception("ComponentsPanel: source map failed")
            return {}

    def _on_components_built(self, result) -> None:
        try:
            payload, gen = result
        except (TypeError, ValueError):
            return
        if gen != self._build_gen:
            return  # устаревшая сборка — уже улетела новая
        self._set_check_busy(False)
        if isinstance(payload, Exception):
            self._status_label.setText(str(payload)[:200])
            self._status_label.show()
            return
        comps, sources = payload
        self._apply_rows(comps, sources)

    def _apply_rows(self, comps: list, sources: dict) -> None:
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._rows = []

        # Статус таймера drivedb — вне GUI-потока (systemctl до 5 с).
        self._refresh_timer_status()
        busy = self._toggle_running()

        for i, comp in enumerate(comps):
            src = sources.get(comp.id)
            if src is not None and getattr(src, "source_type", "") \
                    not in _INSTALLABLE_SOURCE_TYPES:
                src = None
            row = _ComponentRow(
                comp, src,
                drivedb_auto=self._drivedb_auto,
                drivedb_busy=busy,
                on_install=self._on_install,
                on_timer=self._on_drivedb_timer,
                parent=self._rows_frame,
            )
            if i:
                sep = QFrame()
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setStyleSheet(themed(
                    "color:{c};".format(c=semantic("border"))))
                self._rows_layout.addWidget(sep)
            self._rows_layout.addWidget(row)
            self._rows.append(row)

    # ------------------------------------------------------------------
    # Install via DepInstaller (pkexec → helper)
    # ------------------------------------------------------------------
    def _on_install(self, comp: Component) -> None:
        from core.dep_installer import DepInstaller

        # Прежде чем спрашивать — установка уже идёт?
        try:
            if self._installer is not None and self._installer.isRunning():
                return
        except RuntimeError:
            # finished→deleteLater уже снёс Qt-обёртку — ссылка висячая.
            self._installer = None

        sources = self._injected_sources
        if sources is None:
            try:
                sources = _build_source_map(helper_path=self._helper_path)
            except Exception:  # noqa: BLE001
                sources = {}
        src = sources.get(comp.id) if sources else None
        if src is None:
            _info_q(
                self, _("Установка"),
                _("Автоматическая установка для этого компонента недоступна."))
            return

        reply = _confirm_q(
            self, _("Установка компонента"),
            _("Будет установлен пакет «{pkg}». Потребуется пароль "
              "администратора.").format(pkg=src.package),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._set_install_buttons_enabled(False)
        self._status_label.setText(_("Установка…"))
        self._status_label.show()

        installer = DepInstaller(
            src.package, src.source_type,
            repo_url=getattr(src, "repo_url", "") or "",
            helper_path=self._helper_path,
            parent=None,   # без parent — см. __init__
        )
        self._installer = installer
        _KEEP_ALIVE_WORKERS.add(installer)
        installer.finished.connect(
            lambda w=installer: _KEEP_ALIVE_WORKERS.discard(w))
        installer.finished.connect(installer.deleteLater)
        installer.install_progress.connect(self._on_install_progress)
        installer.install_finished.connect(self._on_install_finished)
        installer.start()

    def _on_install_progress(self, msg: str) -> None:
        self._status_label.setText(str(msg)[:300])

    def _on_install_finished(self, ok: bool, msg: str) -> None:
        color = semantic("ok") if ok else semantic("error")
        self._status_label.setStyleSheet(themed(
            "color:{c};font-size:11px;".format(c=color)))
        self._status_label.setText(msg)
        self._set_install_buttons_enabled(True)
        if ok:
            # В PyQt6 нет перегрузки singleShot(ms, receiver, member) —
            # она бросает TypeError после каждой успешной установки.
            # Таймер с parent=self умирает вместе с панелью: refresh() на
            # удалённом виджете не вызовется.
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self.refresh)
            t.start(600)

    def _set_install_buttons_enabled(self, enabled: bool) -> None:
        for row in self._rows:
            if row.install_btn is not None:
                row.install_btn.setEnabled(enabled)

    # ------------------------------------------------------------------
    # drivedb weekly auto-update (systemd timer via helper, W4.2)
    # ------------------------------------------------------------------
    def _toggle_running(self) -> bool:
        """Toggle запущен и его done ещё не обработан?

        Флаг, а не isRunning(): поток может уже завершиться, пока queued
        done ещё не дошёл — в этом окне isRunning()==False, но результат
        ещё в пути (гонка «thread завершён, done не доставлен»)."""
        return self._toggle_in_flight

    def _reconcile_toggle_state(self) -> None:
        """Сбросить зависший _toggle_in_flight, если воркера уже нет.

        close() скрывает, но не удаляет панель: done живого toggle-воркера
        доходит и сбрасывает флаг штатно (воркер в _stop_workers не
        отвязывается). Но если done потерян — воркер завершился в окне
        закрытия или был отвязан — флаг остался бы взведённым навсегда:
        чекбокс навечно серый, status-воркер не стартует."""
        if not self._toggle_in_flight:
            return
        w = self._toggle_worker
        running = False
        if w is not None:
            try:
                running = w.isRunning()
            except RuntimeError:
                running = False        # Qt-обёртка уже мертва
        if running:
            return
        # Помечаем поколение как «брошенное»: поздний done этого воркера
        # узнает, что его операция отменена, и не тронет UI — busy-флаг и
        # чекбокс могут уже принадлежать новому toggle.
        self._toggle_abandoned_gen = self._timer_gen
        self._toggle_in_flight = False
        self._toggle_worker = None

    def _launch_callworker(self, fn, done_slot):
        """CallWorker БЕЗ parent: панель не может убить поток удалением.

        Живёт в _KEEP_ALIVE_WORKERS до finished → deleteLater. Слот —
        только bound-method панели: receiver умирает вместе с панелью и
        Qt сам выбрасывает queued delivery (лямбда/PyQtSlotProxy доставит
        на мёртвый виджет → exception → pyqt6_err_print → abort)."""
        from core.maintenance_manager import CallWorker
        w = CallWorker(fn)
        _KEEP_ALIVE_WORKERS.add(w)
        w.finished.connect(lambda w=w: _KEEP_ALIVE_WORKERS.discard(w))
        w.finished.connect(w.deleteLater)
        w.done.connect(done_slot)
        return w

    def _refresh_timer_status(self) -> None:
        """Статус таймера — в worker-потоке: systemctl is-active до 5 с.

        Пока летит toggle — не запускаем: результат toggle и есть
        актуальный статус, а лишний параллельный поток ни к чему."""
        if self._toggle_running():
            return
        # Предыдущий status-воркер ещё в полёте — отвязываем его, иначе
        # повторный refresh() плодит параллельные systemctl-вызовы.
        if self._status_worker is not None:
            self._detach_worker(self._status_worker)
            self._status_worker = None
        self._timer_gen += 1
        gen = self._timer_gen
        # gen едет в payload ответа — sender() не используем: при вложенном
        # emit (done внутри другого слота) он вернул бы внешний источник.
        w = self._launch_callworker(
            lambda: (self._timer_active_fn(), gen),
            self._on_timer_status)
        self._status_worker = w
        w.start()

    def _on_timer_status(self, result) -> None:
        """result — кортеж (active, gen) из fn-обёртки или исключение."""
        if isinstance(result, Exception):
            logger.warning("drivedb timer status failed: %s", result)
            return
        try:
            active, gen = result
        except (TypeError, ValueError):
            logger.warning("drivedb timer status: unexpected result %r", result)
            return
        if gen != self._timer_gen:
            return  # устаревший ответ — refresh()/toggle уже инициировали новое
        self._drivedb_auto = bool(active)
        self._set_drivedb_checkbox(self._drivedb_auto)

    def _on_drivedb_timer(self, checked: bool) -> None:
        if self._timer_slot_guard or self._toggle_running():
            return
        self._timer_gen += 1
        gen = self._timer_gen
        self._toggle_in_flight = True
        self._set_drivedb_checkbox_enabled(False)
        # checked и gen едут в payload ответа — слоту не нужен sender().
        w = self._launch_callworker(
            lambda: self._drivedb_timer_call(checked, gen),
            self._on_timer_toggle_done)
        self._toggle_worker = w
        w.start()

    def _drivedb_timer_call(self, checked: bool, gen: int):
        """pkexec → helper drivedb-timer-enable/disable (может ждать
        авторизацию — только вне GUI-потока).

        Возвращает dict helper'а, дополненный метками ``_checked``/``_gen``
        (какой запрос и какого поколения) — слот разбирает их без sender().
        Функция сама не бросает: любой сбой становится ``{"error": …}``."""
        out = {"_checked": checked, "_gen": gen}
        try:
            from core.privileged_helper import (
                _resolve_helper_path, _run_helper_cmd)
            helper = _resolve_helper_path(self._helper_path)
            if not helper.exists():
                out["error"] = "helper_missing"
                return out
            action = ("drivedb-timer-enable" if checked
                      else "drivedb-timer-disable")
            res = _run_helper_cmd(["pkexec", str(helper), action],
                                  timeout=60, log=logger)
            if isinstance(res, dict):
                out.update(res)
            else:
                out["result"] = res
        except Exception as exc:  # noqa: BLE001
            logger.exception("drivedb timer toggle failed")
            out["error"] = str(exc)
        return out

    def _on_timer_toggle_done(self, result) -> None:
        if isinstance(result, Exception):
            # fn упала целиком — меток нет; checked остаётся None.
            result = {"error": str(result)}
        checked = result.get("_checked")
        gen = result.get("_gen", -1)
        if checked is None or gen != self._timer_gen:
            # Stale-ответ: поколение отменено (_reconcile_toggle_state)
            # или уже запущен новый toggle. Busy-флаг и чекбокс НЕ
            # трогаем — иначе поздний done старого воркера разблокировал
            # бы чекбокс во время живого нового toggle → параллельный
            # pkexec. Новый toggle сам приведёт UI к факту.
            # Но ошибку показываем: иначе отказ смены расписания
            # пользователь никогда не увидит.
            logger.warning(
                "drivedb timer toggle: stale result "
                "(gen=%r, current=%s, abandoned=%s): %r",
                gen, self._timer_gen, self._toggle_abandoned_gen, result)
            if result.get("error"):
                self._warn_timer_error(str(result["error"]))
            return
        # Ответ ТЕКУЩЕЙ операции — снимаем busy и приводим UI к факту.
        self._toggle_in_flight = False
        self._toggle_worker = None
        self._set_drivedb_checkbox_enabled(True)
        if result.get("error"):
            self._warn_timer_error(str(result["error"]))
            # Откат к последнему известному состоянию (= not checked).
            self._set_drivedb_checkbox(self._drivedb_auto)
        else:
            self._drivedb_auto = checked
            # refresh() мог пересоздать строки во время полёта — выставляем
            # фактическое значение, а не только память.
            self._set_drivedb_checkbox(checked)

    def _warn_timer_error(self, error: str) -> None:
        """Показать пользователю отказ смены расписания обновлений."""
        if error == "helper_missing":
            _warn_q(
                self, _("Автообновление"),
                _("Автоматическое обновление недоступно на этой системе."))
        else:
            _warn_q(
                self, _("Автообновление"),
                _("Не удалось изменить расписание обновления: {err}").format(
                    err=error))

    def _set_drivedb_checkbox(self, value: bool) -> None:
        """Выставить чекбокс без вызова слота toggled."""
        self._timer_slot_guard = True
        try:
            for row in self._rows:
                if row.auto_checkbox is not None:
                    row.auto_checkbox.setChecked(value)
        finally:
            self._timer_slot_guard = False

    def _set_drivedb_checkbox_enabled(self, enabled: bool) -> None:
        for row in self._rows:
            if row.auto_checkbox is not None:
                row.auto_checkbox.setEnabled(enabled)

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._stop_workers()
        super().closeEvent(event)

    def _stop_workers(self) -> None:
        """Отвязать воркеров от панели (closeEvent — hide, не delete).

        terminate() здесь ЗАПРЕЩЁН: для Python-потока это pthread_cancel —
        pkexec/apt внутри run() может умереть на GIL-локе → crash.
        Воркеры и так без parent (см. _launch_callworker) — install и
        status отвязываем полностью: их результаты после закрытия не
        нужны.

        Toggle-воркер НЕ отвязываем: его done — единственный сбрасыватель
        _toggle_in_flight. Панель только скрыта и остаётся живым
        receiver'ом — done дойдёт и сбросит флаг; если панель всё же
        будет удалена до finished, Qt дропнет доставку на мёртвый
        bound-method receiver. Страховка на потерянный done —
        _reconcile_toggle_state() в refresh()."""
        try:
            workers = (self._installer, self._status_worker)
        except AttributeError:
            return  # деструктор — полей уже может не быть
        for w in workers:
            self._detach_worker(w)
        self._installer = None
        self._status_worker = None
        tw = self._toggle_worker
        if tw is not None:
            try:
                if tw.isRunning():
                    tw.requestInterruption()
            except RuntimeError:
                self._toggle_worker = None  # обёртка уже мертва

    def _detach_worker(self, w) -> None:
        if w is None:
            return
        try:
            w.disconnect()  # все сигналы воркера — больше ничего в панель
        except (TypeError, RuntimeError):
            pass
        try:
            if w.isRunning():
                w.requestInterruption()
                # disconnect() снял и cleanup-связки — вешаем заново.
                _KEEP_ALIVE_WORKERS.add(w)
                w.finished.connect(
                    lambda w=w: _KEEP_ALIVE_WORKERS.discard(w))
                w.finished.connect(w.deleteLater)
            else:
                _KEEP_ALIVE_WORKERS.discard(w)
                w.deleteLater()
        except RuntimeError:
            pass  # Qt-обёртка уже мертва
