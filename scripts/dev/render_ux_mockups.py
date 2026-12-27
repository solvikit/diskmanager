"""Render UX mockups (variants to approve before audit stage 10.2/10.3/10.6).

Static Qt widgets with fake data, no app logic. Fusion + Breeze-like palette
(the real Breeze style plugin is not in the venv, so this is an approximation).

    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/render_ux_mockups.py

Writes docs/archive/ux_audit_2026-12/mockups/*.png.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSize, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QFont, QIcon, QPalette  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QFormLayout, QFrame, QGridLayout,
    QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QRadioButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

OUT = Path(__file__).resolve().parents[2] / "docs" / "archive" / "ux_audit_2026-12" / "mockups"
W, H = 1100, 700

# Breeze semantic colours (positive / neutral / negative)
OK, WARN, BAD = "#27ae60", "#f67400", "#da4453"

LIGHT = dict(win="#eff0f1", base="#fcfcfc", text="#232629", btn="#fcfcfc", hl="#3daee9", mid="#bdc3c7")
DARK = dict(win="#2a2e32", base="#1b1e20", text="#fcfcfc", btn="#31363b", hl="#3daee9", mid="#4d4d4d")

SECTIONS = [
    ("drive-harddisk", "Состояние дисков"),
    ("system-search", "Проверка диска"),
    ("edit-copy", "Копирование данных"),
    ("speedometer", "Тест скорости"),
    ("preferences-system-power-management", "Обслуживание"),
    ("configure", "Настройки"),
    ("help-contents", "Справка"),
]


def palette(c):
    p = QPalette()
    for role, key in [
        (QPalette.ColorRole.Window, "win"), (QPalette.ColorRole.Base, "base"),
        (QPalette.ColorRole.AlternateBase, "win"), (QPalette.ColorRole.Button, "btn"),
        (QPalette.ColorRole.Highlight, "hl"), (QPalette.ColorRole.Mid, "mid"),
    ]:
        p.setColor(role, QColor(c[key]))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(role, QColor(c["text"]))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#fcfcfc"))
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor("#7f8c8d"))
    return p


def icon(*names):
    for n in names:
        ic = QIcon.fromTheme(n)
        if not ic.isNull():
            return ic
    return QIcon()


def label(text, size=10, bold=False, color=None, wrap=True):
    lb = QLabel(text)
    f = QFont("Noto Sans", size)
    f.setBold(bold)
    lb.setFont(f)
    lb.setWordWrap(wrap)
    if color:
        lb.setStyleSheet(f"color: {color};")
    return lb


def primary(text):
    # mockup only: real Breeze draws the default button in the accent colour itself
    b = QPushButton(text)
    b.setDefault(True)
    b.setStyleSheet("QPushButton{background:#3daee9;color:#fcfcfc;border:1px solid #2980b9;"
                    "border-radius:3px;padding:5px 14px;}")
    return b


def status(state, text):
    ic, col = {"ok": (("emblem-success", "dialog-ok"), OK),
               "warn": (("emblem-warning", "dialog-warning"), WARN),
               "bad": (("emblem-error", "dialog-error"), BAD)}[state]
    row = QHBoxLayout()
    pic = QLabel()
    pic.setPixmap(icon(*ic).pixmap(22, 22))
    row.addWidget(pic)
    row.addWidget(label(text, 11, True, col))
    row.addStretch()
    return row


def info_bar(text, button):
    """KMessageWidget-like bar: problem + the way out (U6)."""
    bar = QFrame()
    bar.setStyleSheet("QFrame{background:#d6ecf8;border:1px solid #3daee9;border-radius:4px;}"
                      "QLabel{border:none;background:transparent;color:#232629;}")
    row = QHBoxLayout(bar)
    pic = QLabel()
    pic.setPixmap(icon("dialog-information").pixmap(20, 20))
    row.addWidget(pic)
    row.addWidget(label(text, 10), 1)
    row.addWidget(QPushButton(button))
    return bar


def window(c, content, current=0, nav_items=SECTIONS):
    root = QWidget()
    root.setPalette(palette(c))
    root.setAutoFillBackground(True)
    root.resize(W, H)
    lay = QHBoxLayout(root)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    nav = QListWidget()
    nav.setFixedWidth(220)
    nav.setIconSize(QSize(22, 22))
    nav.setFrameShape(QFrame.Shape.NoFrame)
    nav.setFont(QFont("Noto Sans", 10))
    nav.setSpacing(2)
    for ic, text in nav_items:
        nav.addItem(QListWidgetItem(icon(ic, "folder") if ic else QIcon(), text))
    nav.setCurrentRow(current)
    lay.addWidget(nav)
    sep = QFrame()
    sep.setFrameShape(QFrame.Shape.VLine)
    lay.addWidget(sep)
    body = QWidget()
    bl = QVBoxLayout(body)
    bl.setContentsMargins(24, 18, 24, 18)
    bl.addWidget(content)
    lay.addWidget(body, 1)
    return root


def page(title, subtitle=None):
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.addWidget(label(title, 15, True))
    if subtitle:
        v.addWidget(label(subtitle, 9, color="#7f8c8d"))
    v.addSpacing(8)
    return w, v


DISKS = [
    ("drive-harddisk-solidstate", "Samsung SSD 870 EVO", "500 ГБ · SSD · системный диск",
     "ok", "Всё хорошо", "Проверен 2 минуты назад. Температура 34 °C.", "Проверить сейчас", False),
    ("drive-harddisk", "WD Blue 1 ТБ", "1 ТБ · жёсткий диск · «Архив»",
     "warn", "Нужно внимание", "Появились 8 повреждённых участков, которые диск заменил резервными. "
     "Пока данные целы, но лучше сделать копию.", "Сделать резервную копию", False),
    ("drive-removable-media-usb", "Seagate Expansion 2 ТБ", "2 ТБ · USB · «Фото»",
     "bad", "Диск может отказать", "Диск не смог прочитать часть данных. Скопируйте важные файлы сейчас.",
     "Скопировать данные", True),
]


def disk_card(d, compact=False):
    ic, name, sub, st, verdict, reason, action, urgent = d
    card = QFrame()
    card.setFrameShape(QFrame.Shape.StyledPanel)
    card.setAutoFillBackground(True)
    card.setBackgroundRole(QPalette.ColorRole.Base)
    v = QVBoxLayout(card)
    v.setContentsMargins(16, 14, 16, 14)
    head = QHBoxLayout()
    pic = QLabel()
    pic.setPixmap(icon(ic, "drive-harddisk").pixmap(40, 40))
    head.addWidget(pic)
    t = QVBoxLayout()
    t.addWidget(label(name, 11, True))
    t.addWidget(label(sub, 9, color="#7f8c8d"))
    head.addLayout(t, 1)
    v.addLayout(head)
    v.addSpacing(6)
    v.addLayout(status(st, verdict))
    v.addWidget(label(reason, 10))
    v.addStretch()
    row = QHBoxLayout()
    row.addWidget(primary(action) if urgent or st != "ok" else QPushButton(action))
    row.addStretch()
    more = QPushButton("Подробности")
    more.setFlat(True)
    row.addWidget(more)
    v.addLayout(row)
    return card


def home_cards(c):
    w, v = page("Состояние дисков", "Обновлено 2 минуты назад · наблюдение за дисками работает")
    grid = QGridLayout()
    grid.setSpacing(14)
    for i, d in enumerate(DISKS):
        grid.addWidget(disk_card(d), i // 2, i % 2)
    v.addLayout(grid)
    v.addStretch()
    return window(c, w)


def home_verdict(c):
    disks = [(d[0], f"{d[1]}") for d in DISKS]
    nav = [(i, t) for i, t in disks] + [("", "")] + SECTIONS[1:]
    w, v = page("WD Blue 1 ТБ", "1 ТБ · жёсткий диск · «Архив» · обновлено 2 минуты назад")
    box = QFrame()
    box.setFrameShape(QFrame.Shape.StyledPanel)
    box.setAutoFillBackground(True)
    box.setBackgroundRole(QPalette.ColorRole.Base)
    bv = QVBoxLayout(box)
    bv.setContentsMargins(18, 16, 18, 16)
    bv.addLayout(status("warn", "Нужно внимание"))
    bv.addWidget(label(DISKS[1][5], 11))
    r = QHBoxLayout()
    r.addWidget(primary("Сделать резервную копию"))
    r.addWidget(QPushButton("Что это значит?"))
    r.addStretch()
    bv.addLayout(r)
    v.addWidget(box)
    v.addSpacing(10)
    tiles = QHBoxLayout()
    for k, val in [("Температура", "38 °C"), ("Проработал", "3 года 2 мес."), ("Повреждённые участки", "8, растёт")]:
        g = QGroupBox(k)
        gl = QVBoxLayout(g)
        gl.addWidget(label(val, 13, True))
        tiles.addWidget(g)
    v.addLayout(tiles)
    v.addSpacing(10)
    for t in ("▸  Подробно: таблица SMART", "▸  Графики температуры и ошибок", "▸  Прогноз на 30 дней"):
        b = QToolButton()
        b.setText(t)
        b.setAutoRaise(True)
        b.setFont(QFont("Noto Sans", 10))
        v.addWidget(b)
    v.addStretch()
    win = window(c, w, current=1, nav_items=nav)
    nav_w = win.findChild(QListWidget)
    nav_w.item(3).setFlags(Qt.ItemFlag.NoItemFlags)  # separator row
    for row, st in enumerate(("ok", "warn", "bad")):
        nav_w.item(row).setForeground(QColor({"ok": c["text"], "warn": WARN, "bad": BAD}[st]))
    return win


def home_crystal(c):
    """Variant: one screen, disks as status buttons on top (CrystalDiskInfo-like)."""
    root = QWidget()
    root.setPalette(palette(c))
    root.setAutoFillBackground(True)
    root.resize(W, H)
    v = QVBoxLayout(root)
    v.setContentsMargins(16, 10, 16, 14)
    menu = QHBoxLayout()
    for t in ("Файл", "Проверка", "Копирование", "Сервис", "Справка"):
        menu.addWidget(label(t, 10, wrap=False))
        menu.addSpacing(14)
    menu.addStretch()
    v.addLayout(menu)
    strip = QHBoxLayout()
    for d, sel in zip(DISKS, (False, True, False)):
        col = {"ok": OK, "warn": WARN, "bad": BAD}[d[3]]
        b = QToolButton()
        b.setText(f"{d[4]}\n{d[1]}")
        b.setIcon(icon(d[0], "drive-harddisk"))
        b.setIconSize(QSize(28, 28))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setCheckable(True)
        b.setChecked(sel)
        b.setStyleSheet(f"QToolButton{{border:2px solid {col if sel else c['mid']};border-radius:4px;"
                        f"padding:4px 10px;color:{col};font-weight:bold;}}")
        strip.addWidget(b)
    strip.addStretch()
    v.addLayout(strip)
    v.addSpacing(8)
    top = QHBoxLayout()
    badge = QFrame()
    badge.setFixedSize(220, 150)
    badge.setStyleSheet(f"QFrame{{background:{WARN};border-radius:6px;}} QLabel{{color:#fcfcfc;}}")
    bl = QVBoxLayout(badge)
    bl.addWidget(label("Состояние", 10), alignment=Qt.AlignmentFlag.AlignHCenter)
    bl.addWidget(label("Нужно\nвнимание", 18, True), alignment=Qt.AlignmentFlag.AlignHCenter)
    bl.addWidget(label("38 °C", 12, True), alignment=Qt.AlignmentFlag.AlignHCenter)
    top.addWidget(badge)
    top.addSpacing(12)
    facts = QFormLayout()
    for k, val in [("Диск:", "WD Blue 1 ТБ · жёсткий диск"), ("Подключение:", "SATA"),
                   ("Проработал:", "3 года 2 мес. (27 600 ч)"), ("Включений:", "1 842"),
                   ("Повреждённые участки:", "8, растёт"), ("Обновлено:", "2 минуты назад")]:
        facts.addRow(k, label(val, 10, True))
    top.addLayout(facts, 1)
    act = QVBoxLayout()
    act.addWidget(primary("Сделать резервную копию"))
    act.addWidget(QPushButton("Проверить сейчас"))
    act.addStretch()
    top.addLayout(act)
    v.addLayout(top)
    v.addSpacing(10)
    from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem, QTabBar
    tabs = QTabBar()
    for t in ("Показатели SMART", "Графики", "Прогноз", "Скорость", "Обслуживание"):
        tabs.addTab(t)
    v.addWidget(tabs)
    rows = [("ok", "Ошибки чтения", "0"), ("warn", "Заменённые участки", "8"),
            ("ok", "Время раскрутки", "в норме"), ("warn", "Ожидающие замены", "2"),
            ("ok", "Температура", "38 °C"), ("ok", "Ошибки кабеля", "0")]
    tbl = QTableWidget(len(rows), 3)
    tbl.setHorizontalHeaderLabels(["", "Показатель", "Значение"])
    tbl.verticalHeader().setVisible(False)
    tbl.setColumnWidth(0, 30)
    tbl.setColumnWidth(1, 420)
    tbl.horizontalHeader().setStretchLastSection(True)
    for i, (st, k, val) in enumerate(rows):
        it = QTableWidgetItem()
        it.setIcon(icon("emblem-success" if st == "ok" else "emblem-warning"))
        tbl.setItem(i, 0, it)
        tbl.setItem(i, 1, QTableWidgetItem(k))
        tbl.setItem(i, 2, QTableWidgetItem(val))
    v.addWidget(tbl, 1)
    return root


def home_security(c):
    """Variant: Windows Security-like summary + task tiles."""
    w, v = page("Защита данных на дисках")
    hero = QFrame()
    hero.setFrameShape(QFrame.Shape.StyledPanel)
    hero.setAutoFillBackground(True)
    hero.setBackgroundRole(QPalette.ColorRole.Base)
    hl = QHBoxLayout(hero)
    hl.setContentsMargins(20, 16, 20, 16)
    pic = QLabel()
    pic.setPixmap(icon("security-medium", "dialog-warning").pixmap(64, 64))
    hl.addWidget(pic)
    t = QVBoxLayout()
    t.addWidget(label("2 диска из 3 требуют действий", 14, True))
    t.addWidget(label("Seagate Expansion может отказать — скопируйте фото сейчас. "
                      "WD Blue: лучше сделать резервную копию.", 10))
    hl.addLayout(t, 1)
    hl.addWidget(primary("Скопировать данные"))
    v.addWidget(hero)
    v.addSpacing(12)
    v.addWidget(label("Диски", 11, True))
    disks = QHBoxLayout()
    for d in DISKS:
        f = QFrame()
        f.setFrameShape(QFrame.Shape.StyledPanel)
        fl = QHBoxLayout(f)
        p = QLabel()
        p.setPixmap(icon(d[0], "drive-harddisk").pixmap(32, 32))
        fl.addWidget(p)
        tl = QVBoxLayout()
        tl.addWidget(label(d[1], 10, True))
        tl.addLayout(status(d[3], d[4]))
        fl.addLayout(tl, 1)
        disks.addWidget(f)
    v.addLayout(disks)
    v.addSpacing(12)
    v.addWidget(label("Что можно сделать", 11, True))
    grid = QGridLayout()
    grid.setSpacing(12)
    tasks = [("system-search", "Проверить диск", "Быстро (2 мин) или полностью"),
             ("edit-copy", "Скопировать данные", "С повреждённого диска на исправный"),
             ("speedometer", "Тест скорости", "Узнать, не тормозит ли диск"),
             ("preferences-system-power-management", "Обслуживание", "TRIM, энергосбережение и шум")]
    for i, (ic, title, sub) in enumerate(tasks):
        b = QToolButton()
        b.setText(f"{title}\n{sub}")
        b.setIcon(icon(ic, "folder"))
        b.setIconSize(QSize(32, 32))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        b.setMinimumHeight(64)
        grid.addWidget(b, i // 2, i % 2)
    v.addLayout(grid)
    v.addStretch()
    nav = [("go-home", "Главная")] + SECTIONS[1:]
    return window(c, w, current=0, nav_items=nav)


def check_page(c, expert_block):
    w, v = page("Проверка диска", "Диск: WD Blue 1 ТБ")
    v.addWidget(info_bar("Сейчас программа только наблюдает за дисками, проверки выключены.",
                         "Разрешить проверки"))
    v.addSpacing(10)
    g = QGroupBox("Как проверить")
    gl = QVBoxLayout(g)
    r1 = QRadioButton("Быстрая проверка — около 2 минут")
    r1.setChecked(True)
    gl.addWidget(r1)
    gl.addWidget(label("    Проверяет электронику и основные узлы. Подходит, если диск ведёт себя странно.",
                       9, color="#7f8c8d"))
    gl.addWidget(QRadioButton("Полная проверка — от 1 до 3 часов"))
    gl.addWidget(label("    Читает всю поверхность диска. Компьютером можно пользоваться, данные не меняются.",
                       9, color="#7f8c8d"))
    v.addWidget(g)
    v.addSpacing(6)
    r = QHBoxLayout()
    r.addWidget(primary("Начать проверку"))
    r.addWidget(label("Потребуется пароль администратора.", 9, color="#7f8c8d", wrap=False))
    r.addStretch()
    v.addLayout(r)
    v.addSpacing(16)
    expert_block(v)
    v.addStretch()
    return window(c, w, current=1)


def check_hidden(c):
    def block(v):
        v.addWidget(label("Сброс контроллера, журналы ошибок и исправление файловой системы есть в режиме "
                          "«Для специалистов» (Настройки → Для специалистов).", 9, color="#7f8c8d"))
    return check_page(c, block)


def check_collapsed(c):
    def block(v):
        b = QToolButton()
        b.setText("▸  Для специалистов: сброс контроллера, журналы ошибок, исправление файловой системы")
        b.setIcon(icon("dialog-warning"))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setAutoRaise(True)
        b.setFont(QFont("Noto Sans", 10))
        v.addWidget(b)
        v.addWidget(label("При раскрытии: предупреждение и подтверждение, затем прежние кнопки "
                          "(sg_reset, NVMe Reset, PCIe FLR…) с понятными подписями.", 9, color="#7f8c8d"))
    return check_page(c, block)


def simple_form(f):
    lang = QComboBox()
    lang.addItem("Русский")
    f.addRow("Язык:", lang)
    theme = QComboBox()
    theme.addItem("Как в системе")
    f.addRow("Оформление:", theme)
    start = QVBoxLayout()
    for i, t in enumerate(("Запускаться вместе с системой, значок в трее",
                           "Открывать окно при запуске", "Не запускать автоматически")):
        rb = QRadioButton(t)
        rb.setChecked(i == 0)
        start.addWidget(rb)
    f.addRow("Запуск:", start)
    every = QComboBox()
    every.addItem("каждые 5 минут")
    f.addRow("Проверять диски:", every)
    f.addRow("", QCheckBox("Уведомлять, если с диском что-то не так"))
    f.addRow("", QCheckBox("Проверять обновления программы"))
    f.itemAt(f.rowCount() - 1, QFormLayout.ItemRole.FieldRole).widget().setChecked(True)
    f.itemAt(f.rowCount() - 2, QFormLayout.ItemRole.FieldRole).widget().setChecked(True)


def buttons(v, extra=None):
    r = QHBoxLayout()
    if extra:
        r.addWidget(QPushButton(extra))
    r.addStretch()
    r.addWidget(QPushButton("По умолчанию"))
    r.addWidget(primary("Применить"))
    v.addLayout(r)


def settings_simple(c):
    w, v = page("Настройки")
    f = QFormLayout()
    f.setVerticalSpacing(12)
    simple_form(f)
    v.addLayout(f)
    v.addStretch()
    buttons(v, "Для специалистов…")
    return window(c, w, current=5)


def settings_categories(c):
    w, v = page("Настройки")
    row = QHBoxLayout()
    cats = QListWidget()
    cats.setFixedWidth(200)
    cats.setIconSize(QSize(20, 20))
    for ic, t in [("configure", "Общие"), ("view-statistics", "Наблюдение за дисками"),
                  ("preferences-desktop-notification", "Уведомления"), ("update-none", "Обновления"),
                  ("dialog-warning", "Для специалистов")]:
        cats.addItem(QListWidgetItem(icon(ic, "folder"), t))
    cats.setCurrentRow(0)
    row.addWidget(cats)
    right = QVBoxLayout()
    f = QFormLayout()
    f.setVerticalSpacing(12)
    simple_form(f)
    right.addLayout(f)
    right.addStretch()
    row.addLayout(right, 1)
    v.addLayout(row, 1)
    buttons(v)
    return window(c, w, current=5)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    QIcon.setThemeSearchPaths(QIcon.themeSearchPaths() + ["/usr/share/icons"])
    QIcon.setThemeName("breeze")
    app.setFont(QFont("Noto Sans", 10))
    OUT.mkdir(parents=True, exist_ok=True)
    shots = {
        "v1_cards": (home_cards, LIGHT),
        "v1_cards_dark": (home_cards, DARK),
        "v2_list_verdict": (home_verdict, LIGHT),
        "v2_list_verdict_dark": (home_verdict, DARK),
        "v3_one_screen": (home_crystal, LIGHT),
        "v3_one_screen_dark": (home_crystal, DARK),
        "v4_security": (home_security, LIGHT),
        "v4_security_dark": (home_security, DARK),
        "check_A_hidden": (check_hidden, LIGHT),
        "check_B_collapsed": (check_collapsed, LIGHT),
        "settings_A_simple": (settings_simple, LIGHT),
        "settings_B_categories": (settings_categories, LIGHT),
    }
    for name, (fn, c) in shots.items():
        app.setPalette(palette(c))
        QIcon.setThemeName("breeze-dark" if c is DARK else "breeze")
        win = fn(c)
        win.show()
        app.processEvents()
        assert win.grab().save(str(OUT / f"{name}.png")), name
        print("saved", name)
        win.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
