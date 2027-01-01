"""Компоненты, без которых не работают функции: что это, зачем, кто обновляет."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core.i18n import _, N_

# База smartmontools: обновлённая копия пишется сюда update-smart-drivedb,
# базовая идёт с пакетом.
DRIVEDB_PATHS: tuple[Path, ...] = (
    Path("/var/lib/smartmontools/drivedb/drivedb.h"),
    Path("/usr/share/smartmontools/drivedb.h"),
)

# id = имя бинаря из core/dependency_checker.py
_PURPOSE: dict[str, tuple[str, str, tuple[str, ...], bool]] = {
    # id: (название, зачем — простыми словами, разделы, обязателен)
    "smartctl": (N_("Чтение состояния дисков"), N_("Узнаёт здоровье, температуру и ошибки диска"),
                 (N_("Сводка"), N_("Диагностика")), True),
    "pkexec": (N_("Запуск проверок и ремонта"), N_("Разрешает программе выполнять действия, "
                                                "требующие прав администратора"),
               (N_("Диагностика"), N_("Обслуживание"), N_("Восстановление данных")), True),
    "diskmanager-helper.py": (N_("Фоновые проверки дисков"), N_("Выполняет проверки и ремонт диска "
                                                            "с правами администратора"),
                              (N_("Диагностика"), N_("Обслуживание"), N_("Восстановление данных")),
                              True),
    "sg_inq": (N_("Опрос диска напрямую"), N_("Нужен, когда диск не отвечает обычным способом"),
               (N_("Диагностика"),), False),
    "sg_logs": (N_("Журналы диска"), N_("Читает подробные журналы ошибок диска"),
                (N_("Подробности диска"),), False),
    "sg_reset": (N_("Мягкий сброс диска"), N_("Перезапускает зависший диск без перезагрузки"),
                 (N_("Обслуживание"),), False),
    "nvme": (N_("Работа с NVMe-дисками"), N_("Журнал ошибок и перезапуск NVMe"),
             (N_("Диагностика"), N_("Обслуживание")), False),
    "ddrescue": (N_("Копирование повреждённых дисков"), N_("Спасает данные, обходя плохие участки"),
                 (N_("Восстановление данных"),), False),
    "opensuperclone": (N_("Копирование при отказе диска"), N_("Отдельная программа для сильно повреждённых "
                                                          "дисков. Запускается отдельно, не из DiskManager"),
                       (N_("Восстановление данных"),), False),
    "fio": (N_("Тест скорости"), N_("Измеряет скорость чтения и записи"), (N_("Тест скорости"),), False),
    "hdparm": (N_("Настройка жёстких дисков"), N_("Энергосбережение, шум и ремонт секторов"),
               (N_("Обслуживание"),), False),
    "lspci": (N_("Сведения о разъёмах"), N_("Показывает, как диски подключены к компьютеру"),
              (N_("Подробности диска"),), False),
    "update-smart-drivedb": (N_("Обновление базы дисков"), N_("Подтягивает сведения о новых "
                                                          "моделях дисков"),
                             (N_("Сводка"), N_("Диагностика")), False),
    "testdisk": (N_("Восстановление разделов"), N_("Возвращает пропавшие разделы"),
                 (N_("Восстановление данных"),), False),
    "e2fsck": (N_("Проверка файловой системы"), N_("Исправляет ошибки файловой системы Linux"),
               (N_("Восстановление данных"),), False),
    "xfs_repair": (N_("Проверка файловой системы XFS"), N_("Исправляет ошибки файловой системы XFS"),
                   (N_("Восстановление данных"),), False),
    "btrfs": (N_("Проверка файловой системы Btrfs"), N_("Исправляет ошибки файловой системы Btrfs"),
              (N_("Восстановление данных"),), False),
    "ntfsfix": (N_("Проверка файловой системы NTFS"), N_("Исправляет ошибки файловой системы Windows"),
                (N_("Восстановление данных"),), False),
    "photorec": (N_("Поиск удалённых файлов"), N_("Находит фото и документы по содержимому"),
                 (N_("Восстановление данных"),), False),
    "tsk_recover": (N_("Файлы из образа"), N_("Достаёт файлы из образа карты, "
                                             "в том числе удалённые, с именами"),
                    (N_("Восстановление данных"),), False),
    "dcraw_emu": (N_("Проверка снимков"), N_("Проверяет RAW-снимки: открывает их "
                                            "целиком и находит порчу"),
                  (N_("Восстановление данных"),), False),
    "badblocks": (N_("Проверка записью"), N_("Находит участки, которые плохо записываются"),
                  (N_("Обслуживание"),), False),
    "f3write": (N_("Проверка флешек"), N_("Находит поддельный объём флешки"), (N_("Диагностика"),), False),
}


@dataclass(frozen=True)
class Component:
    id: str
    title: str
    purpose: str
    sections: tuple[str, ...]
    required: bool
    installed: bool
    updated_by: str  # system | app | timer | manual


def _timer_active(unit: str) -> bool:
    """systemd-таймер реально работает (active). Без root; нет systemd → False."""
    if not shutil.which("systemctl"):
        return False
    try:
        res = subprocess.run(["systemctl", "is-active", unit],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and res.stdout.strip() == "active"


def _drivedb_updated_by(is_active: Callable[[str], bool] = _timer_active) -> str:
    return "timer" if is_active("diskmanager-drivedb-update.timer") else "manual"


def _drivedb_installed(paths: tuple[Path, ...] | None = None) -> bool:
    return any(p.exists() for p in (paths or DRIVEDB_PATHS))


def build_components() -> list[Component]:
    from core.dependency_checker import list_dependencies
    out = []
    for dep in list_dependencies():
        # статусы уже проставлены в list_dependencies(); повторный refresh()
        # сломал бы helper: его binary — путь к файлу, а refresh() проверяет
        # through shutil.which → требует бит исполнения, которого может не быть
        title, purpose, sections, required = _PURPOSE.get(
            dep.binary, _PURPOSE.get(Path(dep.binary).name, ("", "", (), False)))
        out.append(Component(dep.binary, _(title), _(purpose),
                             tuple(_(sec) for sec in sections), required,
                             installed=bool(dep.path), updated_by="system"))
    out.append(Component("drivedb", _("База моделей дисков"),
                         _("Помогает правильно понять показатели конкретной модели"),
                         (_("Сводка"), _("Диагностика")), False,
                         _drivedb_installed(), _drivedb_updated_by()))
    out.append(Component("ollama", _("Локальный ИИ (Ollama)"),
                         _("Поясняет прогноз и даёт советы локальной моделью — "
                           "факты о диске не уходят в сеть. Установка: "
                           "curl -fsSL https://ollama.com/install.sh | sh"),
                         (_("Диагностика"),), False,
                         shutil.which("ollama") is not None, "manual"))
    return out
