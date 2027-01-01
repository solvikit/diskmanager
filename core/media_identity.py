"""core/media_identity.py — номер съёмного носителя и метки смены карты.

Для флешек и карт серийный номер из smartctl не годится: картридер может
назвать СВОЙ номер, и тогда замена карты останется незамеченной. Ядро
увеличивает ``diskseq`` при смене носителя (block/disk-events.c), поэтому
номер операции для съёмного диска — ``media-<diskseq>-<size>-<boot>``, где
``size`` — размер в 512-байтных секторах из sysfs (в байты не переводится),
а ``boot`` — метка загрузки: ``diskseq`` считает с момента загрузки и без
неё мог бы совпасть у разных карт в разных загрузках.

``media_state``/``media_mark`` — вторая защита пишущих команд: мастер снимает
их при открытии, а помощник перед записью сверяет с sysfs и свежим
``blkid -p``. Та же пара функций есть в scripts/diskmanager-helper.py
(``_media_identity``/``_media_state``/``_media_mark``) — поведение должно
совпадать, это проверяет tests/test_help_parity.py.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable, Optional

_SYS_BLOCK = Path("/sys/block")
_PROC_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")

# Ключи метки в порядке сбора — одинаковы у udev и у «blkid -p -o udev».
_MARK_KEYS = ("ID_PART_TABLE_UUID", "ID_FS_UUID")
# У раздела берём только ID_FS_UUID: udev наследует ID_PART_TABLE_UUID
# диска в разделы, а «blkid -p» на разделе его не отдаёт — считать его
# дважды нельзя, метки сторон разойдутся.
_MARK_PART_KEYS = ("ID_FS_UUID",)


def _attr(base: Path, rel: str) -> str:
    try:
        return (base / rel).read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _boot_tag() -> str:
    """Короткая метка загрузки (первые 8 hex boot_id).

    ``diskseq`` считает с момента загрузки: без метки чужая карта после
    перезагрузки могла бы получить тот же номер и «унаследовать» файлы
    результатов прошлой загрузки.
    """
    try:
        return _PROC_BOOT_ID.read_text(
            encoding="ascii", errors="replace").strip().split("-")[0]
    except OSError:
        return ""


def media_identity(device: str, sysfs: Path = _SYS_BLOCK,
                   boot_id: Optional[str] = None) -> str:
    """``media-<diskseq>-<size>-<boot>`` для съёмного носителя, иначе «».

    Номер есть только когда гнездо съёмное, в нём есть носитель (size > 0),
    ядро сообщает diskseq и известна метка загрузки.
    """
    base = sysfs / Path(device).name
    removable, size, diskseq = (
        _attr(base, "removable"), _attr(base, "size"), _attr(base, "diskseq"))
    tag = boot_id if boot_id is not None else _boot_tag()
    if removable == "1" and size.isdigit() and int(size) > 0 \
            and diskseq.isdigit() and tag:
        return f"media-{diskseq}-{size}-{tag}"
    return ""


def media_state(device: str, sysfs: Path = _SYS_BLOCK) -> str:
    """``<diskseq>-<size>`` для любого диска (или «», если sysfs не ответил).

    Снимается при открытии мастера и уходит в помощника аргументом
    ``--media-state``: смена карты или её объёма между подтверждением и
    операцией меняет строку — помощник отказывает с ``media_changed``.
    """
    base = sysfs / Path(device).name
    diskseq, size = _attr(base, "diskseq"), _attr(base, "size")
    if diskseq.isdigit() and size.isdigit():
        return f"{diskseq}-{size}"
    return ""


def _partition_nodes(device: str, sysfs: Path) -> list[str]:
    """Имена разделов диска по sysfs в порядке номеров разделов."""
    name = Path(device).name
    base = sysfs / name
    try:
        entries = list(base.iterdir())
    except OSError:
        return []
    parts = []
    for e in entries:
        if not e.name.startswith(name):
            continue
        raw = _attr(e, "partition")
        if raw.isdigit():
            parts.append((int(raw), e.name))
    return [f"/dev/{n}" for _num, n in sorted(parts)]


def _udev_props(node: str) -> dict:
    """udev-свойства узла (ID_*), читаются без прав root."""
    try:
        proc = subprocess.run(
            ["udevadm", "info", "-q", "property", "-n", node],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    props = {}
    for line in proc.stdout.splitlines():
        key, _, val = line.partition("=")
        if key:
            props[key] = val
    return props


def media_mark(device: str, sysfs: Path = _SYS_BLOCK,
               props_reader: Optional[Callable[[str], dict]] = None) -> str:
    """Метка носителя: ID_* диска и ID_FS_UUID разделов.

    Значения ключей в фиксированном порядке, через запятую. Помощник
    собирает ту же строку через ``blkid -p`` — имена ключей у blkid
    в режиме ``-o udev`` совпадают с udev, но на разделе табличный UUID
    не выдаётся: он учитывается один раз — на самом диске.
    """
    read = props_reader or _udev_props
    vals = []
    props = read(device)
    vals += [props[k] for k in _MARK_KEYS if props.get(k)]
    for node in _partition_nodes(device, sysfs):
        props = read(node)
        vals += [props[k] for k in _MARK_PART_KEYS if props.get(k)]
    return ",".join(vals)


def media_capture(device: str, sysfs: Path = _SYS_BLOCK,
                  props_reader: Optional[Callable[[str], dict]] = None
                  ) -> Optional[tuple]:
    """``(identity, state, mark)``, снятые в одном окне проверки.

    Сбор меток — несколько вызовов udev/blkid и может занять секунды;
    за это время носитель могли сменить, поэтому ``media_state``
    сверяется до и после сбора. ``None`` — состояние менялось посреди
    съёма: возвращённым значениям доверять нельзя.
    """
    state = media_state(device, sysfs)
    ident = media_identity(device, sysfs)
    mark = media_mark(device, sysfs, props_reader)
    if media_state(device, sysfs) != state:
        return None
    return ident, state, mark


def connection_id(device: str) -> str:
    """``<загрузка>:<diskseq>-<size>``: совпало — носитель не вынимали."""
    tag, state = _boot_tag(), media_state(device)
    return f"{tag}:{state}" if tag and state else ""


_USB_PORT_RE = re.compile(r"^\d+-\d+(\.\d+)*$")


def usb_port_of(device: str, sysfs: Path = _SYS_BLOCK) -> str:
    """USB-порт устройства из пути sysfs: ``1-3`` или «» для не-USB.

    /sys/block/<dev> — симлинк в дерево устройств; у USB-накопителя
    в пути есть шаги ``usb<N>/<bus>-<port>`` перед ``<port>:<cfg>.<if>``.
    Строки журнала ядра о сбросах (``usb 1-3: reset …``) привязаны
    именно к этому порту, а не к имени диска — нужно для того, чтобы
    отнести сброс к карте, вставленной в этот порт (итерация 2г).
    """
    base = sysfs / Path(device).name
    try:
        parts = base.resolve().parts
    except OSError:
        return ""
    port = ""
    for part in parts:
        # Берём самый глубокий порт: ридер за хабом — «1-3.4», а не «1-3».
        if _USB_PORT_RE.match(part):
            port = part
    return port
