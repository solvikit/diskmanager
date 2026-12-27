"""Render every screen of the approved variant 1 (disk cards) — static mockups.

Reuses the helpers of render_ux_mockups.py. Structure (7 sections):
Сводка · Диагностика · Обслуживание · Восстановление данных · Тест скорости ·
Настройки · Справка. Disk-specific screens pick the disk with a selector on top
and adapt their content to the disk type (HDD / SSD / NVMe / USB adapter).

    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/render_ux_v1_screens.py

Writes docs/archive/ux_audit_2026-12/mockups/v1_screens/*.png.
"""

import os
import random
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import render_ux_mockups as m  # noqa: E402
from PyQt6.QtCore import QRect, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QProgressBar, QPushButton, QRadioButton, QSizePolicy,
    QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

OUT = m.OUT / "v1_screens"
m.H = 800
GREY = "#7f8c8d"

NAV = [
    ("view-list-icons", "Сводка"),
    ("system-search", "Диагностика"),
    ("tools", "Обслуживание"),
    ("edit-copy", "Восстановление данных"),
    ("speedometer", "Тест скорости"),
    ("configure", "Настройки"),
    ("help-contents", "Справка"),
]

DISK = {
    "hdd": ("drive-harddisk", "WD Blue 1 ТБ", "Жёсткий диск · SATA"),
    "ssd": ("drive-harddisk-solidstate", "Samsung SSD 870 EVO", "SSD · SATA"),
    "usb": ("drive-removable-media-usb", "Seagate Expansion 2 ТБ", "Жёсткий диск через USB-адаптер"),
}


def win(c, content, current):
    return m.window(c, content, current=current, nav_items=NAV)


def disk_bar(v, kind, state="warn", verdict="Нужно внимание"):
    ic, name, sub = DISK[kind]
    row = QHBoxLayout()
    row.addWidget(m.label("Диск:", 10, wrap=False))
    combo = QComboBox()
    combo.addItem(m.icon(ic, "drive-harddisk"), name)
    combo.setMinimumWidth(260)
    row.addWidget(combo)
    row.addSpacing(10)
    row.addWidget(m.label(sub, 10, color=GREY, wrap=False))
    row.addSpacing(14)
    row.addLayout(m.status(state, verdict))
    v.addLayout(row)
    v.addSpacing(8)


def group(title):
    g = QGroupBox(title)
    lay = QVBoxLayout(g)
    lay.setSpacing(6)
    return g, lay


def hint(text):
    return m.label(text, 9, color=GREY)


def expander(text, warn=True):
    b = QToolButton()
    b.setText("▸  " + text)
    if warn:
        b.setIcon(m.icon("dialog-warning"))
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    b.setAutoRaise(True)
    b.setFont(QFont("Noto Sans", 10))
    return b


def row_buttons(*widgets):
    r = QHBoxLayout()
    for w in widgets:
        r.addWidget(w) if isinstance(w, QWidget) else r.addLayout(w)
    r.addStretch()
    return r


# --- 1. Сводка ------------------------------------------------------------

def summary(c):
    w, v = m.page("Сводка", "3 диска · 1 требует действий сейчас · обновлено 2 минуты назад · "
                  "наблюдение работает")
    grid = QGridLayout()
    grid.setSpacing(14)
    for i, d in enumerate(m.DISKS):
        grid.addWidget(m.disk_card(d), i // 2, i % 2)
    v.addLayout(grid)
    v.addStretch()
    return win(c, w, 0)


# --- 2. Подробности диска -------------------------------------------------

def details(c):
    w, v = m.page("WD Blue 1 ТБ", "1 ТБ · жёсткий диск · SATA · «Архив» · обновлено 2 минуты назад")
    back = QPushButton(m.icon("go-previous"), "Сводка")
    back.setFlat(True)
    v.insertWidget(0, back, alignment=Qt.AlignmentFlag.AlignLeft)
    box = QFrame()
    box.setFrameShape(QFrame.Shape.StyledPanel)
    box.setAutoFillBackground(True)
    box.setBackgroundRole(m.QPalette.ColorRole.Base)
    bv = QVBoxLayout(box)
    bv.addLayout(m.status("warn", "Нужно внимание"))
    bv.addWidget(m.label(m.DISKS[1][5], 10))
    bv.addLayout(row_buttons(m.primary("Сделать резервную копию"), QPushButton("Проверить поверхность")))
    v.addWidget(box)
    tiles = QHBoxLayout()
    for k, val in [("Температура", "38 °C"), ("Проработал", "3 года 2 мес."),
                   ("Повреждённые участки", "8, растёт"), ("Прогноз", "внимание через 2–4 мес.")]:
        g = QGroupBox(k)
        QVBoxLayout(g).addWidget(m.label(val, 12, True))
        tiles.addWidget(g)
    v.addLayout(tiles)
    v.addWidget(expander("Показатели SMART", warn=False))
    rows = [("warn", "Заменённые участки (Reallocated Sectors)", "8", "растёт: +3 за неделю"),
            ("warn", "Ожидают замены (Pending Sectors)", "2", "появились вчера"),
            ("ok", "Ошибки чтения", "0", ""), ("ok", "Ошибки кабеля (CRC)", "0", "")]
    t = QTableWidget(len(rows), 4)
    t.setHorizontalHeaderLabels(["", "Показатель", "Значение", "Изменение"])
    t.verticalHeader().setVisible(False)
    t.setColumnWidth(0, 30)
    t.setColumnWidth(1, 360)
    t.setColumnWidth(2, 90)
    t.horizontalHeader().setStretchLastSection(True)
    t.setFixedHeight(150)
    for i, (st, k, val, ch) in enumerate(rows):
        it = QTableWidgetItem()
        it.setIcon(m.icon("emblem-success" if st == "ok" else "emblem-warning"))
        t.setItem(i, 0, it)
        for j, s in enumerate((k, val, ch), 1):
            t.setItem(i, j, QTableWidgetItem(s))
    v.addWidget(t)
    for s in ("Графики: температура и ошибки (было «Телеметрия»)",
              "Прогноз на 30 дней (было «Прогноз состояния»)",
              "Технические данные: модель, прошивка, серийный номер, интерфейс"):
        v.addWidget(expander(s, warn=False))
    v.addStretch()
    return win(c, w, 0)


# --- 3. Диагностика -------------------------------------------------------

def selftest_group(note):
    g, gl = group("Самопроверка диска")
    r1 = QRadioButton("Быстрая — около 2 минут")
    r1.setChecked(True)
    gl.addWidget(r1)
    gl.addWidget(QRadioButton("Полная — от 1 до 3 часов, компьютером можно пользоваться"))
    gl.addWidget(hint(note))
    gl.addLayout(row_buttons(m.primary("Начать самопроверку"),
                             m.label("Потребуется пароль администратора.", 9, color=GREY, wrap=False)))
    return g


SCALE = [("< 5 мс", "#bdc3c7"), ("< 20 мс", "#95a5a6"), ("< 50 мс", "#7f8c8d"),
         ("< 150 мс", "#27ae60"), ("< 500 мс", "#f67400"), ("> 500 мс", "#da4453"),
         ("не читается", "#5a2a82")]


def surface_map(done=0.37, cols=64, rows=9, cell=11):
    rnd = random.Random(7)
    pm = QPixmap(cols * cell, rows * cell)
    pm.fill(QColor("#fcfcfc"))
    p = QPainter(pm)
    total = cols * rows
    for i in range(total):
        x, y = (i % cols) * cell, (i // cols) * cell
        if i > total * done:
            col = QColor("#e6e8ea")
        else:
            r = rnd.random()
            idx = 0 if r < .80 else 1 if r < .93 else 2 if r < .97 else 3 if r < .985 else 4
            if i in (171, 172, 173, 175):
                idx = 5
            if i in (174, 176):
                idx = 6
            col = QColor(SCALE[idx][1])
        p.fillRect(QRect(x + 1, y + 1, cell - 2, cell - 2), col)
    p.end()
    lb = QLabel()
    lb.setPixmap(pm)
    return lb


def diag_hdd(c):
    w, v = m.page("Диагностика")
    disk_bar(v, "hdd")
    v.addWidget(selftest_group("Диск сам проверяет механику и электронику. Данные не меняются."))
    g, gl = group("Проверка поверхности")
    gl.addWidget(hint("Программа читает каждый участок диска и замеряет время. Только чтение, "
                      "данные не меняются. Как в Victoria или MHDD."))
    top = QHBoxLayout()
    top.addWidget(surface_map())
    leg = QVBoxLayout()
    counts = ["208 400", "31 200", "9 800", "412", "37", "4", "2"]
    for (name, col), n in zip(SCALE, counts):
        r = QHBoxLayout()
        sw = QLabel()
        sw.setFixedSize(12, 12)
        sw.setStyleSheet(f"background:{col};")
        r.addWidget(sw)
        r.addWidget(m.label(name, 9, wrap=False))
        r.addStretch()
        r.addWidget(m.label(n, 9, True, wrap=False))
        leg.addLayout(r)
    top.addLayout(leg)
    gl.addLayout(top)
    bar = QProgressBar()
    bar.setValue(37)
    bar.setFormat("37 % · 370 из 1000 ГБ · осталось около 1 ч 40 мин")
    gl.addWidget(bar)
    gl.addLayout(row_buttons(QPushButton("Пауза"), QPushButton("Остановить"),
                             m.label("Найдено: 4 очень медленных участка и 2 нечитаемых сектора → "
                                     "«Обслуживание → Ремонт поверхности»", 9, color=m.WARN)))
    v.addWidget(g)
    v.addStretch()
    return win(c, w, 1)


def diag_ssd(c):
    w, v = m.page("Диагностика")
    disk_bar(v, "ssd", "ok", "Всё хорошо")
    v.addWidget(selftest_group("Контроллер SSD проверяет ячейки памяти. Данные не меняются."))
    g, gl = group("Износ памяти")
    for name, val, txt in [("Израсходовано ресурса", 7, "7 % — хватит на годы при такой нагрузке"),
                           ("Резерв ячеек", 100, "100 % — запасные ячейки не использованы")]:
        r = QHBoxLayout()
        r.addWidget(m.label(name, 10, wrap=False))
        pb = QProgressBar()
        pb.setValue(val)
        pb.setFormat(txt)
        r.addWidget(pb, 1)
        gl.addLayout(r)
    gl.addWidget(hint("Записано за всё время: 18 ТБ · производитель гарантирует 300 ТБ."))
    v.addWidget(g)
    g2, gl2 = group("Журнал ошибок диска")
    gl2.addLayout(m.status("ok", "Ошибок нет"))
    gl2.addLayout(row_buttons(QPushButton("Показать журнал")))
    v.addWidget(g2)
    v.addWidget(hint("Проверка поверхности для SSD не нужна: контроллер сам заменяет изношенные ячейки."))
    v.addStretch()
    return win(c, w, 1)


# --- 4. Обслуживание ------------------------------------------------------

def power_group(enabled=True):
    g, gl = group("Энергосбережение и шум")
    r = QHBoxLayout()
    r.addWidget(m.label("Останавливать диск при простое:", 10, wrap=False))
    cb = QComboBox()
    cb.addItem("через 20 минут")
    r.addWidget(cb)
    r.addStretch()
    gl.addLayout(r)
    r2 = QHBoxLayout()
    r2.addWidget(m.label("Режим работы:", 10, wrap=False))
    for i, t in enumerate(("Тише и экономнее", "Сбалансированно", "Быстрее")):
        rb = QRadioButton(t)
        rb.setChecked(i == 1)
        r2.addWidget(rb)
    r2.addStretch()
    gl.addLayout(r2)
    gl.addWidget(hint("Частая остановка шпинделя изнашивает механику. Для системного диска не советуем."))
    gl.addLayout(row_buttons(QPushButton("Применить")))
    g.setEnabled(enabled)
    return g


def maint_hdd(c):
    w, v = m.page("Обслуживание")
    disk_bar(v, "hdd")
    v.addWidget(power_group())
    g, gl = group("Ремонт поверхности")
    gl.addLayout(m.status("warn", "Проверка поверхности нашла 2 нечитаемых сектора и 4 медленных участка"))
    gl.addWidget(m.label("Сначала сохраните данные: ремонт на слабом диске может ускорить отказ.", 10))
    gl.addLayout(row_buttons(m.primary("Скопировать данные"), QPushButton("Отремонтировать 2 сектора…"),
                             QPushButton("Проверить записью без потери данных…")))
    gl.addWidget(hint("Ремонт — пошаговый мастер: на каждом шаге объясним, что происходит и чем рискуете. "
                      "Ремонт заменяет повреждённые секторы резервными (ремап, как в Victoria)."))
    v.addWidget(g)
    v.addWidget(reset_group())
    v.addStretch()
    return win(c, w, 2)


def reset_group():
    g, gl = group("Если диск завис, пропадает или не отвечает")
    gl.addWidget(m.label("Программа перезапустит подключение диска — как отключить и подключить кабель, "
                         "но без выключения компьютера.", 10))
    gl.addLayout(row_buttons(QPushButton("Перезапустить подключение диска…")))
    gl.addWidget(hint("Мастер начнёт с самого мягкого способа. Для системного диска недоступно."))
    return g


def maint_ssd(c):
    w, v = m.page("Обслуживание")
    disk_bar(v, "ssd", "ok", "Всё хорошо")
    g, gl = group("Очистка свободного места (TRIM)")
    gl.addLayout(m.status("ok", "Включена: раз в неделю, последний раз вчера в 03:00"))
    r = QHBoxLayout()
    r.addWidget(m.label("Как часто:", 10, wrap=False))
    cb = QComboBox()
    cb.addItem("раз в неделю (рекомендуется)")
    r.addWidget(cb)
    r.addStretch()
    gl.addLayout(r)
    gl.addWidget(hint("Сообщает SSD, какие ячейки свободны. Держит скорость записи. Данные не меняются."))
    gl.addLayout(row_buttons(QPushButton("Очистить сейчас"), QPushButton("Выключить")))
    v.addWidget(g)
    g2, gl2 = group("Прошивка")
    gl2.addLayout(m.status("ok", "SVT02B6Q — последняя версия (проверено через службу обновлений)"))
    gl2.addWidget(hint("Если служба не знает о диске — ссылка на официальную страницу производителя."))
    v.addWidget(g2)
    v.addWidget(reset_group())
    v.addStretch()
    return win(c, w, 2)


def maint_usb(c):
    w, v = m.page("Обслуживание")
    disk_bar(v, "usb", "bad", "Диск может отказать")
    v.addWidget(m.info_bar("Диск подключён через USB-адаптер, внутри жёсткий диск. Адаптер пропускает "
                           "не все команды: недоступное показано серым с причиной.", "Подробнее"))
    v.addSpacing(8)
    g = power_group(enabled=False)
    v.addWidget(g)
    v.addWidget(m.label("⛔  Энергосбережение недоступно: адаптер не передаёт эти команды диску. "
                        "Подключите диск напрямую (SATA), чтобы настроить.", 9, color=GREY))
    g2, gl2 = group("Ремонт поверхности")
    gl2.addLayout(m.status("bad", "Сначала скопируйте данные: диск может отказать"))
    gl2.addLayout(row_buttons(m.primary("Скопировать данные")))
    gl2.addWidget(hint("Ремап через USB-адаптер не предлагаем: при ошибке адаптера запись может уйти не туда."))
    v.addWidget(g2)
    v.addStretch()
    return win(c, w, 2)


# --- 5. Восстановление данных --------------------------------------------

def tile(ic, title, sub, recommended=False):
    b = QToolButton()
    b.setText(f"{title}{'  · рекомендуется' if recommended else ''}\n{sub}")
    b.setIcon(m.icon(ic, "folder"))
    b.setIconSize(m.QSize(32, 32))
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    b.setMinimumHeight(72)
    if recommended:
        b.setStyleSheet("QToolButton{border:2px solid #3daee9;border-radius:4px;}")
    return b


def recovery(c):
    w, v = m.page("Восстановление данных", "Выберите, что нужно спасти. Все варианты, кроме последнего, "
                  "ничего не пишут на повреждённый диск.")
    disk_bar(v, "usb", "bad", "Диск может отказать")
    grid = QGridLayout()
    grid.setSpacing(12)
    tiles = [
        ("edit-copy", "Скопировать весь диск", "Посекторная копия на исправный диск, начиная с целых участков", True),
        ("edit-find", "Найти удалённые файлы", "Фото, документы, видео — по содержимому, даже без файловой системы", False),
        ("partitionmanager", "Восстановить разделы", "Если диск стал «пустым» или просит форматирования", False),
        ("tools-check-spelling", "Проверить файловую систему", "Исправляет ошибки записи. Пишет на диск — только после копии", False),
    ]
    for i, (ic, t, s, rec) in enumerate(tiles):
        grid.addWidget(tile(ic, t, s, rec), i // 2, i % 2)
    v.addLayout(grid)
    v.addSpacing(8)
    g, gl = group("Незаконченные копии")
    gl.addWidget(m.label("Seagate Expansion → WD Elements 4 ТБ · скопировано 61 % · остановлено вчера", 10))
    gl.addLayout(row_buttons(QPushButton("Продолжить"), QPushButton("Показать отчёт")))
    v.addWidget(g)
    v.addStretch()
    return win(c, w, 3)


def copy_wizard(c):
    w, v = m.page("Скопировать весь диск", "Шаг 2 из 3")
    steps = QHBoxLayout()
    for i, t in enumerate(("1. Что копируем  ✓", "2. Куда", "3. Подтверждение")):
        lb = m.label(t, 10, i == 1, "#3daee9" if i == 1 else GREY, wrap=False)
        steps.addWidget(lb)
        if i < 2:
            steps.addWidget(m.label("—", 10, color=GREY, wrap=False))
    steps.addStretch()
    v.addLayout(steps)
    v.addSpacing(6)
    v.addWidget(m.label("Источник: Seagate Expansion 2 ТБ («Фото»)", 10, True))
    lst = QListWidget()
    lst.setIconSize(m.QSize(28, 28))
    items = [("drive-harddisk", "WD Elements 4 ТБ · USB · пустой", True),
             ("drive-harddisk", "WD Blue 1 ТБ · мало места: нужно 2 ТБ", False),
             ("drive-harddisk-solidstate", "Samsung SSD 870 EVO · системный диск — нельзя", False),
             ("drive-removable-media-usb", "Seagate Expansion 2 ТБ · это источник — нельзя", False)]
    for ic, t, ok in items:
        it = m.QListWidgetItem(m.icon(ic, "drive-harddisk"), t)
        if not ok:
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            it.setForeground(QColor(GREY))
        lst.addItem(it)
    lst.setCurrentRow(0)
    lst.setFixedHeight(150)
    v.addWidget(lst)
    v.addWidget(m.info_bar("Всё, что сейчас есть на WD Elements 4 ТБ, будет удалено. "
                           "На шаге 3 попросим подтвердить серийным номером.", "Что именно удалится?"))
    v.addStretch()
    v.addLayout(row_buttons(QPushButton("Назад"), m.primary("Далее")))
    return win(c, w, 3)


# --- 6. Тест скорости -----------------------------------------------------

def speed(c):
    w, v = m.page("Тест скорости")
    disk_bar(v, "ssd", "ok", "Всё хорошо")
    v.addLayout(row_buttons(m.primary("Запустить тест — около 1 минуты"),
                            m.label("Только чтение и временный файл, ваши данные не трогаем.", 9, color=GREY)))
    v.addSpacing(8)
    g, gl = group("Результат: 22 декабря, 14:10")
    for name, val, mx, note in [("Чтение больших файлов", 540, 600, "540 МБ/с — норма для SSD SATA (500–560)"),
                                ("Запись больших файлов", 505, 600, "505 МБ/с — норма"),
                                ("Чтение мелких файлов", 38, 600, "38 МБ/с — норма для SATA")]:
        r = QHBoxLayout()
        r.addWidget(m.label(name, 10, wrap=False))
        pb = QProgressBar()
        pb.setRange(0, mx)
        pb.setValue(val)
        pb.setFormat(note)
        r.addWidget(pb, 1)
        gl.addLayout(r)
    gl.addLayout(m.status("ok", "Диск работает с нормальной скоростью"))
    v.addWidget(g)
    v.addWidget(expander("Прошлые результаты и подробности (очередь, размер блока)", warn=False))
    v.addStretch()
    return win(c, w, 4)


# --- 7. Настройки, 8. Справка ---------------------------------------------

def settings(c):
    w, v = m.page("Настройки")
    f = m.QFormLayout()
    f.setVerticalSpacing(12)
    m.simple_form(f)
    v.addLayout(f)
    v.addStretch()
    m.buttons(v, "Для специалистов…")
    return win(c, w, 5)


def help_page(c):
    w, v = m.page("Справка")
    s = QLineEdit()
    s.setPlaceholderText("Поиск: например, «диск щёлкает» или «что значит Нужно внимание»")
    v.addWidget(s)
    v.addSpacing(6)
    for title, sub in [("Что значат цвета и надписи", "Всё хорошо · Нужно внимание · Диск может отказать"),
                       ("Что делать, если диск может отказать", "Пошагово: копия, проверка, замена"),
                       ("Чем отличается HDD от SSD", "Почему у них разное обслуживание"),
                       ("Почему через USB что-то недоступно", "Адаптеры и их ограничения"),
                       ("Сообщить о проблеме", "Соберём отчёт без личных файлов")]:
        b = QToolButton()
        b.setText(f"{title}\n{sub}")
        b.setIcon(m.icon("help-contents"))
        b.setIconSize(m.QSize(24, 24))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setAutoRaise(True)
        b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        v.addWidget(b)
    v.addStretch()
    v.addWidget(hint("О программе · версия 1.0 · Проверить обновления"))
    return win(c, w, 6)


SHOTS = {
    "s01_summary": summary, "s02_details": details, "s03_diag_hdd": diag_hdd,
    "s04_diag_ssd": diag_ssd, "s05_maint_hdd": maint_hdd, "s06_maint_ssd": maint_ssd,
    "s07_maint_usb": maint_usb, "s08_recovery": recovery, "s09_copy_wizard": copy_wizard,
    "s10_speed": speed, "s11_settings": settings, "s12_help": help_page,
}


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    QIcon.setThemeSearchPaths(QIcon.themeSearchPaths() + ["/usr/share/icons"])
    app.setFont(QFont("Noto Sans", 10))
    OUT.mkdir(parents=True, exist_ok=True)
    for name, fn in SHOTS.items():
        for suffix, c in (("", m.LIGHT), ("_dark", m.DARK)):
            app.setPalette(m.palette(c))
            QIcon.setThemeName("breeze-dark" if c is m.DARK else "breeze")
            w = fn(c)
            w.show()
            app.processEvents()
            assert w.grab().save(str(OUT / f"{name}{suffix}.png")), name
            w.close()
        print("saved", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
