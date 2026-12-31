"""ui/widgets/full_check_warning.py — окно «Перед проверкой» (F8).

Показывается перед стартом полной проверки: оценка времени
(``estimate_total_seconds``/``fmt_remaining`` из ``core/full_check.py``)
и список предупреждений через ``risk_box`` (``ui/widgets/wizard.py``).

Галочки «Больше не показывать» намеренно нет: предупреждение нужно
каждый раз.
"""

from __future__ import annotations

import logging
import os
from typing import Iterable, List, Optional

from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget,
)

from core.full_check import (
    SELFTEST_STEPS, estimate_total_seconds, fmt_remaining, is_flash,
)
from core.health_gatekeeper import GatekeeperVerdict, evaluate
from core.i18n import _
from core.sleep_inhibit import SleepInhibitor
from ui.theme_helpers import primary_button_qss, semantic
from ui.widgets.wizard import risk_box

logger = logging.getLogger(__name__)

POWER_SUPPLY_DIR = "/sys/class/power_supply"


def has_battery(base_dir: str = POWER_SUPPLY_DIR) -> bool:
    """True, если у машины есть аккумулятор (ноутбук/планшет).

    Признак: ``<base_dir>/*/type == "Battery"`` (по умолчанию
    ``/sys/class/power_supply``). ``base_dir`` инъецируем — в тестах
    подставляется tmp_path.
    """
    try:
        entries = os.listdir(base_dir)
    except OSError:
        return False
    for name in entries:
        try:
            with open(os.path.join(base_dir, name, "type"),
                      encoding="ascii", errors="replace") as fh:
                if fh.read().strip() == "Battery":
                    return True
        except OSError:
            continue
    return False


def warning_items(*, total_seconds: Optional[int], is_laptop: bool,
                  needs_confirm: bool, needs_admin: bool = False,
                  inhibitor_available: bool) -> List[str]:
    """Список строк предупреждений по условиям (раздел 7, F8)."""
    t = fmt_remaining(total_seconds) if total_seconds else _("некоторое время")
    items = [
        _("Проверка займёт {t}. Можно пользоваться компьютером, "
          "но не отключайте диск.").format(t=t),
        _("Не выключайте компьютер и не закрывайте программу — "
          "её можно свернуть."),
        _("Не запускайте на этом диске копирование, форматирование "
          "или другие проверки."),
    ]
    if needs_admin:
        items.append(
            _("Для части проверок понадобится пароль администратора."))
    if is_laptop:
        items.append(_("Подключите зарядку."))
    if needs_confirm:
        items.append(
            _("Диск уже с признаками износа, тяжёлые проверки нагрузят его."))
    if not inhibitor_available:
        items.append(_("Отключите спящий режим вручную на время проверки."))
    return items


class FullCheckWarningDialog(QDialog):
    """«Перед проверкой»: оценка времени + предупреждения, «Начать»/«Отмена».

    Параметры (всё инъецируемо для тестов):
      step_keys         — выбранные шаги, для оценки времени;
      snap              — DeviceSnapshot (или None);
      health_status     — статус диска; CONFIRM gatekeeper'а добавляет
                          строку про износ (раздел 3, правило 9);
      is_laptop         — None → автоопределение через has_battery();
      power_supply_dir  — каталог для автоопределения батареи;
      sleep_inhibitor   — None → создаётся SleepInhibitor(); если
                          inhibitor.available() == False — строка про
                          ручное отключение сна.
    """

    def __init__(self, parent: Optional[QWidget] = None, *,
                 step_keys: Iterable[str] = (), snap=None,
                 health_status: Optional[str] = None,
                 is_laptop: Optional[bool] = None,
                 power_supply_dir: str = POWER_SUPPLY_DIR,
                 sleep_inhibitor=None) -> None:
        super().__init__(parent)
        step_keys = set(step_keys)
        self.setWindowTitle(_("Перед проверкой"))
        self.setModal(True)

        total = estimate_total_seconds(step_keys, snap)
        if is_laptop is None:
            is_laptop = has_battery(power_supply_dir)
        needs_confirm = (
            health_status is not None
            and evaluate(health_status, op_name=_("Проверка диска")).verdict
            == GatekeeperVerdict.CONFIRM
        )
        inhibitor = (sleep_inhibitor if sleep_inhibitor is not None
                     else SleepInhibitor())
        inhibitor_available = inhibitor.available()

        self.warning_items = warning_items(
            total_seconds=total,
            is_laptop=is_laptop,
            needs_confirm=needs_confirm,
            needs_admin=bool(step_keys & ({"surface"} | SELFTEST_STEPS)
                             or (is_flash(snap) and "benchmark" in step_keys)),
            inhibitor_available=inhibitor_available,
        )

        if (is_flash(snap)
                and "flash_f3" in step_keys):
            self.warning_items.insert(0, _(
                "Сначала скопируйте снимки с карты: проверка займёт "
                "свободное место на ней и может стереть ещё "
                "восстановимые удалённые файлы."))

        lay = QVBoxLayout(self)
        lay.addWidget(risk_box(_("Перед проверкой"), self.warning_items,
                               tone="warn"))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.start_button = QPushButton(_("Начать"))
        self.start_button.setDefault(True)
        self.start_button.setStyleSheet(
            primary_button_qss(semantic("ok")))
        self.cancel_button = QPushButton(_("Отмена"))
        self.start_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.cancel_button)
        lay.addLayout(buttons)
