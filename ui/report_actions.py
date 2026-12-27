"""ui/report_actions.py — действия с отчётом (R6).

- open_in_browser: самодостаточный HTML → <данные>/reports/ → браузер.
  Каталог данных тот же, что у HistoryStore (~/.local/share/diskmanager),
  права 0o700. Файлы старше 30 дней удаляются при каждом вызове,
  чтобы отчёты не копились на диске.
- save_pdf: QPdfWriter (A4, поля 15 мм) + QTextDocument — принимает
  только simple-вариант HTML (см. core/check_report.to_html(simple=True)).
- save_json / copy_text: сохранение текста и буфер обмена.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QUrl
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextDocument,
)
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from core.i18n import _
from core.version import APP_NAME, APP_VERSION
from ui.widgets.message_box import warning as _warn_q

logger = logging.getLogger(__name__)

_DATA_DIR = Path.home() / ".local" / "share" / "diskmanager"
_REPORTS_DIR = _DATA_DIR / "reports"

_RETENTION_SECONDS = 30 * 86400


def _purge_old_reports(reports_dir: Path, now: float) -> None:
    """Удалить файлы в reports/ старше 30 дней (по mtime)."""
    cutoff = now - _RETENTION_SECONDS
    try:
        entries = list(reports_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink()
                logger.info("Removed old report %s", entry)
        except OSError as exc:
            logger.warning("Cannot remove old report %s: %s", entry, exc)


def open_in_browser(html: str, filename: str) -> Path:
    """Записать HTML в <данные>/reports/<filename> и открыть в браузере."""
    reports = _REPORTS_DIR
    path = reports / Path(filename).name
    try:
        reports.mkdir(parents=True, exist_ok=True)
        reports.chmod(0o700)
        _purge_old_reports(reports, time.time())
        path.write_text(html, encoding="utf-8")
    except OSError as exc:
        logger.warning("Cannot write report %s: %s", path, exc)
        _warn_q(
            None, _("Отчёт"),
            _("Не удалось сохранить отчёт: {e}").format(e=exc))
        return path
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    return path


def _ask_save_path(
    parent: Optional[QWidget],
    caption: str,
    suggested: str,
    file_filter: str,
    suffix: str,
) -> Optional[Path]:
    path, _filter = QFileDialog.getSaveFileName(
        parent, caption, suggested, file_filter,
    )
    if not path:
        return None
    if not path.lower().endswith(suffix):
        path += suffix
    return Path(path)


def _write_pdf(html_simple: str, path: Path) -> None:
    """simple-HTML → PDF A4: компактный шрифт, футер «Стр. N из M» на каждой."""
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(
        QMarginsF(15, 15, 15, 15), QPageLayout.Unit.Millimeter,
    )
    writer.setResolution(72)    # 1 единица painter = 1 pt — как у документа
    doc = QTextDocument()
    # PDF — не экран: фиксируем компактный размер независимо от
    # ui.font_scale, чтобы строки реже переносились на A4.
    font = doc.defaultFont()
    font.setPointSizeF(min(font.pointSizeF() * 0.85, 8.0))
    doc.setDefaultFont(font)
    doc.setHtml(html_simple)
    area = writer.pageLayout().paintRect(QPageLayout.Unit.Point)
    footer_h = 14.0     # место под подпись «Стр. N из M» внизу страницы
    # painter на QPdfWriter: (0,0) = левый верх paintRect, рисование за
    # полями обрезается — футер кладём внутрь, уменьшив высоту страницы.
    doc.setPageSize(QSizeF(area.width(), area.height() - footer_h))
    pages = doc.pageCount()
    footer_font = QFont(font)
    footer_font.setPointSizeF(min(font.pointSizeF(), 6.5))
    painter = QPainter(writer)
    for i in range(pages):
        if i:
            writer.newPage()
        painter.save()
        painter.translate(0, -i * (area.height() - footer_h))
        clip = QRectF(0, i * (area.height() - footer_h),
                      area.width(), area.height() - footer_h)
        doc.drawContents(painter, clip)
        painter.restore()
        footer = _("{app} {ver} · Стр. {n} из {m}").format(
            app=APP_NAME, ver=APP_VERSION, n=i + 1, m=pages)
        painter.setFont(footer_font)
        painter.setPen(QColor("#888888"))
        painter.drawText(
            QRectF(0, area.height() - footer_h, area.width(), 12),
            Qt.AlignmentFlag.AlignCenter, footer)
    painter.end()


def save_pdf(
    parent: Optional[QWidget],
    html_simple: str,
    suggested: str,
) -> Optional[Path]:
    """Сохранить отчёт в PDF (A4, поля 15 мм). Отмена диалога → None."""
    path = _ask_save_path(
        parent,
        _("Сохранить отчёт в PDF"),
        suggested,
        _("PDF-документ (*.pdf)"),
        ".pdf",
    )
    if path is None:
        return None
    try:
        with open(path, "ab"):      # QPdfWriter о недоступном пути молчит
            pass
        _write_pdf(html_simple, path)
    except OSError as exc:
        logger.warning("Cannot write PDF %s: %s", path, exc)
        _warn_q(
            parent, _("Отчёт"),
            _("Не удалось сохранить PDF: {e}").format(e=exc))
        return None
    return path


def save_json(
    parent: Optional[QWidget],
    text: str,
    suggested: str,
) -> Optional[Path]:
    """Сохранить JSON-отчёт для поддержки. Отмена диалога → None."""
    path = _ask_save_path(
        parent,
        _("Сохранить отчёт для поддержки"),
        suggested,
        _("JSON-файл (*.json)"),
        ".json",
    )
    if path is None:
        return None
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        logger.warning("Cannot write report %s: %s", path, exc)
        _warn_q(
            parent, _("Отчёт"),
            _("Не удалось сохранить файл: {e}").format(e=exc))
        return None
    return path


def copy_text(text: str) -> None:
    """Скопировать текстовый отчёт в буфер обмена."""
    QApplication.clipboard().setText(text)
