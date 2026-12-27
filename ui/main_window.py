"""ui/main_window.py — DiskDiagnosticsCenterWindow.

Layout (Variant A — Sidebar + Stacked Views):

  ┌─────────────────────────────────────────────────────┐
  │  [≡] DiskManager — Disk Diagnostics Center   [_][X] │
  ├──────────────┬──────────────────────────────────────┤
  │  DISK LIST   │  Section navigation tabs             │
  │  ──────────  │  ──────────────────────────────────  │
  │  /dev/sda ●  │                                      │
  │  /dev/sdb ○  │        <active view content>         │
  │              │                                      │
  │  [+ Refresh] │                                      │
  └──────────────┴──────────────────────────────────────┘

Navigation sections (QStackedWidget) — variant 1, 7 sections:
  0 — Summary
  1 — Diagnostics
  2 — Maintenance
  3 — Data Recovery
  4 — Benchmark
  5 — Settings
  6 — Help
"""

from __future__ import annotations

import logging
import stat
import threading
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (Qt, QTimer, QSize, QEvent, QObject,
                          QCoreApplication, pyqtSignal)
from PyQt6.QtGui import QColor, QFont, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QComboBox,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.freshness import age_seconds, fmt_age, is_stale
from core.health_gatekeeper import health_label as _health_label
from core.i18n import _
from core.mounts import lsblk_mountpoints_all
from ui.theme_helpers import (
    themed, semantic, sidebar_qss, header_panel_qss, is_dark,
    secondary_button_qss,
)
from ui.widgets.message_box import warning as _warn_q

logger = logging.getLogger(__name__)


_VOL_CACHE: dict = {}
_VOL_FETCHING = False
_VOL_LAST_FETCH = float("-inf")


class _VolSignals(QObject):
    """Фоновый lsblk завершился — подписи томов можно перерисовать."""
    refreshed = pyqtSignal()


_VOL_SIGNALS: Optional[_VolSignals] = None


def _vol_signals() -> _VolSignals:
    """Ленивый синглтон (QObject требует QApplication — создаём при
    первом обращении из GUI-потока)."""
    global _VOL_SIGNALS
    if _VOL_SIGNALS is None:
        _VOL_SIGNALS = _VolSignals()
    return _VOL_SIGNALS
_VOL_TTL_S = 30.0


def _mounted_volume_names(path: str) -> str:
    """Имена смонтированных томов диска ("DATA1, /"), '' если нет или ошибка.

    Для /media|/mnt — имя папки точки монтирования, иначе сама точка.
    swap и /boot* пропускаются. Один общий `lsblk -J` на все диски раз в
    30 с (не subprocess на каждый диск — подвисший USB раньше морозил UI
    на timeout×N).
    """
    if not path.startswith("/dev/"):
        return ""
    now = time.monotonic()
    hit = _VOL_CACHE.get(path)
    if hit and now - hit[0] < _VOL_TTL_S:
        return hit[1]
    # Один общий lsblk в daemon-потоке: UI никогда не блокируется, на
    # время первого запроса отдаём устаревшее/''. _VOL_LAST_FETCH гасит
    # повторные запуски для устройств, которых нет в выводе lsblk.
    global _VOL_FETCHING, _VOL_LAST_FETCH
    if not _VOL_FETCHING and now - _VOL_LAST_FETCH >= _VOL_TTL_S:
        _VOL_FETCHING = True

        def _fetch() -> None:
            global _VOL_FETCHING, _VOL_LAST_FETCH
            all_mps: dict = {}
            try:
                all_mps = lsblk_mountpoints_all() or {}
            except Exception as _exc:
                logger.debug("vol-mounts fetch: %s", _exc)
            finally:
                _VOL_FETCHING = False
                _VOL_LAST_FETCH = time.monotonic()
            stamp = _VOL_LAST_FETCH
            for dev, mps in all_mps.items():
                names: list[str] = []
                for mp in mps:
                    if mp.startswith(("[SWAP]", "/boot")):
                        continue
                    name = (Path(mp).name if mp.startswith(("/media/", "/run/media/", "/mnt/")) else mp)
                    if name not in names:
                        names.append(name)
                _VOL_CACHE[dev] = (stamp, ", ".join(names))
            _vol_signals().refreshed.emit()
        threading.Thread(target=_fetch, daemon=True).start()
    return _VOL_CACHE.get(path, (0, ""))[1]


def _disk_item_label(path: str, model: str = "") -> str:
    lines = [model, path] if model else [path]
    vols = _mounted_volume_names(path)
    if vols:
        lines.append(vols)
    return "\n".join(lines)


def _is_present_block_device(path: str) -> bool:
    """Return True for present real /dev block devices and synthetic entries.

    Synthetic controller entries (e.g. controller:ata8) must stay visible for
    diagnostics/repair workflows even when no /dev node is currently available.
    """
    if not path:
        return False
    if path.startswith("controller:"):
        return True
    if not path.startswith("/dev/"):
        # Keep non-/dev synthetic identifiers visible in UI.
        return True
    p = Path(path)
    if not p.exists():
        return False
    try:
        mode = p.stat().st_mode
    except OSError:
        return False
    return stat.S_ISBLK(mode)

# Section indices (must match _build_nav_bar order) — вариант 1, 7 разделов
SEC_SUMMARY = 0
SEC_HISTORY = 1
SEC_DIAGNOSTICS = 2
SEC_MAINTENANCE = 3
SEC_RECOVERY = 4
SEC_BENCHMARK = 5
SEC_SETTINGS = 6
SEC_HELP = 7

def _get_sections() -> list[tuple[int, str]]:
    return [
        (SEC_SUMMARY,     _("Сводка")),
        (SEC_HISTORY,     _("История проверок")),
        (SEC_DIAGNOSTICS, _("Диагностика")),
        (SEC_MAINTENANCE, _("Обслуживание")),
        (SEC_RECOVERY,    _("Восстановление данных")),
        (SEC_BENCHMARK,   _("Тест скорости")),
        (SEC_SETTINGS,    _("Настройки")),
        (SEC_HELP,        _("Справка")),
    ]


# Theme-icon candidates per section (freedesktop/KDE Breeze names, in order).
SECTION_ICON_NAMES: dict[int, tuple[str, ...]] = {
    SEC_SUMMARY:     ("view-list-icons", "drive-harddisk"),
    SEC_HISTORY:     ("edit-copy", "document-open-recent", "view-history"),
    SEC_DIAGNOSTICS: ("system-search", "edit-find"),
    SEC_MAINTENANCE: ("tools", "applications-engineering", "configure"),
    SEC_RECOVERY:    ("media-floppy", "document-save", "edit-undo"),
    SEC_BENCHMARK:   ("speedometer", "utilities-system-monitor"),
    SEC_SETTINGS:    ("configure", "preferences-system"),
    SEC_HELP:        ("help-contents", "help-faq"),
}


def _tint_icon(icon: QIcon, color: str) -> QIcon:
    """Recolor a monochrome theme icon to *color* (SourceIn composite).

    Dark icon themes draw dark glyphs — invisible on the dark sidebar.
    Tinted pixmaps keep alpha and replace the ink with the palette
    window-text colour.
    """
    from PyQt6.QtGui import QPainter
    tinted = QIcon()
    for size in (14, 16, 24, 32, 48):
        pm = icon.pixmap(size, size)
        if pm.isNull():
            continue
        p = QPainter(pm)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillRect(pm.rect(), QColor(color))
        p.end()
        tinted.addPixmap(pm)
    return tinted if not tinted.isNull() else icon


def _section_icon(idx: int) -> QIcon:
    # Разделы с собственным SVG: нужный вид гарантирован вне зависимости
    # от того, какие иконки даёт системная тема.
    res_name = _SECTION_RESOURCE_ICONS.get(idx)
    if res_name:
        from pathlib import Path
        res_dir = Path(__file__).resolve().parent.parent / "resources"
        icon = QIcon(str(res_dir / res_name))
        if not icon.isNull():
            return _tint_icon(icon, semantic("text")) if is_dark() else icon
    for name in SECTION_ICON_NAMES.get(idx, ()):
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return _tint_icon(icon, semantic("text")) if is_dark() else icon
    return QIcon()


_SECTION_RESOURCE_ICONS = {
    SEC_RECOVERY: "nav-floppy.svg",
}

_HEALTH_ROLES = {
    "Good":    "ok",
    "Caution": "warn",
    "Bad":     "error",
    "Failed":  "error",
    "ControllerFault": "text",
    "Unknown": "muted",
}

# Разделы, работающие в контексте выбранного диска (показывают DiskSelector
# и дисковый заголовок). «Сводка» — экран про все диски сразу, селектор и
# per-disk шапка там дублируют карточки; «Подробности» в её слоте —
# исключение, обрабатывается через _in_disk_context().
_DISK_CONTEXT_SECTIONS = {SEC_DIAGNOSTICS, SEC_MAINTENANCE, SEC_RECOVERY, SEC_BENCHMARK}

class DiskDiagnosticsCenterWindow(QMainWindow):
    """Main window for the Disk Diagnostics Center.

    Signals:
      open_safe_copy_requested(device_path)  — emitted when tray/external code
          wants to open the Safe Copy view pre-filled with a device.
      recovery_active_changed(bool)  — forwarded from SafeCopyView;
          True = recovery session open (running/paused/failed),
          False = session closed (idle/completed).
    """

    open_safe_copy_requested = pyqtSignal(str)   # device_path
    recovery_active_changed = pyqtSignal(bool)   # True=session open, False=closed
    settings_saved = pyqtSignal()                # emitted when SettingsView saves config
    # Просьба SettingsView перезапустить приложение для смены языка
    language_restart_requested = pyqtSignal()
    op_mode_changed = pyqtSignal()               # emitted when a view switches op mode

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        op_mode_mgr=None,   # core.op_mode.OpModeManager (optional, for Manual-mode gate)
        helper_path: Optional[str] = None,
        app_cfg=None,       # core.app_config.AppConfig (optional, for runtime policies)
        history_store=None, # core.history_store.HistoryStore (optional, for SMART Diff)
        monitor=None,       # SmartMonitor QThread (optional, for freshness warning)
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._op_mode_mgr = op_mode_mgr
        self._helper_path = helper_path
        self._app_cfg = app_cfg
        self._history_store = history_store
        self._monitor = monitor
        self._current_device: Optional[str] = None
        # ссылки для горячего рефита размеров под масштаб шрифта
        # и перекраски при смене темы (_retheme_chrome)
        self._sidebar: Optional[QWidget] = None
        self._nav_header: Optional[QLabel] = None
        self._nav_list: Optional[QListWidget] = None
        self._device_header: Optional[QWidget] = None
        self._header_model: Optional[QLabel] = None
        self._header_detail: Optional[QLabel] = None
        self._header_freshness: Optional[QLabel] = None
        # Локальный флаг «сессия восстановления открыта» — для busy-гейта
        # мастера перезапуска (recovery-status helper'а не используем: он
        # потребляет exit_code завершённой сессии).
        self._recovery_active = False
        # Живая иконка приложения в трее — ставится из main.py после
        # setup_ui(). isSystemTrayAvailable() — это лишь поддержка DE,
        # при ui.mode=window иконки нет и прятать окно некуда.
        self._tray_icon: Optional[QSystemTrayIcon] = None
        # epoch инкрементируется при каждой смене флага — TTL-кэш busy-гейта
        # мастера сброса инвалидируется на стороне писателя: изменение флага
        # между опросами провайдера не теряется.
        self._recovery_active_epoch = 0

        def _update_recovery_flag(active: bool) -> None:
            self._recovery_active = active
            self._recovery_active_epoch += 1
        self.recovery_active_changed.connect(_update_recovery_flag)

        # Expert Mode Gate — persisted via AppConfig advanced/expert_mode
        self._expert_gate = None
        if app_cfg is not None:
            from core.expert_mode_gate import ExpertModeGate
            self._expert_gate = ExpertModeGate(app_cfg, parent=self)

        self.setWindowTitle(_("DiskManager — Disk Diagnostics Center"))
        self.setMinimumSize(900, 600)
        self.resize(1100, 700)

        self._build_ui()
        self._setup_accessibility()
        self._setup_shortcuts()
        self._connect_store()

        # Populate with already-known devices
        for snap in store.all_devices():
            self._on_device_added(snap.path)

        # Clean up any devices that no longer exist physically
        self._cleanup_disconnected_devices()

        # Set up periodic cleanup timer (every 30 seconds)
        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.timeout.connect(self._cleanup_disconnected_devices)
        self._cleanup_timer.start(30000)  # 30 seconds

        # Default: select first device if any
        if self._disk_list.count() > 0:
            self._disk_list.setCurrentRow(0)
        # Ensure the initially selected section is materialized (not placeholder)
        # so Diagnostics content is visible immediately after window opens.
        self._on_nav_changed(self._nav_list.currentRow())

        # Фоновая проверка обновлений по настройке «Проверять обновления
        # программы» — отложенная, чтобы не конкурировать с прогревом окна.
        self._update_worker = None
        QTimer.singleShot(4000, self._auto_check_updates)

    def _auto_check_updates(self) -> None:
        """Разовая проверка обновлений при старте — если разрешена в
        настройках и настроен manifest_url. Тихая: результат виден
        только при наличии новой версии (в статус-баре + кнопка справки)."""
        if self._app_cfg is None or self._update_worker is not None:
            return
        raw = str(self._app_cfg.get("updates", "check_enabled") or "")
        if raw.strip().lower() in ("false", "0", "no"):
            return
        manifest_url = str(
            self._app_cfg.get("updates", "manifest_url") or "").strip()
        if not manifest_url:
            return
        from ui.views.help_view import _spawn_update_worker
        self._update_worker = _spawn_update_worker(
            manifest_url, self._on_auto_update_result)

    def _on_auto_update_result(self, result) -> None:
        self._update_worker = None
        if getattr(result, "status", "") != "newer":
            return
        self._status_bar.showMessage(
            _("Доступна новая версия {ver} — подробности в разделе "
              "«Справка» → «Проверить обновления».").format(
                ver=result.latest))

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)
        root_layout.addWidget(splitter)

        # ---- Left sidebar ----
        sidebar = self._build_sidebar()
        splitter.addWidget(sidebar)
        splitter.setStretchFactor(0, 0)

        # ---- Right panel ----
        right = self._build_right_panel()
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)

        splitter.setSizes([220, 880])

        # Status bar
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._status_bar.showMessage(_("Готов"))
        self._freshness_lbl = QLabel()
        # Глобальный QWidget{background} в теме рисует плашку под
        # постоянным виджетом статус-бара — делаем его прозрачным.
        self._freshness_lbl.setStyleSheet(
            "background: transparent; padding-right: 8px;")
        self._status_bar.addPermanentWidget(self._freshness_lbl)
        # Уголок-«схват» ресайза в тёмной теме выглядит посторонним
        # квадратом — размер окна меняется за любой край.
        self._status_bar.setSizeGripEnabled(False)
        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(30_000)
        self._freshness_timer.timeout.connect(self._update_freshness_lbl)
        self._freshness_timer.start()
        self._update_freshness_lbl()

    def _sidebar_width(self) -> int:
        """Ширина сайдбара по метрикам шрифта: при увеличенном шрифте
        (настройка для слабовидящих) самый длинный пункт меню помещается."""
        fm = self.fontMetrics()
        labels_w = max(fm.horizontalAdvance(lbl) for _, lbl in _get_sections())
        return max(220, labels_w + 20 + 40)  # иконка + отступы

    def _refit_font_layout(self) -> None:
        """Пересчитать размеры, привязанные к шрифту (горячая смена масштаба)."""
        # app.setFont доходит до виджетов через ApplicationFontChange — он ещё
        # в очереди, если нас позвали из обработчика settings_saved. Доставляем
        # синхронно, иначе метрики измерим по старому шрифту.
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.sendPostedEvents(None, QEvent.Type.ApplicationFontChange)
        if self._sidebar is not None:
            self._sidebar.setFixedWidth(self._sidebar_width())
        if self._nav_header is not None:
            self._nav_header.setFixedHeight(
                max(40, self.fontMetrics().height() + 16))
        self._nav_list.updateGeometry()
        self._retheme_chrome()

    def _retheme_chrome(self) -> None:
        """Перекрасить элементы с одноразовыми stylesheet'ами и иконками.

        apply_theme() обновляет палитру/глобальный QSS, но инлайн-стили
        сайдбара, шапки и подписей, а также тонированные иконки навигации
        ставятся один раз при построении — после смены темы их надо
        применить заново, иначе сайдбар остаётся в старой теме.
        """
        if self._sidebar is not None:
            self._sidebar.setStyleSheet(sidebar_qss())
        if self._device_header is not None:
            self._device_header.setStyleSheet(header_panel_qss())
        if self._header_model is not None:
            self._header_model.setStyleSheet(themed(
                "font-size: 14px; font-weight: bold; color: #2c3e50;"))
        if self._header_detail is not None:
            self._header_detail.setStyleSheet(themed(
                "font-size: 11px; color: #7f8c8d;"))
        if self._header_freshness is not None:
            self._header_freshness.setStyleSheet(themed(
                "font-size: 11px; color: #7f8c8d;"))
        # Иконки разделов тонируются только в тёмной теме — пересобираем,
        # иначе тёмные глифы не видно на тёмном сайдбаре (и наоборот).
        if self._nav_list is not None:
            for row, (idx, _label) in enumerate(_get_sections()):
                item = self._nav_list.item(row)
                if item is not None:
                    item.setIcon(_section_icon(idx))

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setStyleSheet(sidebar_qss())
        sidebar.setFixedWidth(self._sidebar_width())
        self._sidebar = sidebar

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Disk list — вариант 1: скрытая модель выбранного диска.
        # Виджет не добавлен в layout: выбор диска живёт в DiskSelector
        # над дисковыми разделами, но список сохраняет данные/статусы
        # и обратную совместимость (тесты, _select_device_in_sidebar).
        self._disk_list = QListWidget()
        self._disk_list.setObjectName("diskList")
        self._disk_list.setIconSize(QSize(33, 22))
        self._disk_list.currentRowChanged.connect(self._on_disk_row_changed)
        self._disk_list.hide()

        # Nav section list
        nav_header = QLabel(f"  {_('Разделы')}")
        nav_header.setFixedHeight(
            max(40, self.fontMetrics().height() + 16))
        nav_header.setObjectName("sidebarHeader")
        self._nav_header = nav_header
        layout.addWidget(nav_header)

        self._nav_list = QListWidget()
        self._nav_list.setObjectName("navList")
        self._nav_list.setIconSize(QSize(20, 20))
        self._nav_list.setSpacing(0)
        self._nav_list.setUniformItemSizes(True)
        self._nav_list.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        for _idx, label in _get_sections():
            self._nav_list.addItem(QListWidgetItem(_section_icon(_idx), label))
        self._nav_list.setCurrentRow(SEC_SUMMARY)
        self._nav_list.currentRowChanged.connect(self._on_nav_changed)
        layout.addWidget(self._nav_list)

        # Refresh button
        refresh_btn = QPushButton(_("↻  Обновить данные"))
        refresh_btn.setObjectName("refreshBtn")
        refresh_btn.clicked.connect(self._on_refresh_clicked)
        layout.addWidget(refresh_btn)

        return sidebar

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Device header bar
        self._device_header = self._build_device_header()
        layout.addWidget(self._device_header)

        # Shared disk selector — visible only over disk-context sections
        from ui.widgets.disk_selector import DiskSelector
        self._disk_selector = DiskSelector()
        self._disk_selector.setContentsMargins(16, 10, 16, 4)
        self._disk_selector.device_changed.connect(self._on_selector_device_changed)
        self._disk_selector.hide()
        layout.addWidget(self._disk_selector)

        # Stacked views
        self._stack = QStackedWidget()
        layout.addWidget(self._stack)

        # Lazily import views to avoid circular imports at module load time
        self._views: dict[int, QWidget] = {}
        self._details_view: Optional[QWidget] = None
        # Дочерние экраны «Восстановления данных»: hub меняет свой слот на
        # SafeCopyView/FSRepairView по action_requested (как «Подробности»).
        self._safe_copy_view: Optional[QWidget] = None
        self._fs_repair_view: Optional[QWidget] = None
        self._recovery_child: Optional[QWidget] = None
        # Активный дочерний экран (SafeCopyView/FSRepairView) внутри
        # host-оболочки _recovery_child — выбор диска сайдбара доезжает
        # до него, а не до пустой оболочки (см. _notify_view_device).
        self._recovery_child_view: Optional[QWidget] = None
        # F10: раннер и таймер полной проверки принадлежат окну
        # (runner_host для FullCheckView) — прогон переживает уход с экрана.
        self._full_check_view: Optional[QWidget] = None
        self.full_check_runner = None
        self.full_check_timer = None
        self._init_placeholder_views()

        return panel

    def _build_device_header(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("deviceHeader")
        bar.setFixedHeight(52)
        bar.setStyleSheet(header_panel_qss())
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 4, 16, 4)

        self._header_model = QLabel(_("Выберите диск"))
        self._header_model.setStyleSheet(themed("font-size: 14px; font-weight: bold; color: #2c3e50;"))
        layout.addWidget(self._header_model)

        self._header_detail = QLabel("")
        self._header_detail.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        layout.addWidget(self._header_detail)

        self._header_freshness = QLabel("")
        self._header_freshness.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        layout.addWidget(self._header_freshness)

        layout.addStretch()

        self._header_health = QLabel("")
        self._header_health.setStyleSheet(themed("font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"))
        layout.addWidget(self._header_health)

        return bar

    def _init_placeholder_views(self) -> None:
        """Create placeholder widgets for all sections; real views loaded lazily."""
        for idx, label in _get_sections():
            placeholder = _PlaceholderView(label)
            self._stack.addWidget(placeholder)
            self._views[idx] = placeholder

    # ------------------------------------------------------------------
    # Lazy view loading
    # ------------------------------------------------------------------

    def _ensure_view(self, idx: int) -> None:
        """Replace placeholder with real view on first access."""
        current = self._views.get(idx)
        if current is None or not isinstance(current, _PlaceholderView):
            return  # already loaded

        real: Optional[QWidget] = None
        try:
            # Вариант 1: пока новые экраны (W2.x) не готовы, разделы мапятся
            # на существующие view.
            if idx == SEC_SUMMARY:
                from ui.views.summary_view import SummaryView
                real = SummaryView(
                    self._store,
                    app_cfg=self._app_cfg,
                    monitor=self._monitor,
                )
                real.action_requested.connect(self._on_summary_action)
                real.details_requested.connect(self._show_disk_details)
            elif idx == SEC_HISTORY:
                from ui.views.check_history_view import CheckHistoryView
                real = CheckHistoryView(
                    self._history_store, self._store)
                real.repeat_requested.connect(self._on_history_repeat)
            elif idx == SEC_DIAGNOSTICS:
                from ui.views.diagnostics_by_type_view import DiagnosticsByTypeView
                real = DiagnosticsByTypeView(
                    self._store,
                    helper_path=self._helper_path,
                    op_mode_mgr=self._op_mode_mgr,
                    app_cfg=self._app_cfg,
                    history_store=self._history_store,
                )
                real.repair_surface_requested.connect(
                    self.navigate_to_maintenance
                )
                real._history_panel.open_requested.connect(
                    self.navigate_to_history
                )
            elif idx == SEC_RECOVERY:
                from ui.views.recovery_hub_view import RecoveryHubView
                real = RecoveryHubView(
                    self._store,
                    op_mode_mgr=self._op_mode_mgr,
                    helper_path=self._helper_path,
                    app_cfg=self._app_cfg,
                    recovery_active=lambda: (
                        self._recovery_active, self._recovery_active_epoch),
                )
                real.action_requested.connect(self._on_recovery_action)
                real.recovery_active_changed.connect(self.recovery_active_changed)
            elif idx == SEC_SETTINGS:
                from ui.views.settings_view import SettingsView
                real = SettingsView(app_cfg=self._app_cfg,
                                    expert_gate=self._expert_gate)
                real.settings_saved.connect(self.settings_saved)
                real.language_restart_requested.connect(
                    self.language_restart_requested)
            elif idx == SEC_HELP:
                from ui.views.help_view import HelpView
                real = HelpView(
                    app_cfg=self._app_cfg,
                    store=self._store,
                    history_store=self._history_store,
                )
            elif idx == SEC_BENCHMARK:
                from ui.views.benchmark_view import BenchmarkView
                real = BenchmarkView(
                    self._store,
                    op_mode_mgr=self._op_mode_mgr,
                    helper_path=self._helper_path,
                    app_cfg=self._app_cfg,
                )
                real.navigate_to_safe_copy.connect(
                    lambda dev: self.navigate_to_safe_copy(dev)
                )
            elif idx == SEC_MAINTENANCE:
                from ui.views.maintenance_view import MaintenanceView
                real = MaintenanceView(
                    self._store,
                    helper_path=self._helper_path,
                    app_cfg=self._app_cfg,
                    op_mode_mgr=self._op_mode_mgr,
                    recovery_active=lambda: (
                        self._recovery_active, self._recovery_active_epoch),
                )
                real.copy_data_requested.connect(self.navigate_to_safe_copy)
        except Exception as exc:
            logger.warning("Failed to load view %d: %s", idx, exc)
            real = _ErrorView(_("Ошибка загрузки раздела:\n{exc}").format(exc=exc))

        if real is not None:
            self._stack.removeWidget(current)
            current.deleteLater()
            self._stack.insertWidget(idx, real)
            self._views[idx] = real
            self._apply_accessible_names(real)

        # Notify view of current device
        if self._current_device:
            self._notify_view_device(idx, self._current_device)

    def _on_view_op_mode_changed(self) -> None:
        """Re-emit op-mode change and refresh banners in all loaded views."""
        for view in self._views.values():
            if hasattr(view, "_refresh_mode_banner"):
                try:
                    view._refresh_mode_banner()
                except Exception as exc:
                    logger.debug("mode-banner refresh failed for %r: %s", view, exc)
        self.op_mode_changed.emit()

    def _notify_view_device(self, idx: int, device_path: str) -> None:
        """Call set_device(path) on a view if it supports it."""
        view = self._views.get(idx)
        stacked = self._stack.widget(idx)
        # Если в слоте подменённый виджет («Подробности» поверх «Сводки»),
        # устройство отправляем ему — иначе карточки получат новый путь,
        # а открытые подробности останутся на старом диске.
        if stacked is not None and stacked is not view:
            view = stacked
        if view is not None and view is self._recovery_child:
            # Слот «Восстановление данных» занят host-оболочкой без
            # set_device — выбор идёт активному дочернему экрану
            # (SafeCopyView/FSRepairView). При открытой сессии копирования
            # устройство операции подменять нельзя: set_device перенацелил
            # бы источник/назначение под чужим идущим процессом.
            if self._recovery_active:
                return
            view = self._recovery_child_view
        if view and hasattr(view, "set_device"):
            try:
                view.set_device(device_path)
            except Exception as exc:
                logger.warning("View %d set_device error: %s", idx, exc)

    # ------------------------------------------------------------------
    # Store connections
    # ------------------------------------------------------------------

    def _connect_store(self) -> None:
        self._store.device_added.connect(self._on_device_added)
        self._store.device_removed.connect(self._on_device_removed)
        self._store.device_updated.connect(self._on_device_updated)
        _vol_signals().refreshed.connect(self._refresh_volume_labels)

    def _refresh_volume_labels(self) -> None:
        """Фоновый lsblk обновил _VOL_CACHE — пересчитать подписи томов
        без ожидания следующего SMART-цикла."""
        for i in range(self._disk_list.count()):
            item = self._disk_list.item(i)
            path = item.data(Qt.ItemDataRole.UserRole)
            if not path:
                continue
            snap = self._store.device(path)
            item.setText(_disk_item_label(path, snap.model if snap else ""))

    def _on_device_added(self, path: str) -> None:
        for i in range(self._disk_list.count()):
            if self._disk_list.item(i).data(Qt.ItemDataRole.UserRole) == path:
                return  # already present
        
        # Check if device physically exists before adding to UI.
        if not _is_present_block_device(path):
            logger.debug("Device %s not found in filesystem, skipping UI addition", path)
            return
        
        snap = self._store.device(path)
        label = _disk_item_label(path, snap.model if snap else "")
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, path)
        if snap:
            color = semantic(_HEALTH_ROLES.get(snap.health_status, "muted"))
            item.setForeground(QColor(color))
            item.setIcon(self._get_device_icon(snap))
        self._disk_list.addItem(item)
        if self._disk_list.currentRow() < 0:
            self._disk_list.setCurrentRow(0)
        self._sync_disk_selector()

    def _on_device_removed(self, path: str) -> None:
        for i in range(self._disk_list.count()):
            if self._disk_list.item(i).data(Qt.ItemDataRole.UserRole) == path:
                self._disk_list.takeItem(i)
                break
        if self._current_device == path:
            self._current_device = None
            self._update_device_header(None)
        self._sync_disk_selector()

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        # Skip update if device no longer exists physically.
        if not _is_present_block_device(snap.path):
            logger.debug("Device %s no longer exists, removing from UI", snap.path)
            self._on_device_removed(snap.path)
            return
            
        for i in range(self._disk_list.count()):
            item = self._disk_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == snap.path:
                label = _disk_item_label(snap.path, snap.model)
                item.setText(label)
                color = semantic(_HEALTH_ROLES.get(snap.health_status, "muted"))
                item.setForeground(QColor(color))
                item.setIcon(self._get_device_icon(snap))
                break
        if self._current_device == snap.path:
            self._update_device_header(snap)
        self._sync_disk_selector()

    def _cleanup_disconnected_devices(self) -> None:
        """Remove devices from UI list that no longer exist in filesystem."""
        removed = []
        for i in reversed(range(self._disk_list.count())):
            item = self._disk_list.item(i)
            path = item.data(Qt.ItemDataRole.UserRole)
            if not _is_present_block_device(path):
                removed.append(path)
                self._disk_list.takeItem(i)

        for path in removed:
            logger.debug("Cleaned up disconnected device %s from UI", path)
            if self._current_device == path:
                self._current_device = None
                self._update_device_header(None)
        if removed:
            self._sync_disk_selector()

    def _get_device_icon(self, snap: DeviceSnapshot) -> QIcon:
        from ui.device_icons import device_icon
        return device_icon(snap)

    # ------------------------------------------------------------------
    # Navigation handlers
    # ------------------------------------------------------------------

    def _on_disk_row_changed(self, row: int) -> None:
        if row < 0:
            self._current_device = None
            active_idx = self._nav_list.currentRow()
            if active_idx not in (SEC_SETTINGS, SEC_HELP):
                self._update_device_header(None)
            self._update_selector_status()
            return
        item = self._disk_list.item(row)
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        self._current_device = path
        snap = self._store.device(path)
        active_idx = self._nav_list.currentRow()
        self._ensure_view(active_idx)
        if active_idx not in (SEC_SETTINGS, SEC_HELP):
            self._update_device_header(snap)
        # Notify active view
        self._notify_view_device(active_idx, path)
        # Sync shared selector (no signal loop: same-path emit is a no-op)
        self._disk_selector.select_device(path)
        self._update_selector_status()

    def _sync_disk_selector(self) -> None:
        """Пересобрать список дисков в DiskSelector из скрытого _disk_list."""
        items: list[tuple[str, str]] = []
        for i in range(self._disk_list.count()):
            path = self._disk_list.item(i).data(Qt.ItemDataRole.UserRole)
            snap = self._store.device(path)
            title = f"{snap.model} — {path}" if snap and snap.model else path
            items.append((path, title, snap.health_status if snap else ""))
        self._disk_selector.set_devices(items)
        self._update_selector_status()

    def _update_selector_status(self) -> None:
        """Мета-данные и вердикт рядом с комбобоксом выбора диска."""
        snap = self._store.device(self._current_device) if self._current_device else None
        if snap is None:
            self._disk_selector.set_status("", "")
            return
        parts = []
        if snap.serial:
            parts.append(f"S/N: {snap.serial}")
        if snap.capacity_bytes:
            parts.append(f"{snap.capacity_bytes / 1e9:.0f} GB")
        if snap.device_type:
            parts.append(snap.device_type)
        if snap.transport and snap.transport.upper() != (snap.device_type or "").upper():
            parts.append(snap.transport)
        if snap.temperature_c is not None:
            parts.append(f"{snap.temperature_c:.0f}°C")
        fresh = self._device_freshness(snap)
        if fresh:
            parts.append(fresh)
        self._disk_selector.set_status(
            "  ·  ".join(parts), _health_label(snap.health_status),
            _HEALTH_ROLES.get(snap.health_status, "muted"))

    def _device_freshness(self, snap: DeviceSnapshot) -> str:
        interval = self._app_cfg.interval_seconds if self._app_cfg else 300
        age = age_seconds(snap.last_updated_ts)
        if age is None:
            return _("нет данных")
        if is_stale(snap.last_updated_ts, interval):
            return _("⚠ данные устарели ({t})").format(t=fmt_age(age))
        return _("обновлено {t}").format(t=fmt_age(age))

    def _on_selector_device_changed(self, path: str) -> None:
        """DiskSelector → выбор строки в скрытом _disk_list (общий поток)."""
        if path == self._current_device:
            self._update_selector_status()
            return
        self._select_device_in_sidebar(path)

    def _on_nav_changed(self, idx: int) -> None:
        self._ensure_view(idx)
        if idx == SEC_SUMMARY:
            self._hide_disk_details()
        elif idx == SEC_RECOVERY:
            self._hide_recovery_child()
        self._stack.setCurrentIndex(idx)
        self._disk_selector.setVisible(idx in _DISK_CONTEXT_SECTIONS)
        if idx == SEC_SETTINGS:
            self._set_settings_header()
        elif idx == SEC_HELP:
            self._set_help_header()
        elif idx == SEC_HISTORY:
            self._set_history_header()
        elif self._current_device:
            self._update_device_header(self._store.device(self._current_device))
        else:
            self._update_device_header(None)
        if self._current_device:
            self._notify_view_device(idx, self._current_device)

    def _on_refresh_clicked(self) -> None:
        self._status_bar.showMessage(_("Обновление списка дисков…"), 4000)
        if self._monitor is not None and self._monitor.isRunning():
            # Wake the monitor's interruptible sleep — it repolls all
            # devices now instead of waiting for the next interval.
            self._monitor.request_refresh()

    def _details_visible(self) -> bool:
        """Слот «Сводки» сейчас занят «Подробностями диска»."""
        d = self._details_view
        return d is not None and self._stack.currentWidget() is d

    def _in_disk_context(self) -> bool:
        """Текущий экран работает с выбранным диском.

        «Подробности» живут в слоте сводки — это диск-контекст, хотя
        SEC_SUMMARY в _DISK_CONTEXT_SECTIONS не входит."""
        if self._stack.currentIndex() in _DISK_CONTEXT_SECTIONS:
            return True
        if self._stack.currentIndex() != SEC_SUMMARY:
            return False
        fcv = self._full_check_view
        if fcv is not None and self._stack.currentWidget() is fcv:
            return True
        return self._details_visible()

    def _set_summary_header(self) -> None:
        """Заголовок раздела «Сводка» — про все диски сразу, без бейджа
        здоровья (статусы каждого диска — в карточках)."""
        self._device_header.setVisible(True)
        snaps = self._store.all_devices()
        n = len(snaps)
        self._header_model.setText(_("Сводка"))
        if n:
            from ui.views.summary_view import _ru_plural
            self._header_detail.setText("{n} {f}".format(
                n=n, f=_ru_plural(n, _("диск"), _("диска"), _("дисков"))))
        else:
            self._header_detail.setText(_("Нет подключённых дисков"))
        self._header_freshness.setText("")
        # Бейдж справа не показываем: заголовок и статус-строка уже говорят,
        # что это сводка и сколько дисков.
        self._header_health.setText("")
        self._header_health.setStyleSheet(themed(
            "font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        ))

    def _update_device_header(self, snap: Optional[DeviceSnapshot]) -> None:
        # В диск-контексте шапка не нужна: модель видна в селекторе,
        # остальные данные — в строке рядом с ним.
        self._device_header.setVisible(not self._in_disk_context())
        if (self._nav_list.currentRow() == SEC_SUMMARY
                and not self._details_visible()):
            self._set_summary_header()
            return
        # Секционные разделы (не диск-контекст): шапка раздела, а не диска.
        # Роутинг здесь — иначе обновления монитора перезаписали бы её.
        if self._stack.currentIndex() == SEC_HISTORY:
            self._set_history_header()
            return
        if self._stack.currentIndex() == SEC_SETTINGS:
            self._set_settings_header()
            return
        if self._stack.currentIndex() == SEC_HELP:
            self._set_help_header()
            return
        if snap is None:
            self._header_model.setText(_("Выберите диск"))
            self._header_detail.setText("")
            self._header_freshness.setText("")
            self._header_health.setText("")
            self._header_health.setStyleSheet(themed(
                "font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
            ))
            return

        self._header_model.setText(snap.model or snap.path)
        parts = []
        if snap.serial:
            parts.append(f"S/N: {snap.serial}")
        if snap.capacity_bytes:
            gb = snap.capacity_bytes / 1e9
            parts.append(f"{gb:.0f} GB")
        if snap.device_type:
            parts.append(snap.device_type)
        if snap.transport and snap.transport.upper() != (snap.device_type or "").upper():
            parts.append(snap.transport)
        if snap.temperature_c is not None:
            parts.append(f"{snap.temperature_c:.0f}°C")
        self._header_detail.setText("  ·  ".join(parts))
        self._update_freshness_lbl()

        color = semantic(_HEALTH_ROLES.get(snap.health_status, "muted"))
        health_label = _health_label(snap.health_status)
        self._header_health.setText(f"  {health_label}  ")
        self._header_health.setStyleSheet(themed(
            f"font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
            f"background: {color}; color: white;"
        ))

    def _update_freshness_lbl(self) -> None:
        """Permanent status-bar indicator: monitoring state + data age."""
        parts = []
        mon = self._monitor
        if mon is not None and hasattr(mon, "isRunning") and not mon.isRunning():
            parts.append(_("⚠ Мониторинг не запущен"))
        snap = self._store.device(self._current_device) if self._current_device else None
        dev_fresh = ""
        if snap is not None:
            dev_fresh = self._device_freshness(snap)
            parts.append(dev_fresh)
        # Header freshness only applies to disk-context sections; in
        # Settings/Help/Summary it must stay cleared even as the timer fires.
        in_disk_section = self._in_disk_context()
        self._header_freshness.setText(dev_fresh if in_disk_section else "")
        self._freshness_lbl.setText("  ·  ".join(parts))
        # Свежесть живёт и в строке селектора — обновить её периодически.
        if in_disk_section:
            self._update_selector_status()

    # ------------------------------------------------------------------
    # Accessibility & keyboard (10.8)
    # ------------------------------------------------------------------
    def _setup_accessibility(self) -> None:
        """Accessible names/descriptions for screen readers."""
        self._nav_list.setAccessibleName(_("Список разделов"))
        self._nav_list.setAccessibleDescription(
            _("Навигация по разделам приложения — стрелки вверх/вниз, Enter для выбора.")
        )
        self._disk_list.setAccessibleName(_("Список дисков"))
        self._disk_list.setAccessibleDescription(
            _("Подключённые диски с текущим статусом здоровья.")
        )
        self._apply_accessible_names(self)
        self._header_health.setAccessibleName(_("Статус здоровья диска"))
        self._header_model.setAccessibleName(_("Выбранный диск"))

    @staticmethod
    def _apply_accessible_names(root: QWidget) -> None:
        """Give unnamed icon-only buttons and combos under *root* an
        accessibleName — buttons that already show text are named by Qt
        automatically (and stay correct when the text changes)."""
        for btn in root.findChildren(QPushButton):
            if not btn.accessibleName() and not btn.text().strip():
                name = (btn.toolTip() or _("Кнопка")).replace("&", "").strip()
                btn.setAccessibleName(name)
        for combo in root.findChildren(QComboBox):
            if not combo.accessibleName():
                combo.setAccessibleName(
                    (combo.toolTip() or _("Выпадающий список"))
                    .replace("&", "").strip()
                )

    def _setup_shortcuts(self) -> None:
        """F5 — обновить диски, Ctrl+, — настройки, F1 — помощь."""
        sc_refresh = QShortcut(QKeySequence("F5"), self)
        sc_refresh.setAutoRepeat(False)
        sc_refresh.activated.connect(self._on_refresh_clicked)
        sc_refresh.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_settings = QShortcut(QKeySequence("Ctrl+,"), self)
        sc_settings.activated.connect(
            lambda: self.navigate_to_section(SEC_SETTINGS))
        sc_settings.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_help = QShortcut(QKeySequence("F1"), self)
        sc_help.activated.connect(lambda: self.navigate_to_section(SEC_HELP))
        sc_help.setContext(Qt.ShortcutContext.WindowShortcut)

    def _set_settings_header(self) -> None:
        self._device_header.setVisible(True)
        """Show section-scoped header for Settings (not tied to selected disk)."""
        self._header_model.setText(_("Настройки DiskManager"))
        self._header_detail.setText(_("Глобальные параметры приложения"))
        self._header_freshness.setText("")
        # Плашка справа не нужна: заголовок уже говорит, что это настройки.
        self._header_health.setText("")
        self._header_health.setStyleSheet(themed(
            "font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        ))

    def _set_history_header(self) -> None:
        """Section-scoped header for History (all disks, not tied to selected)."""
        self._device_header.setVisible(True)
        self._header_model.setText(_("История проверок"))
        self._header_detail.setText(_("Проверки и действия по всем дискам"))
        self._header_freshness.setText("")
        self._header_health.setText("")
        self._header_health.setStyleSheet(themed(
            "font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        ))

    def _set_help_header(self) -> None:
        self._device_header.setVisible(True)
        """Show section-scoped header for Help (not tied to selected disk)."""
        self._header_model.setText(_("Справка DiskManager"))
        self._header_freshness.setText("")
        self._header_detail.setText(_("Руководство, подсказки и описание разделов"))
        # Плашка «ПОМОЩЬ» выглядела кнопкой и дублировала заголовок — убрана.
        self._header_health.setText("")
        self._header_health.setStyleSheet(themed(
            "font-size: 13px; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        ))

    # ------------------------------------------------------------------
    # Public API (called from tray / main.py)
    # ------------------------------------------------------------------

    def _on_diagnostics_action(self, action: str, device_path: str) -> None:
        """Verdict card CTA (U13): check now / backup / what-to-do."""
        if action == "full_check":
            self.open_full_check(device_path or None)
        elif action == "backup":
            self.navigate_to_safe_copy(device_path or None)
        elif action == "check":
            self.navigate_to_repair(device_path or None)
        elif action == "help":
            self.navigate_to_section(SEC_HELP)

    def _on_summary_action(self, device_path: str, action_key: str) -> None:
        """CTA карточки «Сводки» (W2.1) → навигация по разделам.

        action_key — GuidedAction.action из core/guided_decision.py.
        """
        if action_key == "start_monitor":
            mon = self._monitor
            if mon is not None:
                if mon.isRunning():
                    mon.request_refresh()
                elif hasattr(mon, "start_monitoring"):
                    mon.start_monitoring()
            return
        if action_key in ("backup_now", "prepare_replacement", "act_now"):
            # TODO(W3.x): мастер копирования — пока раздел «Восстановление данных».
            self.navigate_to_safe_copy(device_path or None)
        elif action_key == "hw_investigate":
            # W3.3: карточка ControllerFault открывает мастер перезапуска.
            self._open_reset_wizard(device_path)
        else:
            # "monitor" / "monitor_closely" / "check_now" (вторичная кнопка
            # карточки при CTA «резервная копия») — «Проверить сейчас» →
            # экран полной проверки в слоте «Сводки» (F10).
            self.open_full_check(device_path or None)

    def _open_reset_wizard(self, device_path: Optional[str]) -> None:
        """Мастер перезапуска подключения (W3.3) для карточки ControllerFault."""
        if not device_path:
            self.navigate_to_repair(None)
            return
        import core.device_capabilities as device_capabilities
        from ui.wizards.reset_wizard import ResetWizard
        snap = self._store.device(device_path)
        try:
            caps = device_capabilities.detect(
                device_path, (snap.device_type or "") if snap else "")
            kind, via_usb = caps.kind, caps.via_usb
        except Exception as exc:  # sysfs недоступен и т.п.
            logger.warning("device_capabilities.detect failed: %s", exc)
            kind, via_usb = "unknown", False
        model = (snap.model or "") if snap else ""
        manual_required = bool(
            getattr(self._app_cfg, "manual_mode_only", True))
        wiz = ResetWizard(
            device_path, kind=kind, via_usb=via_usb, model=model,
            op_mode_mgr=self._op_mode_mgr, manual_required=manual_required,
            recovery_active=lambda: (
                self._recovery_active, self._recovery_active_epoch),
            parent=self,
        )
        # open(), не exec(): не блокирует цикл событий (и тесты offscreen).
        self._reset_wizard = wiz
        wiz.open()

    def navigate_to_safe_copy(self, device_path: Optional[str] = None) -> None:
        """Open the Safe Copy view, optionally pre-selecting a device."""
        if device_path:
            self._select_device_in_sidebar(device_path)
        self._nav_list.setCurrentRow(SEC_RECOVERY)
        self._on_recovery_action(device_path or self._current_device or "",
                                 "safe_copy")
        self.show()
        self.raise_()
        self.activateWindow()

    def navigate_to_section(self, section_idx: int) -> None:
        """Switch to a section by index."""
        if 0 <= section_idx < self._nav_list.count():
            self._nav_list.setCurrentRow(section_idx)
        self.show()
        self.raise_()
        self.activateWindow()

    def navigate_to_repair(self, device_path: Optional[str] = None) -> None:
        """Open the Repair view, optionally pre-selecting a device."""
        if device_path:
            self._select_device_in_sidebar(device_path)
        self._nav_list.setCurrentRow(SEC_DIAGNOSTICS)
        self.show()
        self.raise_()
        self.activateWindow()

    def navigate_to_history(self, check_id: Optional[int] = None,
                            device: Optional[str] = None) -> None:
        """Открыть раздел «История проверок» (R7).

        ``check_id`` — выделить и показать эту запись; ``device`` —
        предвыбрать фильтр диска по серийнику.
        """
        self._nav_list.setCurrentRow(SEC_HISTORY)
        view = self._stack.widget(SEC_HISTORY)
        if view is not None and hasattr(view, "select_check"):
            try:
                view.refresh()
            except Exception:
                logger.exception("check history refresh failed")
            if device:
                serial = ""
                if self._history_store is not None:
                    try:
                        serial = self._history_store.serial_for(device)
                    except Exception as _exc:
                        logger.debug("navigate_to_history: %s", _exc)
                if not serial:
                    snap = self._store.device(device)
                    serial = getattr(snap, "serial", "") or ""
                if serial:
                    view.set_filter(serial=serial)
            if check_id is not None:
                view.select_check(check_id)
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_history_repeat(self, device: str, kind: str) -> None:
        """«Повторить» из истории — маршрут по repeat_target вида (R7)."""
        try:
            from core.check_kinds import kind_info
            target = kind_info(str(kind or "")).repeat_target
        except Exception:
            target = ""
        if target == "full_check":
            self.open_full_check(device or None)
        elif target == "diagnostics":
            self.navigate_to_repair(device or None)
        elif target == "benchmark":
            if device:
                self._select_device_in_sidebar(device)
            self.navigate_to_section(SEC_BENCHMARK)
        elif target == "recovery":
            if device:
                self._select_device_in_sidebar(device)
            self._nav_list.setCurrentRow(SEC_RECOVERY)
            self._on_recovery_action(
                device or self._current_device or "",
                "fsck" if kind in ("fs_repair", "fs_check")
                else "safe_copy")
        elif target == "maintenance":
            self.navigate_to_maintenance(device or None)
        else:
            self.navigate_to_repair(device or None)

    def navigate_to_maintenance(self, device_path: Optional[str] = None) -> None:
        """Open the Maintenance view, optionally pre-selecting a device."""
        if device_path:
            self._select_device_in_sidebar(device_path)
        self._nav_list.setCurrentRow(SEC_MAINTENANCE)
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_disk_details(self, device_path: str) -> None:
        """Открыть «Подробности диска» (W2.2) в слоте раздела «Сводка».

        SummaryView не удаляется — виджет временно заменяется в стеке,
        «← Сводка» возвращает карточки.
        """
        if self._details_view is None:
            from ui.views.disk_details_view import DiskDetailsView
            self._details_view = DiskDetailsView(
                self._store,
                app_cfg=self._app_cfg,
                history_store=self._history_store,
            )
            self._details_view.back_requested.connect(self._hide_disk_details)
            # Контракт (action, device) — как у DiagnosticsView.
            self._details_view.action_requested.connect(self._on_diagnostics_action)
            self._details_view.diag_action_requested.connect(
                self._on_diagnostics_action
            )
            self._details_view.deep_recovery_requested.connect(
                self.navigate_to_repair
            )
        # Сначала синхронизируем навигацию: _on_nav_changed(SEC_SUMMARY)
        # создаст SummaryView и поднимет слот до подмены виджета.
        self._nav_list.setCurrentRow(SEC_SUMMARY)
        self._details_view.set_device(device_path)
        self._select_device_in_sidebar(device_path)
        if self._stack.indexOf(self._details_view) == -1:
            summary = self._stack.widget(SEC_SUMMARY)
            self._stack.insertWidget(SEC_SUMMARY, self._details_view)
            if summary is not None:
                self._stack.removeWidget(summary)
        self._apply_accessible_names(self._details_view)
        self._stack.setCurrentIndex(SEC_SUMMARY)
        # «Подробности» — диск-контекст в слоте сводки: селектор и
        # дисковый заголовок здесь уместны.
        self._disk_selector.setVisible(True)
        self._update_device_header(self._store.device(device_path))

    def _hide_disk_details(self) -> None:
        """Вернуть SummaryView в слот «Сводка», если там «Подробности»."""
        details = self._details_view
        if details is None or self._stack.indexOf(details) == -1:
            return
        summary = self._views.get(SEC_SUMMARY)
        self._stack.removeWidget(details)
        if summary is not None:
            self._stack.insertWidget(SEC_SUMMARY, summary)
            # После removeWidget QStackedWidget выбирает соседний экран —
            # вернуть текущим именно сводку.
            self._stack.setCurrentWidget(summary)
        # Сводка — не диск-контекст: селектор прячем, заголовок — раздела.
        self._disk_selector.setVisible(False)
        self._set_summary_header()

    # ------------------------------------------------------------------
    # Полная проверка (F10): слот «Сводки», раннер принадлежит окну
    # ------------------------------------------------------------------

    def _full_check_busy_device(self) -> Optional[str]:
        """Диск живого прогона полной проверки или None."""
        runner = self.full_check_runner
        if runner is None:
            return None
        try:
            from core.full_check import RunState
            if runner.state in (RunState.RUNNING, RunState.PAUSING,
                                RunState.PAUSED):
                return getattr(runner.ctx, "device", None) or None
        except Exception:
            return None
        return None

    def open_full_check(self, device_path: Optional[str] = None) -> None:
        """Открыть экран полной проверки в слоте «Сводки» (F10).

        Пока идёт проверка другого диска — предупреждение и экран
        текущего прогона; новый на чужом диске не начинается.
        """
        busy = self._full_check_busy_device()
        if busy and device_path and busy != device_path:
            _warn_q(
                self, _("Проверка уже идёт"),
                _("Сейчас проверяется {dev}. Дождитесь окончания "
                  "или остановите проверку.").format(dev=busy))
            device_path = busy
        elif busy and not device_path:
            device_path = busy

        if self._full_check_view is None:
            from ui.views.full_check_view import FullCheckView
            view = FullCheckView(
                self._store,
                history_store=self._history_store,
                app_cfg=self._app_cfg,
                runner_host=self,
                helper_path=self._helper_path,
                op_mode_mgr=self._op_mode_mgr,
            )
            view.back_requested.connect(self._hide_full_check)
            view.safe_copy_requested.connect(self.navigate_to_safe_copy)
            view.report_requested.connect(
                lambda cid, dev: self.navigate_to_history(
                    check_id=cid, device=dev or None))
            view.history_requested.connect(
                lambda dev: self.navigate_to_history(device=dev or None))
            self._full_check_view = view
        view = self._full_check_view

        # Синхронизируем навигацию до подмены виджета (как в
        # _show_disk_details): _on_nav_changed создаст SummaryView.
        self._nav_list.setCurrentRow(SEC_SUMMARY)
        if device_path:
            view.set_device(device_path)
            self._select_device_in_sidebar(device_path)
        if self._stack.indexOf(view) == -1:
            summary = self._stack.widget(SEC_SUMMARY)
            self._stack.insertWidget(SEC_SUMMARY, view)
            if summary is not None:
                self._stack.removeWidget(summary)
        self._apply_accessible_names(view)
        self._stack.setCurrentIndex(SEC_SUMMARY)
        self._disk_selector.setVisible(True)
        if device_path:
            self._update_device_header(self._store.device(device_path))

    def _hide_full_check(self) -> None:
        """«← Назад» с экрана полной проверки — вернуть SummaryView."""
        view = self._full_check_view
        if view is None or self._stack.indexOf(view) == -1:
            return
        summary = self._views.get(SEC_SUMMARY)
        self._stack.removeWidget(view)
        if summary is not None:
            self._stack.insertWidget(SEC_SUMMARY, summary)
            self._stack.setCurrentWidget(summary)
        self._disk_selector.setVisible(False)
        self._set_summary_header()

    # ------------------------------------------------------------------
    # Recovery hub → дочерние экраны (W3.4 wiring)
    # ------------------------------------------------------------------

    def _on_recovery_action(self, device_path: str, action_key: str) -> None:
        """Плитка хаба восстановления: подменить слот раздела дочерним view."""
        if action_key == "safe_copy":
            view = self._ensure_safe_copy_view()
        elif action_key in ("photorec", "testdisk", "fsck"):
            view = self._ensure_fs_repair_view()
        else:
            logger.warning("Unknown recovery action: %r", action_key)
            return
        if device_path:
            self._select_device_in_sidebar(device_path)
            try:
                view.set_device(device_path)
            except Exception as exc:
                logger.warning("recovery child set_device failed: %s", exc)
        self._show_recovery_child(view)

    def _ensure_safe_copy_view(self) -> QWidget:
        if self._safe_copy_view is None:
            from ui.views.safe_copy_view import SafeCopyView
            view = SafeCopyView(
                self._store,
                op_mode_mgr=self._op_mode_mgr,
                helper_path=self._helper_path,
                app_cfg=self._app_cfg,
                expert_gate=self._expert_gate,
            )
            view.recovery_active_changed.connect(self.recovery_active_changed)
            view.op_mode_changed.connect(self._on_view_op_mode_changed)
            self._apply_accessible_names(view)
            self._safe_copy_view = view
        return self._safe_copy_view

    def _ensure_fs_repair_view(self) -> QWidget:
        if self._fs_repair_view is None:
            from ui.views.fs_repair_view import FSRepairView
            view = FSRepairView(
                self._store,
                op_mode_mgr=self._op_mode_mgr,
                helper_path=self._helper_path,
            )
            self._apply_accessible_names(view)
            self._fs_repair_view = view
        return self._fs_repair_view

    def _show_recovery_child(self, view: QWidget) -> None:
        """Показать дочерний экран в слоте «Восстановление данных» с кнопкой «← назад»."""
        if self._recovery_child is not None:
            self._hide_recovery_child()
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(12, 10, 12, 0)
        layout.setSpacing(8)
        header = QHBoxLayout()
        btn_back = QPushButton(_("← Восстановление данных"))
        btn_back.setAccessibleName(_("Назад к восстановлению данных"))
        btn_back.setStyleSheet(secondary_button_qss())
        btn_back.clicked.connect(self._hide_recovery_child)
        header.addWidget(btn_back)
        header.addStretch(1)
        layout.addLayout(header)
        layout.addWidget(view)
        # addWidget не снимает скрытость: после _hide_recovery_child
        # (child.hide()) повторно встроенный view оставался невидимым —
        # пустая страница с одной кнопкой «назад».
        view.show()
        hub = self._views.get(SEC_RECOVERY)
        self._stack.insertWidget(SEC_RECOVERY, host)
        if hub is not None:
            self._stack.removeWidget(hub)
        self._recovery_child = host
        self._recovery_child_view = view
        self._stack.setCurrentIndex(SEC_RECOVERY)

    def _hide_recovery_child(self) -> None:
        """Вернуть hub в слот «Восстановление данных», если там дочерний экран."""
        host = self._recovery_child
        if host is None or self._stack.indexOf(host) == -1:
            self._recovery_child = None
            self._recovery_child_view = None
            return
        hub = self._views.get(SEC_RECOVERY)
        self._stack.removeWidget(host)
        if hub is not None:
            self._stack.insertWidget(SEC_RECOVERY, hub)
            self._stack.setCurrentWidget(hub)
        # Кэшированные дочерние view переживают host: иначе deleteLater
        # удалил бы, например, SafeCopyView с идущей сессией копирования.
        for child in (self._safe_copy_view, self._fs_repair_view):
            if child is not None and child.parent() is host:
                child.setParent(None)
                child.hide()
        host.deleteLater()
        self._recovery_child = None
        self._recovery_child_view = None

    def _select_device_in_sidebar(self, path: str) -> None:
        for i in range(self._disk_list.count()):
            if self._disk_list.item(i).data(Qt.ItemDataRole.UserRole) == path:
                self._disk_list.setCurrentRow(i)
                return

    def closeEvent(self, event) -> None:
        """If minimize_to_tray is enabled, hide instead of closing.

        F10/6.9: при работающей полной проверке — сначала вопрос
        «свернуть в трей / остановить и выйти / отмена».
        """
        busy = self._full_check_to_stop()
        if busy:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(_("Идёт проверка диска"))
            box.setText(_("Идёт проверка диска {dev}. Что сделать?")
                        .format(dev=busy))
            btn_tray = None
            tray = self._tray_icon
            if tray is not None and tray.isVisible():
                btn_tray = box.addButton(
                    _("Свернуть в трей и продолжить"),
                    QMessageBox.ButtonRole.AcceptRole)
            btn_stop = box.addButton(
                _("Остановить и выйти"),
                QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton(
                _("Отмена"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)
            box.exec()
            clicked = box.clickedButton()
            if btn_tray is not None and clicked is btn_tray:
                event.ignore()
                self.hide()
                return
            if clicked is btn_stop:
                self.stop_full_check()
                super().closeEvent(event)
                QCoreApplication.quit()
                return
            event.ignore()
            return
        # Крестик — диалог выхода (тот же, что у «Выход» в трей-меню).
        # «Свернуть в трей» предлагаем, когда опция включена и трей жив.
        warning = self.exit_warning()
        from ui.widgets.message_box import confirm_exit
        choice = confirm_exit(
            self,
            offer_tray=self._minimize_to_tray_enabled(),
            warning=warning)
        if choice == "tray":
            event.ignore()
            self.hide()
        elif choice == "quit":
            super().closeEvent(event)
            QCoreApplication.quit()
        else:
            event.ignore()

    def _full_check_to_stop(self) -> Optional[str]:
        """Диск полной проверки, которую выход прервёт; None — нечего."""
        busy = self._full_check_busy_device()
        if busy:
            from core.full_check import RunState
            runner = self.full_check_runner
            if (runner.state == RunState.PAUSED
                    and getattr(runner.ctx, "serial", "")):
                return None     # на паузе: место сохранено, продолжат потом (6.7)
        return busy

    def stop_full_check(self) -> None:
        """Остановить полную проверку перед выходом из программы."""
        if not self._full_check_to_stop():
            return
        try:
            self.full_check_runner.stop()
        except Exception:
            logger.exception("full_check stop on exit failed")
        # abort самотеста идёт в CallWorker-потоке — дать ему
        # уйти до выхода, иначе тест останется крутиться на диске.
        fcv = self._full_check_view
        if fcv is not None:
            try:
                fcv.wait_for_workers(1500)
            except Exception as _exc:
                logger.debug("stop_full_check: %s", _exc)

    def exit_warning(self) -> str:
        """Что прервётся при выходе; "" — ничего."""
        ops = self._active_operations()
        if self._full_check_to_stop():
            from core.check_kinds import kind_title
            ops.insert(0, kind_title("full_check"))
        if not ops:
            return ""
        return _("Идут операции: {ops} — при выходе они "
                 "будут прерваны.").format(ops=", ".join(ops))

    def _active_operations(self) -> list:
        """Идущие фоновые операции кроме полной проверки (у неё свой
        диалог выше) — для предупреждения в диалоге выхода."""
        ops = []
        try:
            bench = self._views.get(SEC_BENCHMARK)
            worker = getattr(bench, "_worker", None)
            if worker is not None and worker.isRunning():
                ops.append(_("тест скорости"))
        except Exception as _exc:
            logger.debug("_active_operations benchmark: %s", _exc)
        try:
            if self._recovery_active:
                ops.append(_("восстановление данных"))
        except Exception as _exc:
            logger.debug("_active_operations recovery: %s", _exc)
        try:
            fsr = self._fs_repair_view
            worker = getattr(fsr, "_worker", None)
            if worker is not None and worker.isRunning():
                ops.append(_("ремонт файловой системы"))
        except Exception as _exc:
            logger.debug("_active_operations fs_repair: %s", _exc)
        return ops

    def changeEvent(self, event) -> None:
        """Сворачивание окна → в трей (при включённой minimize_to_tray)."""
        if (event.type() == QEvent.Type.WindowStateChange
                and self.isMinimized()
                and self._minimize_to_tray_enabled()):
            # hide() отложен: внутри WindowStateChange на части WM окно
            # остаётся «призраком» на панели задач.
            QTimer.singleShot(0, self._hide_to_tray)
        super().changeEvent(event)

    def _minimize_to_tray_enabled(self) -> bool:
        if self._app_cfg is None:
            return False
        try:
            if not self._app_cfg.minimize_to_tray:
                return False
        except Exception as _exc:
            logger.debug("minimize_to_tray: %s", _exc)
            return False
        tray = self._tray_icon
        return tray is not None and tray.isVisible()

    def _hide_to_tray(self) -> None:
        if not self.isMinimized():
            return          # пользователь успел развернуть до таймера
        self.hide()
        # Сбрасываем флаг свёрнутости, иначе вызов show() из трея
        # вернёт окно на панель задач, а не на экран.
        self.setWindowState(
            self.windowState() & ~Qt.WindowState.WindowMinimized)


# ---------------------------------------------------------------------------
# Internal placeholder / error widgets
# ---------------------------------------------------------------------------

class _PlaceholderView(QWidget):
    def __init__(self, section_name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(f"{section_name}\n\n{_('Загрузка...')}")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(themed("color: #95a5a6; font-size: 14px;"))
        layout.addWidget(lbl)


class _ErrorView(QWidget):
    def __init__(self, message: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(message)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(themed("color: #e74c3c; font-size: 13px;"))
        layout.addWidget(lbl)
