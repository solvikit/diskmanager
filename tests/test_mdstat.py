"""W5.6: разбор /proc/mdstat — только просмотр mdadm-массивов.

Чистая функция core.mdstat.parse(text): массив, уровень, сколько
дисков на месте ([2/1] [U_] → один отсутствует), прогресс
resync/recovery. Образцы — реальный формат /proc/mdstat (man mdadm).
"""

from __future__ import annotations

from core.mdstat import MdArray, parse, read_mdstat, status_key

# ---------------------------------------------------------------------------
# Образцы /proc/mdstat
# ---------------------------------------------------------------------------

SAMPLE_EMPTY = """Personalities :
unused devices: <none>
"""

SAMPLE_NO_ARRAYS = """Personalities : [raid1] [raid6] [raid5] [raid4]
unused devices: <none>
"""

SAMPLE_RAID1_DEGRADED = """Personalities : [raid1]
md0 : active raid1 sda1[0]
      1953514496 blocks [2/1] [U_]

unused devices: <none>
"""

SAMPLE_RAID1_OK = """Personalities : [raid1]
md0 : active raid1 sda1[0] sdb1[1]
      1953514496 blocks [2/2] [UU]

unused devices: <none>
"""

SAMPLE_RAID5_RESYNC = """Personalities : [raid5] [raid6] [raid4]
md1 : active raid5 sdd1[0] sde1[1] sdf1[2]
      5859436032 blocks level 5, 64k chunk, algorithm 2 [3/3] [UUU]
      [==========>..........]  resync = 52.5% (3073729920/5859436032) finish=244.9min speed=18951K/sec

unused devices: <none>
"""

SAMPLE_RAID1_RECOVERY = """Personalities : [raid1]
md0 : active raid1 sda1[0] sdb1[1]
      976762560 blocks super 1.2 [2/1] [U_]
      [>....................]  recovery =  0.5% (5119488/976762560) finish=165.9min speed=97607K/sec

unused devices: <none>
"""

SAMPLE_INACTIVE = """Personalities : [raid1]
md_d0 : inactive sdb1[1](S)
      6276 blocks super 1.2

unused devices: <none>
"""

SAMPLE_RESYNC_PENDING = """Personalities : [raid1]
md0 : active raid1 sda1[0] sdb1[1]
      976762560 blocks super 1.2 [2/2] [UU]
      resync=PENDING

unused devices: <none>
"""

SAMPLE_TWO_ARRAYS = SAMPLE_RAID1_DEGRADED.replace(
    "unused devices: <none>\n", ""
) + """md2 : active raid5 sdc1[0] sdd1[1] sde1[2]
      3907028992 blocks level 5, 512k chunk, algorithm 2 [3/3] [UUU]

unused devices: <none>
"""


# ---------------------------------------------------------------------------
# parse()
# ---------------------------------------------------------------------------

def test_parse_empty_text():
    assert parse("") == []


def test_parse_no_arrays():
    assert parse(SAMPLE_EMPTY) == []
    assert parse(SAMPLE_NO_ARRAYS) == []


def test_parse_raid1_degraded():
    arrays = parse(SAMPLE_RAID1_DEGRADED)
    assert len(arrays) == 1
    a = arrays[0]
    assert isinstance(a, MdArray)
    assert a.name == "md0"
    assert a.level == "raid1"
    assert a.active is True
    assert a.devices_expected == 2
    assert a.devices_present == 1
    assert a.missing_devices == 1
    assert a.resync_percent is None
    assert status_key(a) == "degraded"


def test_parse_raid1_ok():
    arrays = parse(SAMPLE_RAID1_OK)
    assert len(arrays) == 1
    a = arrays[0]
    assert a.missing_devices == 0
    assert status_key(a) == "ok"


def test_parse_raid5_resync():
    arrays = parse(SAMPLE_RAID5_RESYNC)
    assert len(arrays) == 1
    a = arrays[0]
    assert a.name == "md1"
    assert a.level == "raid5"
    assert a.devices_expected == 3
    assert a.devices_present == 3
    assert a.resync_kind == "resync"
    assert a.resync_percent == 52.5
    assert status_key(a) == "resyncing"


def test_parse_recovery_progress():
    arrays = parse(SAMPLE_RAID1_RECOVERY)
    a = arrays[0]
    assert a.resync_kind == "recovery"
    assert a.resync_percent == 0.5
    assert a.missing_devices == 1
    # перестроение важнее для пользователя, чем «не хватает диска»
    assert status_key(a) == "resyncing"


def test_parse_inactive_array():
    arrays = parse(SAMPLE_INACTIVE)
    assert len(arrays) == 1
    a = arrays[0]
    assert a.name == "md_d0"
    assert a.active is False
    assert status_key(a) == "inactive"


def test_parse_resync_pending():
    arrays = parse(SAMPLE_RESYNC_PENDING)
    a = arrays[0]
    assert a.resync_pending is True
    assert a.missing_devices == 0
    assert status_key(a) == "pending"


def test_parse_two_arrays():
    arrays = parse(SAMPLE_TWO_ARRAYS)
    assert [a.name for a in arrays] == ["md0", "md2"]
    assert arrays[0].level == "raid1"
    assert arrays[1].level == "raid5"
    assert status_key(arrays[0]) == "degraded"
    assert status_key(arrays[1]) == "ok"


def test_parse_level_from_blocks_line():
    """Уровень бывает не в строке массива, а в строке «level 5, ...»."""
    text = """Personalities : [raid5]
md1 : active sdd1[0] sde1[1] sdf1[2]
      5859436032 blocks level 5, 64k chunk, algorithm 2 [3/3] [UUU]

unused devices: <none>
"""
    a = parse(text)[0]
    assert a.level == "raid5"


# ---------------------------------------------------------------------------
# read_mdstat()
# ---------------------------------------------------------------------------

def test_read_mdstat_missing_file(tmp_path):
    assert read_mdstat(tmp_path / "no_such_file") == []


def test_read_mdstat_from_file(tmp_path):
    p = tmp_path / "mdstat"
    p.write_text(SAMPLE_RAID1_DEGRADED, encoding="utf-8")
    arrays = read_mdstat(p)
    assert len(arrays) == 1
    assert arrays[0].name == "md0"
    assert arrays[0].missing_devices == 1
