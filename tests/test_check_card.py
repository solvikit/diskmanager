"""D2: виджет CheckCard — карточка проверки (заголовок-вопрос, метки, вывод)."""
from __future__ import annotations

import sys

import pytest
from PyQt6.QtWidgets import QApplication, QLabel

from ui.widgets.check_card import CheckCard

_app = QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def card():
    c = CheckCard("Кабель и порт?", "Проверяет, нет ли проблем с подключением.",
                  duration="~10 секунд", needs_root=True)
    yield c
    c.deleteLater()


def test_title_and_labels(card):
    assert "Кабель и порт" in card.findChild(QLabel, "card_title").text()
    pills = card.pill_texts()
    assert any("Безопасн" in p for p in pills)
    assert any("10 секунд" in p for p in pills)
    assert any("администратор" in p for p in pills)


def test_unsafe_label():
    c = CheckCard("X", "y", safe=False)
    try:
        assert any("Меняет настройки" in p for p in c.pill_texts())
    finally:
        c.deleteLater()


def test_primary_button(card):
    calls = []
    btn = card.set_primary("Проверить подключение", lambda: calls.append(1))
    assert btn.accessibleName()
    btn.click()
    assert calls == [1]


@pytest.mark.parametrize("level,word", [
    ("ok", "в порядке"), ("info", "информация"), ("attention", "замечания"),
    ("problem", "проблема"), ("unknown", "нет данных"),
])
def test_set_result_levels(card, level, word):
    card.set_primary("Go", lambda: None)
    card.set_result(level, f"диск {word}", "пояснение", ["действие 1"])
    text = card.result_text().lower()
    assert word in text
    assert card.result_level() == level
    # цвет — не единственный признак: есть и слово, и значок
    assert card.result_icon()


def test_set_busy_blocks_primary(card):
    btn = card.set_primary("Go", lambda: None)
    card.set_busy("Идёт проверка…")
    assert not btn.isEnabled()
    assert "Идёт проверка" in card.result_text()
    # возврат результата разблокирует
    card.set_result("ok", "готово")
    assert btn.isEnabled()


def test_more_actions_hidden_without_actions(card):
    assert card.more_button().isHidden()
    card.add_more_action("Снизить нагрузку", lambda: None)
    assert not card.more_button().isHidden()


def test_details_collapsed(card):
    card.set_details("attr199=166, stable")
    assert not card.details_visible()
    card.details_button().click()
    QApplication.processEvents()
    assert card.details_visible()


def test_actions_listed(card):
    card.set_result("problem", "заголовок", "смысл", ["a", "b"])
    t = card.result_text()
    assert "a" in t and "b" in t


def test_clear_result_reenables_primary():
    """set_busy отключил кнопку; clear_result обязан вернуть её — ответ
    мог быть отброшен по гену при смене диска (ревью D5)."""
    card = CheckCard("t", "w")
    btn = card.set_primary("Проверить", lambda: None)
    card.set_busy("Идёт…")
    assert not btn.isEnabled()
    card.clear_result()
    assert btn.isEnabled()
    assert card.result_text() == "Не проверялось"
