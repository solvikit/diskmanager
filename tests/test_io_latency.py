"""tests/test_io_latency.py — Чистые функции core/io_latency.py (W5.5).

Покрытие:
  - parse_diskstats: разбор строк /proc/diskstats (диски и разделы);
  - resolve_block_name: /dev/sda -> sda, раздел -> родительский диск;
  - await_between: среднее время отклика по двум снимкам счётчиков;
  - classify: пороги «медленно» для HDD/SSD [ASSUMED];
  - is_rotational: чтение /sys/block/<name>/queue/rotational из tmp-дерева;
  - assess: связка «два снимка + rotational» -> вердикт.
"""

from __future__ import annotations

# Образец /proc/diskstats: sda (HDD), nvme0n1 + раздел, loop без I/O.
# Колонки после имени: reads, merged, sectors, ms_read,
# writes, merged, sectors, ms_write, in_flight, ms_io, weighted_ms_io, ...
DISKSTATS_SNAP1 = """\
   8       0 sda 1000 200 50000 4000 500 100 80000 9000 0 2000 13000
   8       1 sda1 900 150 40000 3000 400 80 70000 8000 0 1500 11000
 259       0 nvme0n1 255999 814 12369153 47919 996852 81 36123024 425995 0 301795 580470 0 0 0 0 60605 106555
 259       1 nvme0n1p1 492 813 17572 96 848 81 108288 210 0 76 307 0 0 0 0 0 0
   7       0 loop0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
"""

# sda: +100 reads (+5000 ms), +100 writes (+10000 ms) -> await = 15000/200 = 75 ms
DISKSTATS_SNAP2 = """\
   8       0 sda 1100 220 52000 9000 600 120 86000 19000 0 2200 15000
   8       1 sda1 950 160 41000 3300 420 84 70500 8400 0 1600 11700
 259       0 nvme0n1 256099 814 12371153 48019 997852 81 36143024 426495 0 302095 580970 0 0 0 0 60655 106565
 259       1 nvme0n1p1 500 813 17600 100 850 81 108300 215 0 80 315 0 0 0 0 0 0
   7       0 loop0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
"""


# ---------------------------------------------------------------------------
# parse_diskstats
# ---------------------------------------------------------------------------

class TestParseDiskstats:
    def test_parses_whole_disk_fields(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        sda = stats["sda"]
        assert sda.reads_completed == 1000
        assert sda.ms_reading == 4000
        assert sda.writes_completed == 500
        assert sda.ms_writing == 9000

    def test_parses_all_named_devices(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        assert {"sda", "sda1", "nvme0n1", "nvme0n1p1", "loop0"} <= set(stats)

    def test_skips_garbage_lines(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(
            "\nnot a diskstats line\n   8 0\n   8       0 sdb 1 2 3 4 5 6 7 8\n"
        )
        assert list(stats) == ["sdb"]

    def test_partition_short_rows_ignored(self):
        """Строка с < 11 колонками не даёт счётчиков времени — пропускаем."""
        from core import io_latency
        stats = io_latency.parse_diskstats("   8       1 sda1 9 8 7 6\n")
        # 4-полевые строки разделов (старые ядра) не годятся для await
        assert "sda1" not in stats


# ---------------------------------------------------------------------------
# resolve_block_name
# ---------------------------------------------------------------------------

class TestResolveBlockName:
    def test_plain_disk(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        assert io_latency.resolve_block_name("/dev/sda", stats) == "sda"

    def test_sd_partition_falls_back_to_disk(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        # sda2 в выборке нет -> родительский sda
        assert io_latency.resolve_block_name("/dev/sda2", stats) == "sda"

    def test_nvme_partition_falls_back_to_disk(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        assert (
            io_latency.resolve_block_name("/dev/nvme0n1p7", stats) == "nvme0n1"
        )

    def test_unknown_device(self):
        from core import io_latency
        stats = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        assert io_latency.resolve_block_name("/dev/mmcblk9", stats) is None


# ---------------------------------------------------------------------------
# await_between
# ---------------------------------------------------------------------------

class TestAwaitBetween:
    def test_average_ms_per_io(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)["sda"]
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP2)["sda"]
        assert io_latency.await_between(s1, s2) == 75.0

    def test_no_io_returns_none(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)["loop0"]
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP2)["loop0"]
        assert io_latency.await_between(s1, s2) is None

    def test_counter_reset_returns_none(self):
        """Счётчики монотонны; сброс (переподключение диска) -> нет оценки."""
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP2)["sda"]
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP1)["sda"]
        assert io_latency.await_between(s1, s2) is None


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------

class TestClassify:
    def test_hdd_slow_over_100ms(self):
        from core import io_latency
        assert io_latency.classify(150.0, rotational=True) == "slow"
        assert io_latency.classify(100.1, rotational=True) == "slow"

    def test_hdd_fast_at_threshold(self):
        from core import io_latency
        assert io_latency.classify(100.0, rotational=True) == "fast"
        assert io_latency.classify(5.0, rotational=True) == "fast"

    def test_ssd_slow_over_20ms(self):
        from core import io_latency
        assert io_latency.classify(21.0, rotational=False) == "slow"

    def test_ssd_fast_at_threshold(self):
        from core import io_latency
        assert io_latency.classify(20.0, rotational=False) == "fast"

    def test_unknown_when_no_data(self):
        from core import io_latency
        assert io_latency.classify(None, rotational=True) == "unknown"
        assert io_latency.classify(50.0, rotational=None) == "unknown"


# ---------------------------------------------------------------------------
# is_rotational (sysfs из tmp-дерева — реальный /sys не читаем)
# ---------------------------------------------------------------------------

class TestIsRotational:
    def test_reads_rotational_flag(self, tmp_path):
        from core import io_latency
        q = tmp_path / "block" / "sda" / "queue"
        q.mkdir(parents=True)
        (q / "rotational").write_text("1\n")
        assert io_latency.is_rotational("sda", sysfs_root=tmp_path) is True

    def test_zero_means_ssd(self, tmp_path):
        from core import io_latency
        q = tmp_path / "block" / "nvme0n1" / "queue"
        q.mkdir(parents=True)
        (q / "rotational").write_text("0\n")
        assert io_latency.is_rotational("nvme0n1", sysfs_root=tmp_path) is False

    def test_missing_sysfs_returns_none(self, tmp_path):
        from core import io_latency
        assert io_latency.is_rotational("sda", sysfs_root=tmp_path) is None


# ---------------------------------------------------------------------------
# assess — два снимка + тип диска -> вердикт
# ---------------------------------------------------------------------------

class TestAssess:
    def test_hdd_75ms_is_fast(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP2)
        result = io_latency.assess(s1, s2, "/dev/sda", rotational=True)
        assert result.verdict == "fast"
        assert result.await_ms == 75.0

    def test_ssd_75ms_is_slow(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP2)
        result = io_latency.assess(s1, s2, "/dev/sda", rotational=False)
        assert result.verdict == "slow"
        assert result.await_ms == 75.0

    def test_missing_device_unknown(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP2)
        result = io_latency.assess(s1, s2, "/dev/sdb", rotational=True)
        assert result.verdict == "unknown"
        assert result.await_ms is None

    def test_device_gone_between_samples(self):
        from core import io_latency
        s1 = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        s2 = io_latency.parse_diskstats(DISKSTATS_SNAP1)
        del s2["sda"]
        result = io_latency.assess(s1, s2, "/dev/sda", rotational=True)
        assert result.verdict == "unknown"


# ---------------------------------------------------------------------------
# DiskstatsSampler — чтение из файлов по инъектируемым путям
# ---------------------------------------------------------------------------

class TestDiskstatsSampler:
    def test_sample_reads_file(self, tmp_path):
        from core import io_latency
        f = tmp_path / "diskstats"
        f.write_text(DISKSTATS_SNAP1)
        sampler = io_latency.DiskstatsSampler(
            diskstats_path=f, sysfs_root=tmp_path
        )
        stats = sampler.sample()
        assert stats["sda"].reads_completed == 1000

    def test_sampler_rotational(self, tmp_path):
        from core import io_latency
        q = tmp_path / "block" / "sda" / "queue"
        q.mkdir(parents=True)
        (q / "rotational").write_text("1\n")
        sampler = io_latency.DiskstatsSampler(
            diskstats_path=tmp_path / "diskstats", sysfs_root=tmp_path
        )
        assert sampler.is_rotational("sda") is True
