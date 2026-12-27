"""ui/views/help_view.py — Help & Support view based on Markdown content."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.help_topics import HelpTopic, render_document, search_topics
from core.i18n import DEFAULT_LANGUAGE, _, get_language
from core.version import APP_LICENSE, APP_NAME, APP_VERSION
from ui.widgets.message_box import critical as _crit_q, information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)

_HELP_DIR = Path(__file__).resolve().parents[2] / "resources" / "help"


def load_help_markdown(lang: str) -> str:
    """Справка на языке интерфейса; нет файла — английская, нет и её — заглушка."""
    for code in (lang, DEFAULT_LANGUAGE):
        try:
            return (_HELP_DIR / f"{code}.md").read_text(encoding="utf-8")
        except OSError:
            continue
    return _("Справка временно недоступна: не найдены файлы в {path}").format(path=_HELP_DIR)


class HelpView(QWidget):
    """Help & Support — markdown with chapters and in-view search."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        app_cfg=None,
        store=None,
        history_store=None,
    ):
        super().__init__(parent)
        self._app_cfg = app_cfg
        self._store = store
        self._history_store = history_store
        self._update_worker = None
        self._topics: list[HelpTopic] = []
        self._current_device = ""
        self._build_ui()
        self._load_markdown()
        # Ширина по самому длинному пункту языка; +20 — полоса прокрутки
        toc_width = max(280, self._toc.sizeHintForColumn(0) + 20)
        self._splitter.setSizes([toc_width, 1480 - toc_width])

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self._about_btn = QPushButton(_("О программе"))
        self._about_btn.clicked.connect(self._show_about)
        self._update_btn = QPushButton(_("Проверить обновления"))
        self._update_btn.clicked.connect(self._check_updates)
        self._report_btn = QPushButton(_("Сообщить о проблеме"))
        self._report_btn.clicked.connect(self._report_problem)
        actions.addWidget(self._about_btn)
        actions.addWidget(self._update_btn)
        actions.addWidget(self._report_btn)
        actions.addStretch(1)
        root.addLayout(actions)

        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        search_label = QLabel(_("Поиск:"))
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText(_("Найти тему справки..."))
        self._search_next_btn = QPushButton(_("Далее"))
        self._search_next_btn.clicked.connect(self._find_next)
        self._search_edit.returnPressed.connect(self._find_next)
        self._search_edit.textChanged.connect(self._filter_topics)

        search_row.addWidget(search_label)
        search_row.addWidget(self._search_edit, 1)
        search_row.addWidget(self._search_next_btn)
        root.addLayout(search_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        self._toc = QTreeWidget()
        self._toc.setHeaderHidden(True)
        self._toc.setMaximumWidth(400)
        self._toc.setMinimumWidth(220)
        self._toc.itemActivated.connect(self._on_toc_activated)
        self._toc.itemClicked.connect(self._on_toc_activated)

        self._content = QTextBrowser()
        self._content.setOpenExternalLinks(True)
        self._content.setReadOnly(True)
        self._content.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        self._content.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        splitter.addWidget(self._toc)
        splitter.addWidget(self._content)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self._splitter = splitter

        root.addWidget(splitter, 1)

    def _load_markdown(self) -> None:
        text = self._strip_top_h1(load_help_markdown(get_language()))
        rendered, self._topics = render_document(text)
        rendered = self._absolutize_images(rendered)
        self._content.setMarkdown(rendered)
        self._rebuild_toc(self._topics)

    @staticmethod
    def _absolutize_images(markdown: str) -> str:
        """Относительные пути картинок → file:// URI рядом с файлами справки.

        QTextBrowser не резолвит относительные пути у setMarkdown()
        без источника — подменяем на абсолютные."""
        base = _HELP_DIR

        def _to_uri(m: "re.Match[str]") -> str:
            alt, target = m.group(1), m.group(2).strip()
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                return m.group(0)          # уже абсолютный URI
            return f"![{alt}]({(base / target).resolve().as_uri()})"

        return re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _to_uri, markdown)

    @staticmethod
    def _strip_top_h1(text: str) -> str:
        """Hide top file title heading from in-app rendering."""
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if line.strip():
                if line.lstrip().startswith("# "):
                    del lines[idx]
                    # Remove first empty line right after deleted title for cleaner top.
                    if idx < len(lines) and not lines[idx].strip():
                        del lines[idx]
                break
        return "\n".join(lines)

    def _rebuild_toc(self, topics: list[HelpTopic]) -> None:
        self._toc.clear()
        for topic in topics:
            item = QTreeWidgetItem([topic.title])
            item.setToolTip(0, topic.title)
            item.setData(0, Qt.ItemDataRole.UserRole, topic.anchor)
            self._toc.addTopLevelItem(item)
        if not topics:
            empty = QTreeWidgetItem([_("Ничего не найдено")])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self._toc.addTopLevelItem(empty)

    def _filter_topics(self, query: str) -> None:
        """Живой фильтр оглавления по модели тем (core.help_topics)."""
        self._rebuild_toc(search_topics(query, self._topics))

    def _on_toc_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        # scrollToAnchor не работает: Qt не переносит <a name> из markdown
        # в документ. Скроллим к заголовку по позиции блока в документе.
        title = item.text(0)
        doc = self._content.document()
        block = doc.firstBlock()
        while block.isValid():
            if (block.blockFormat().headingLevel() == 2
                    and block.text() == title):
                top = doc.documentLayout().blockBoundingRect(block).top()
                self._content.verticalScrollBar().setValue(int(top))
                return
            block = block.next()
        # тема без заголовка (вводная) — в начало документа
        if item is self._toc.topLevelItem(0):
            self._content.verticalScrollBar().setValue(0)

    def _find_next(self) -> None:
        query = self._search_edit.text().strip()
        if not query:
            return
        if not self._content.find(query):
            cur = self._content.textCursor()
            cur.movePosition(cur.MoveOperation.Start)
            self._content.setTextCursor(cur)
            self._content.find(query)

    # ------------------------------------------------------------------
    # About / updates / problem report
    # ------------------------------------------------------------------
    def _show_about(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(_("О программе"))
        box.setText(
            _("<b>{name} {ver}</b><br>"
              "Следит за здоровьем дисков и предупреждает "
              "о проблемах до потери данных.<br><br>"
              "Открытый исходный код. Работает в системном трее.")
            .format(name=APP_NAME, ver=APP_VERSION)
            + "<br>" + _("Лицензия: {name}").format(name=APP_LICENSE))
        app_icon = QApplication.windowIcon()
        if not app_icon.isNull():
            box.setIconPixmap(app_icon.pixmap(48, 48))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        # GNOME/Windows-layout QDialogButtonBox прижимает единственную
        # кнопку вправо — принудительно центрируем.
        bb = box.findChild(QDialogButtonBox)
        if bb is not None:
            bb.setCenterButtons(True)
            btn = bb.button(QDialogButtonBox.StandardButton.Ok)
            if btn is not None:
                # Платформенная иконка на OK в тёмной теме невидима.
                btn.setIcon(QIcon())
        box.exec()

    def _check_updates(self) -> None:
        if self._update_worker is not None:
            return
        manifest_url = ""
        if self._app_cfg is not None:
            manifest_url = str(
                self._app_cfg.get("updates", "manifest_url") or ""
            ).strip()
        self._update_btn.setEnabled(False)
        self._update_btn.setText(_("Проверяю обновления…"))
        self._update_worker = _spawn_update_worker(
            manifest_url, self._on_update_result)

    def _on_update_result(self, result) -> None:
        self._update_worker = None
        self._update_btn.setEnabled(True)
        self._update_btn.setText(_("Проверить обновления"))
        if result.status == "newer":
            text = _("Доступна новая версия {ver}.").format(ver=result.latest)
            if result.url:
                text += "\n" + result.url
            if result.sha256:
                text += "\nSHA-256: " + result.sha256
            box = QMessageBox(self)
            box.setWindowTitle(_("Обновления"))
            box.setIcon(QMessageBox.Icon.Information)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(text)
            box.exec()
        elif result.status == "current":
            _info_q(
                self, _("Обновления"),
                _("У вас последняя версия ({ver}).").format(ver=result.latest),
            )
        elif result.status == "unconfigured":
            _info_q(
                self, _("Обновления"),
                _("Канал обновлений не настроен. Новые версии "
                  "устанавливаются вместе с обновлениями системы "
                  "или новым установочным пакетом."),
            )
        else:
            _warn_q(
                self, _("Обновления"),
                _("Не удалось проверить обновления. "
                  "Проверьте подключение к сети."),
            )

    def set_device(self, device_path: str) -> None:
        """main_window пробрасывает сюда диск, выбранный в боковой панели,
        — отчёт о проблеме собирается для него (иначе — первого из списка)."""
        self._current_device = device_path or ""

    def _report_problem(self) -> None:
        """Save a diagnostic ZIP the user can attach to a bug report."""
        device_path = ""
        snap = None
        if self._store is not None:
            paths = self._store.device_paths()
            path = self._current_device if self._current_device in paths else ""
            if not path and paths:
                path = paths[0]
            if path:
                device_path = path
                snap = self._store.device(device_path)
        import datetime
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _filter = QFileDialog.getSaveFileName(
            self,
            _("Сохранить отчёт о проблеме"),
            f"diskmanager_report_{ts}.zip",
            _("ZIP-архив (*.zip)"),
        )
        if not path:
            return
        try:
            from core.diagnostic_bundle import build_bundle
            data = build_bundle(
                device_path,
                snap=snap,
                history_store=self._history_store,
            )
            with open(path, "wb") as fh:
                fh.write(data)
            _info_q(
                self,
                _("Отчёт сохранён"),
                _("Отчёт сохранён:\n{path}\n\n"
                  "Приложите этот файл к описанию проблемы.")
                .format(path=path),
            )
        except Exception as exc:
            _crit_q(
                self,
                _("Ошибка"),
                _("Не удалось сохранить отчёт:\n{err}").format(err=str(exc)),
            )


class _UpdateCheckWorker(QThread):
    """Runs the manifest fetch off the GUI thread.

    Создаётся БЕЗ родителя через _spawn_update_worker: QThread, привязанный
    к виджету, при уничтожении виджета во время fetch удаляется живым —
    Qt завершает процесс с 'QThread: Destroyed while thread is still running'.
    """

    done = pyqtSignal(object)

    def __init__(self, manifest_url: str, parent=None):
        super().__init__(parent)
        self._manifest_url = manifest_url

    def run(self) -> None:
        from core.update_checker import UpdateResult, check_for_update
        try:
            self.done.emit(check_for_update(APP_VERSION, self._manifest_url))
        except Exception as exc:  # noqa: BLE001 - button must re-enable
            self.done.emit(UpdateResult(status="error", message=str(exc)))


_ACTIVE_UPDATE_WORKERS: set = set()


def _spawn_update_worker(manifest_url: str, slot) -> _UpdateCheckWorker:
    """Unparented воркер, удерживаемый реестром до ``finished``.

    Реестр держит обёртку живой, пока поток работает; ``deleteLater``
    освобождает C++-объект, когда цикл событий сможет его обработать.
    Слот ``done`` отвяжется сам, если его получатель уже уничтожен.
    """
    worker = _UpdateCheckWorker(manifest_url)
    worker.done.connect(slot)
    _ACTIVE_UPDATE_WORKERS.add(worker)
    worker.finished.connect(lambda: _ACTIVE_UPDATE_WORKERS.discard(worker))
    worker.finished.connect(worker.deleteLater)
    worker.start()
    return worker
