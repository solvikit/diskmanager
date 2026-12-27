"""Render the guided flows of variant 1 (static mockups, no logic).

Flows are for every user (decision 2026-12-22), with a plain explanation and the
risks on each step, and hard blocks nobody can skip: no system disk, disk must
be unmounted, writes only to sectors the surface scan found.

  - Ремонт повреждённых секторов (remap), 5 steps
  - Проверка записью без потери данных (badblocks -n), step 1
  - Перезапуск подключения диска (sg_reset → host reset → PCIe FLR), steps 1, 2, 4

    QT_QPA_PLATFORM=offscreen venv/bin/python3 scripts/dev/render_ux_v1_flows.py
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import render_ux_mockups as m  # noqa: E402
import render_ux_v1_screens as s  # noqa: E402
from PyQt6.QtGui import QFont, QIcon  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLineEdit, QProgressBar, QPushButton,
    QTextEdit, QVBoxLayout,
)

OUT = s.OUT / "flows"


def wizard(c, title, steps, cur, body, next_text="Далее", next_enabled=True, back=True):
    w, v = m.page(title, f"Шаг {cur + 1} из {len(steps)} · диск: WD Blue 1 ТБ (жёсткий диск)")
    row = QHBoxLayout()
    for i, name in enumerate(steps):
        done = i < cur
        lb = m.label(("✓ " if done else f"{i + 1}. ") + name, 10, i == cur,
                     "#3daee9" if i == cur else s.GREY, wrap=False)
        row.addWidget(lb)
        if i < len(steps) - 1:
            row.addWidget(m.label("—", 10, color=s.GREY, wrap=False))
    row.addStretch()
    v.addLayout(row)
    v.addSpacing(10)
    body(v)
    v.addStretch()
    btns = QHBoxLayout()
    btns.addWidget(QPushButton("Отмена"))
    btns.addStretch()
    if back:
        btns.addWidget(QPushButton("Назад"))
    nxt = m.primary(next_text)
    nxt.setEnabled(next_enabled)
    if not next_enabled:
        nxt.setStyleSheet("QPushButton{background:#bdc3c7;color:#fcfcfc;border:1px solid #a0a6ab;"
                          "border-radius:3px;padding:5px 14px;}")
    btns.addWidget(nxt)
    v.addLayout(btns)
    return s.win(c, w, 2)


def risk_box(title, items, tone="warn"):
    bg, border = ("#fdf1e4", "#f0b979") if tone == "warn" else ("#fbe7e9", "#e9a3ab")
    f = QFrame()
    f.setStyleSheet(f"QFrame{{background:{bg};border:1px solid {border};border-radius:4px;}}"
                    "QLabel{border:none;background:transparent;color:#232629;}")
    lay = QVBoxLayout(f)
    lay.addLayout(m.status("warn" if tone == "warn" else "bad", title))
    for it in items:
        lay.addWidget(m.label("•  " + it, 10))
    return f


def checks(v, rows):
    g, gl = s.group("Проверки безопасности")
    for st, text, extra in rows:
        r = QHBoxLayout()
        r.addLayout(m.status(st, text), 1)
        if extra:
            r.addWidget(extra)
        gl.addLayout(r)
    v.addWidget(g)


REMAP = ["Что это и чем рискуете", "Проверки", "Подтверждение", "Ремонт", "Итог"]


def remap_1(c):
    def body(v):
        v.addWidget(m.label("Что сделаем", 12, True))
        v.addWidget(m.label("Проверка поверхности нашла 2 сектора, которые диск не может прочитать. "
                            "Программа запишет в них нули. Получив запись, диск сам заменит повреждённые "
                            "секторы резервными — это и называется ремап. Займёт около минуты.", 10))
        v.addSpacing(6)
        v.addWidget(risk_box("Чем рискуете", [
            "Данные в этих 2 секторах пропадут. Обычно их уже нельзя прочитать, но если это часть "
            "файла — файл будет повреждён. На шаге 3 покажем, какие файлы затронуты.",
            "Ремонт нагружает диск. Если диск уже слабый, он может отказать быстрее.",
            "Ремонт не лечит причину. Если повреждённых секторов становится больше — диск пора менять.",
        ]))
        v.addSpacing(6)
        v.addWidget(m.label("Чего мы не сделаем никогда: не будем писать никуда, кроме найденных секторов, "
                            "и не тронем системный диск.", 9, color=s.GREY))
    return wizard(c, "Ремонт повреждённых секторов", REMAP, 0, body, back=False)


def remap_2(c):
    def body(v):
        cb = QCheckBox("Продолжить без копии: я понимаю, что могу потерять данные")
        checks(v, [
            ("ok", "Это не системный диск", None),
            ("ok", "Диск исправно отвечает, копирование и проверки сейчас не идут", None),
            ("warn", "Разделы диска подключены: «Архив»", QPushButton("Отключить разделы")),
            ("warn", "Резервной копии этого диска нет", m.primary("Сначала сделать копию")),
        ])
        v.addWidget(cb)
        v.addWidget(m.label("Пока разделы подключены, дальше нельзя: система может писать на диск "
                            "одновременно с ремонтом. Системный диск ремонтировать нельзя совсем — "
                            "загрузитесь с флешки.", 9, color=s.GREY))
    return wizard(c, "Ремонт повреждённых секторов", REMAP, 1, body, next_enabled=False)


def remap_3(c):
    def body(v):
        g, gl = s.group("Будут отремонтированы")
        for t in ("Сектор 412 883 104 — не читается, затронут файл «Архив/2019/IMG_2231.jpg»",
                  "Сектор 412 883 109 — не читается, свободное место, файлов нет"):
            gl.addWidget(m.label("•  " + t, 10))
        gl.addWidget(m.label("Точные адреса секторов (LBA) и команды — в «Подробно».", 9, color=s.GREY))
        v.addWidget(g)
        v.addWidget(risk_box("После ремонта файл IMG_2231.jpg будет повреждён",
                             ["Если он важен, отмените и попробуйте «Найти удалённые файлы» — "
                              "иногда удаётся достать уцелевшую часть."], tone="bad"))
        v.addSpacing(6)
        v.addWidget(m.label("Для подтверждения введите слово РЕМОНТ:", 10))
        e = QLineEdit()
        e.setPlaceholderText("РЕМОНТ")
        e.setMaximumWidth(240)
        v.addWidget(e)
        v.addWidget(m.label("Потребуется пароль администратора.", 9, color=s.GREY))
    return wizard(c, "Ремонт повреждённых секторов", REMAP, 2, body, "Начать ремонт", next_enabled=False)


def remap_4(c):
    def body(v):
        pb = QProgressBar()
        pb.setValue(50)
        pb.setFormat("1 из 2 секторов")
        v.addWidget(pb)
        log = QTextEdit()
        log.setReadOnly(True)
        log.setFont(QFont("Noto Sans", 10))
        log.setPlainText(
            "14:20:01  Сектор 412 883 104: последняя попытка прочитать — не удалось\n"
            "14:20:03  Сектор 412 883 104: записали нули\n"
            "14:20:03  Сектор 412 883 104: проверили чтением — читается ✓ (диск заменил его резервным)\n"
            "14:20:04  Сектор 412 883 109: последняя попытка прочитать…")
        log.setFixedHeight(130)
        v.addWidget(log)
        v.addWidget(m.label("Не выключайте компьютер и не отсоединяйте диск. Остановить можно в любой момент: "
                            "уже отремонтированные секторы останутся отремонтированными.", 10))
    return wizard(c, "Ремонт повреждённых секторов", REMAP, 3, body, "Остановить", back=False)


def remap_5(c):
    def body(v):
        v.addLayout(m.status("ok", "Готово: оба сектора отремонтированы"))
        g, gl = s.group("Что изменилось")
        for t in ("Нечитаемых секторов: было 2, стало 0",
                  "Заменённых резервными: было 8, стало 10",
                  "Затронут 1 файл: «Архив/2019/IMG_2231.jpg» — его нужно заменить из копии"):
            gl.addWidget(m.label("•  " + t, 10))
        v.addWidget(g)
        v.addWidget(risk_box("Что дальше", [
            "Через неделю проверьте поверхность ещё раз. Если число заменённых секторов растёт — "
            "диск пора менять, ремонт лишь отсрочит отказ.",
        ]))
        v.addLayout(s.row_buttons(QPushButton("Подключить разделы обратно"),
                                  QPushButton("Напомнить проверить через неделю")))
    return wizard(c, "Ремонт повреждённых секторов", REMAP, 4, body, "Готово", back=False)


def badblocks_1(c):
    steps = ["Что это и чем рискуете", "Проверки", "Подтверждение", "Проверка", "Итог"]

    def body(v):
        v.addWidget(m.label("Что сделаем", 12, True))
        v.addWidget(m.label("Программа по очереди прочитает каждый блок диска, запишет в него проверочные "
                            "данные, прочитает снова и вернёт ваши данные на место. Так находятся участки, "
                            "которые читаются, но плохо записываются. Обычная проверка поверхности их "
                            "не видит.", 10))
        v.addWidget(m.label("Время: около 9 часов для этого диска. Всё это время диском пользоваться нельзя.",
                            10, True))
        v.addSpacing(6)
        v.addWidget(risk_box("Чем рискуете", [
            "Если пропадёт питание или отсоединится кабель во время записи блока, данные этого "
            "блока могут испортиться. Подключите ноутбук к сети, не трогайте кабель.",
            "Долгая нагрузка: слабый диск может отказать во время проверки. Сначала сделайте копию.",
            "Найденные плохие блоки программа предложит отремонтировать — тем же мастером ремонта.",
        ]))
    return wizard(c, "Проверка записью без потери данных", steps, 0, body, back=False)


RESET = ["Что случилось", "Проверки", "Подтверждение", "Перезапуск", "Итог"]


def reset_1(c):
    def body(v):
        v.addWidget(m.label("Что случилось", 12, True))
        v.addWidget(m.label("Диск перестал отвечать: последние 3 запроса остались без ответа, в системном "
                            "журнале ошибки связи. Часто помогает перезапуск подключения — как вынуть и "
                            "вставить кабель.", 10))
        g, gl = s.group("Что попробуем — от мягкого к сильному, остановимся на первом, который помог")
        for t, r in [("1. Мягкий сброс диска", "Риск низкий: прервутся только текущие запросы к этому диску."),
                     ("2. Перезапуск порта SATA", "Риск средний: на 2–5 секунд пропадут все диски на этом "
                      "порту контроллера (здесь только этот диск)."),
                     ("3. Полный сброс контроллера NVMe", "Только для NVMe. Здесь не нужен.")]:
            gl.addWidget(m.label(t, 10, True))
            gl.addWidget(m.label(r, 9, color=s.GREY))
        v.addWidget(g)
        v.addWidget(risk_box("Чем рискуете", [
            "Данные, которые программы не успели записать на этот диск, пропадут. Закройте файлы с него.",
            "Если причина в кабеле или питании, сброс поможет ненадолго. Проверьте кабель.",
        ]))
    return wizard(c, "Перезапуск подключения диска", RESET, 0, body, back=False)


def reset_2(c):
    def body(v):
        checks(v, [
            ("ok", "Это не системный диск", None),
            ("ok", "Копирование и проверки на этом диске не идут", None),
            ("warn", "Раздел «Архив» подключён — открыт 1 файл в программе «Фото»",
             QPushButton("Отключить раздел")),
            ("ok", "На этом порту контроллера нет других дисков", None),
        ])
        v.addWidget(m.label("Системный диск перезапускать нельзя: компьютер зависнет. Если завис именно "
                            "системный диск, нужна перезагрузка.", 9, color=s.GREY))
    return wizard(c, "Перезапуск подключения диска", RESET, 1, body, next_enabled=False)


def reset_4(c):
    def body(v):
        for st, t in [("ok", "1. Мягкий сброс диска — выполнен, диск не ответил"),
                      ("warn", "2. Перезапуск порта SATA — выполняется, ждём ответа диска (3 с)…")]:
            v.addLayout(m.status(st, t))
        v.addWidget(m.label("3. Полный сброс контроллера — не понадобится для SATA", 10, color=s.GREY))
        pb = QProgressBar()
        pb.setRange(0, 0)
        v.addWidget(pb)
        v.addWidget(m.label("Не отсоединяйте диск. Если после всех шагов диск не ответит — покажем, что "
                            "проверить: кабель, питание, другой порт.", 10))
    return wizard(c, "Перезапуск подключения диска", RESET, 3, body, "Остановить", back=False)


SHOTS = {
    "f_remap_1": remap_1, "f_remap_2": remap_2, "f_remap_3": remap_3, "f_remap_4": remap_4,
    "f_remap_5": remap_5, "f_badblocks_1": badblocks_1, "f_reset_1": reset_1,
    "f_reset_2": reset_2, "f_reset_4": reset_4,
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
