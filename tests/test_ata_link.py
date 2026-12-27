"""ATA-линк/E2E-диагностика: sysfs-маппинг + helper-команды."""

from __future__ import annotations

import importlib.util
import json
import os
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core import ata_link


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_ata", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_ata_link")


# ---------------------------------------------------------------------------
# core/ata_link.py
# ---------------------------------------------------------------------------

def test_ata_index_parses_realpath(monkeypatch):
    monkeypatch.setattr(
        ata_link.os.path, "realpath",
        lambda p: "/sys/devices/pci0000:00/ata7/host6/target6:0:0/"
                  "6:0:0:0/block/sda")
    assert ata_link.ata_index("/dev/sda") == "7"


def test_ata_index_none_for_nvme(monkeypatch):
    monkeypatch.setattr(
        ata_link.os.path, "realpath",
        lambda p: "/sys/devices/pci0000:00/nvme/nvme0/nvme0n1")
    assert ata_link.ata_index("/dev/nvme0n1") is None


def test_link_path_direct_match(monkeypatch, tmp_path):
    monkeypatch.setattr(ata_link, "ata_index", lambda d: "7")
    link_dir = tmp_path / "link7"
    link_dir.mkdir()
    monkeypatch.setattr(ata_link, "_SYS_ATA_LINK", tmp_path)
    assert ata_link.link_path("/dev/sda") == link_dir


def test_link_path_fallback_scans_devices(monkeypatch, tmp_path):
    """PMP-случай: индекс линка не совпадает с ataN — ищем по device path."""
    monkeypatch.setattr(ata_link, "ata_index", lambda d: "7")
    link_dir = tmp_path / "link3"
    (link_dir / "device").mkdir(parents=True)
    monkeypatch.setattr(ata_link, "_SYS_ATA_LINK", tmp_path)
    monkeypatch.setattr(
        ata_link.os.path, "realpath",
        lambda p: "/sys/devices/ata7/link3" if str(p).endswith("link3/device")
                  else str(p))
    assert ata_link.link_path("/dev/sda") == link_dir


def test_link_path_none_when_no_ata(monkeypatch):
    monkeypatch.setattr(ata_link, "ata_index", lambda d: None)
    assert ata_link.link_path("/dev/nvme0n1") is None


def test_link_info_collects_fields(monkeypatch, tmp_path):
    monkeypatch.setattr(ata_link, "ata_index", lambda d: "7")
    link_dir = tmp_path / "link7"
    link_dir.mkdir()
    (link_dir / "sata_spd").write_text("6.0 Gbps\n")
    (link_dir / "sata_spd_limit").write_text("6.0\n")
    (link_dir / "hw_sata_spd_limit").write_text("6.0\n")
    monkeypatch.setattr(ata_link, "link_path", lambda d: link_dir)

    def fake_read(path):
        text = {
            "queue_depth": "32",
            "sata_spd": "6.0 Gbps",
            "sata_spd_limit": "6.0",
            "hw_sata_spd_limit": "6.0",
        }.get(Path(path).name)
        return text
    # _read_text сам читает tmp-файлы; queue_depth — по имени файла.
    real_read = ata_link._read_text
    monkeypatch.setattr(
        ata_link, "_read_text",
        lambda p: fake_read(p) if Path(p).name == "queue_depth" else real_read(p))
    info = ata_link.link_info("/dev/sda")
    assert info["ata"] == "7"
    assert info["link"] == "link7"
    assert info["speed"] == "6.0 Gbps"
    assert info["queue_depth"] == 32


# ---------------------------------------------------------------------------
# helper: фильтр строк ядра
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Dec 23 kernel: ata7.00: failed command: READ FPDMA QUEUED",
    "Dec 23 kernel: ata7.00: exception Emask 0x10 SAct 0x1 SErr 0x400100",
    "Dec 23 kernel: ata7: hard resetting link",
    "Dec 23 kernel: ata7.00: qc timeout (cmd 0x60)",
    "Dec 23 kernel: ata7.00: SError: { PHYRdyChg CommWake 10B8B }",
])
def test_ata_error_line_positive(line):
    assert _HELPER._is_ata_error_line(line)


@pytest.mark.parametrize("line", [
    "Dec 23 kernel: ata7.00: configured for UDMA/133",
    "Dec 23 kernel: ata7: SATA link up 6.0 Gbps (SStatus 133 SControl 300)",
    "Dec 23 kernel: EXT4-fs (sda1): mounted filesystem",
    "Dec 23 kernel: random normal line without markers",
])
def test_ata_error_line_negative(line):
    assert not _HELPER._is_ata_error_line(line)


# ---------------------------------------------------------------------------
# helper: ata-error-scan
# ---------------------------------------------------------------------------

_JOURNAL = "\n".join([
    "2026-12-23T01:00 kernel: ata7: SATA link up 6.0 Gbps",
    "2026-12-23T01:01 kernel: ata7.00: failed command: READ FPDMA QUEUED",
    "2026-12-23T01:02 kernel: ata7: hard resetting link",
    "2026-12-23T01:03 kernel: ata10.00: failed command: WRITE FPDMA QUEUED",
    "2026-12-23T01:04 kernel: normal unrelated line",
])


def _run_cmd(cmd_fn, *args, **kwargs):
    with patch("sys.stdout") as mock_stdout:
        out = []
        mock_stdout.write = lambda s: out.append(s)
        rc = cmd_fn(*args, **kwargs)
    return rc, json.loads("".join(out))


def test_ata_error_scan_filters_and_maps_port(monkeypatch):
    proc = MagicMock(returncode=0, stdout=_JOURNAL, stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", lambda *a, **kw: proc)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_ata_index_for_device", lambda d: "7")

    rc, res = _run_cmd(_HELPER._cmd_ata_error_scan, "/dev/sda", _log())
    assert rc == 0 and res["ok"]
    assert res["source"] == "journalctl"
    assert res["count"] == 3  # link-up не попал
    assert res["ata"] == "7"
    # device_errors — только строки ata7 (ошибка ata10 не наша)
    assert len(res["device_errors"]) == 2
    assert all("ata7" in ln for ln in res["device_errors"])


def test_ata_error_scan_dmesg_fallback(monkeypatch):
    calls = iter([
        FileNotFoundError("journalctl"),
        MagicMock(returncode=0, stdout="ata7: hard resetting link", stderr=""),
    ])
    def fake_run(*a, **kw):
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(_HELPER.subprocess, "run", fake_run)
    rc, res = _run_cmd(_HELPER._cmd_ata_error_scan, None, _log())
    assert rc == 0 and res["source"] == "dmesg"
    assert res["count"] == 1


def test_ata_error_scan_device_errors_survive_truncation(monkeypatch):
    """Ошибки выбранного порта не вытесняются чужими при обрезке журнала."""
    lines = (["ata7.00: failed command: READ FPDMA QUEUED"]
             + [f"ata10.00: failed command: WRITE FPDMA QUEUED #{i}"
                for i in range(60)])
    proc = MagicMock(returncode=0, stdout="\n".join(lines), stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", lambda *a, **kw: proc)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_ata_index_for_device", lambda d: "7")

    rc, res = _run_cmd(_HELPER._cmd_ata_error_scan, "/dev/sda", _log())
    assert res["ok"]
    assert res["count"] == 61 and res["truncated"]
    assert len(res["errors"]) == 50
    # Главное: единственная ошибка ata7 найдена, хотя общий список её отрезал
    assert len(res["device_errors"]) == 1
    assert "ata7" in res["device_errors"][0]


# ---------------------------------------------------------------------------
# helper: queue-depth-set
# ---------------------------------------------------------------------------


def test_queue_depth_set_rejects_bounds(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    rc, res = _run_cmd(_HELPER._cmd_queue_depth_set, "/dev/sda", 0, _log())
    assert res["error"] == "invalid_depth"
    rc, res = _run_cmd(_HELPER._cmd_queue_depth_set, "/dev/sda", 64, _log())
    assert res["error"] == "invalid_depth"


def test_queue_depth_set_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(_HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log())
    assert res["ok"] and res["prev_depth"] == 32
    assert (qd / "queue_depth").read_text() == "1"

# ---------------------------------------------------------------------------
# helper: seek-scan
# ---------------------------------------------------------------------------

def test_seek_scan_rejects_partition(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: True)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan, "/dev/sda1", "butterfly", 100, _log())
    assert rc == 2 and out["error"] == "invalid_device"


def test_seek_scan_rejects_bad_pattern(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan, "/dev/sda", "spiral", 100, _log())
    assert rc == 2 and out["error"] == "invalid_pattern"


def test_seek_scan_size_unknown(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: 0 if rel == "size" else 512)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan, "/dev/sda", "random", 100, _log())
    assert rc == 2 and out["error"] == "size_unknown"


def test_seek_scan_collects_latency(monkeypatch, tmp_path):
    """Имитация устройства: preadv по заготовленной карте задержек."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    sizes = {"queue/logical_block_size": 512, "size": 10000}
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: sizes.get(rel, default))
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 42)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    times = iter([i * 0.01 for i in range(400)])
    monkeypatch.setattr(_HELPER.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(_HELPER.os, "preadv", lambda fd, b, off: 512)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan, "/dev/sda", "butterfly", 100, _log())
    assert rc == 0 and out["ok"]
    assert out["count"] == 100 and out["errors"] == 0
    assert out["min_ms"] <= out["p50_ms"] <= out["max_ms"]


# ---------------------------------------------------------------------------
# helper: aam-get / aam-set
# ---------------------------------------------------------------------------

def test_aam_parse_level():
    assert _HELPER._parse_hdparm_acoustic(
        " acoustic_management = 128 (quiet)") == 128
    assert _HELPER._parse_hdparm_acoustic("no aam here") is None


def test_aam_get_not_supported(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    proc = MagicMock(returncode=1,
                     stdout="/dev/sda:\n acoustic management: not supported",
                     stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", lambda *a, **k: proc)
    rc, out = _run_cmd(_HELPER._cmd_aam_get, "/dev/sda", _log())
    assert out["level"] is None


def test_aam_set_rejects_level(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    rc, out = _run_cmd(_HELPER._cmd_aam_set, "/dev/sda", 500, _log())
    assert rc == 2 and out["error"] == "invalid_level"


def test_aam_set_calls_hdparm(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    calls = []
    proc = MagicMock(returncode=0, stdout=" setting acoustic_management to 254",
                     stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run",
                        lambda cmd, **k: (calls.append(cmd), proc)[1])
    rc, out = _run_cmd(_HELPER._cmd_aam_set, "/dev/sda", 254, _log())
    assert rc == 0 and out["ok"] and out["level"] == 254
    assert calls[0][:2] == ["hdparm", "-M"] and "254" in calls[0]


# ---------------------------------------------------------------------------
# helper: drive-areas-info
# ---------------------------------------------------------------------------

_HDPARM_N = ("/dev/sda:\n max sectors   = 1000/2000, HPA is enabled\n")
_HDPARM_I = ("/dev/sda:\nSecurity:\n\tMaster password revision code = 65534\n"
             "\tsupported\n\tnot\tenabled\n\tnot\tlocked\n\tfrozen\n")


def test_drive_areas_parses_hpa_and_security(monkeypatch):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    def run(cmd, **kw):
        if "-N" in cmd:
            return MagicMock(returncode=0, stdout=_HDPARM_N, stderr="")
        if "-I" in cmd:
            return MagicMock(returncode=0, stdout=_HDPARM_I, stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", run)
    rc, out = _run_cmd(_HELPER._cmd_drive_areas_info, "/dev/sda", _log())
    assert rc == 0 and out["ok"]
    assert out["hpa"]["enabled"] and out["hpa"]["max_current"] == 1000
    assert out["security"]["supported"] and out["security"]["frozen"]
    assert not out["security"]["locked"]


# ---------------------------------------------------------------------------
# helper: refresh-run
# ---------------------------------------------------------------------------

def test_scan_slow_blocks_filters(tmp_path, monkeypatch):
    scan = tmp_path / "sda.S1.ndjson"
    scan.write_text("\n".join([
        json.dumps({"kind": "meta", "serial": "S1"}),
        json.dumps({"kind": "block", "lba": 0, "ms": 3.0}),
        json.dumps({"kind": "block", "lba": 2048, "ms": 200.0}),
        json.dumps({"kind": "block", "lba": 4096, "error": "EIO"}),
        json.dumps({"kind": "block", "lba": 6144, "ms": 160.0}),
        json.dumps({"kind": "done"}),
    ]), encoding="utf-8")
    monkeypatch.setattr(_HELPER, "_surface_result_path", lambda d, s: scan)
    slow = _HELPER._scan_slow_blocks("/dev/sda", "S1", 150.0)
    assert slow == [2048, 6144]


def _refresh_env(monkeypatch, tmp_path, serial="S1", mounts=None,
                 usb=False, smart_serial="S1"):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_device_op_lock_path",
                        lambda d: tmp_path / "op.lock")
    monkeypatch.setattr(_HELPER, "_refresh_run_lock_path",
                        lambda: tmp_path / "refresh.run.lock")
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl",
                        lambda d: smart_serial)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: usb)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device",
                        lambda d: list(mounts or []))
    monkeypatch.setattr(_HELPER, "_surface_result_path",
                        lambda d, s: tmp_path / "scan.ndjson")
    monkeypatch.setattr(_HELPER, "_refresh_result_path",
                        lambda d, s: tmp_path / "refresh.ndjson")
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: {
                            "queue/logical_block_size": 512,
                            "size": 100000}.get(rel, default))


def test_refresh_refuses_mounted(monkeypatch, tmp_path):
    _refresh_env(monkeypatch, tmp_path, mounts=["/mnt/x"])
    (tmp_path / "scan.ndjson").write_text(
        json.dumps({"kind": "block", "lba": 0, "ms": 300}) + "\n")
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 2 and out["error"] == "device_mounted"


def test_refresh_refuses_usb(monkeypatch, tmp_path):
    _refresh_env(monkeypatch, tmp_path, usb=True)
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 2 and out["error"] == "usb_bridge"


def test_refresh_serial_mismatch(monkeypatch, tmp_path):
    _refresh_env(monkeypatch, tmp_path, smart_serial="OTHER")
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 2 and out["error"] == "serial_mismatch"


def test_refresh_no_slow_blocks(monkeypatch, tmp_path):
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text(
        json.dumps({"kind": "block", "lba": 0, "ms": 5}) + "\n")
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 2 and out["error"] == "no_slow_blocks"


def test_refresh_rewrites_blocks(monkeypatch, tmp_path):
    """Счастливый путь: pread→pwrite тех же данных по каждому медленному
    блоку; журнал refresh.ndjson с done-сводкой."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text("\n".join([
        json.dumps({"kind": "meta", "serial": "S1"}),
        json.dumps({"kind": "block", "lba": 0, "ms": 200.0}),
        json.dumps({"kind": "block", "lba": 2048, "ms": 180.0}),
    ]) + "\n", encoding="utf-8")
    writes = []
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.os, "fsync", lambda fd: None)
    monkeypatch.setattr(
        _HELPER.os, "preadv",
        lambda fd, bufs, off: buffers_bytes(bufs))
    monkeypatch.setattr(
        _HELPER.os, "pwritev",
        lambda fd, bufs, off: (writes.append(off), buffers_bytes(bufs))[1])
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 0 and out["ok"]
    assert out["refreshed"] == 2 and out["failed"] == 0
    assert writes == [0, 2048 * 512]
    lines = (tmp_path / "refresh.ndjson").read_text().splitlines()
    kinds = [json.loads(l)["kind"] for l in lines]
    assert kinds[0] == "meta" and kinds[-1] == "done"


def buffers_bytes(bufs):
    return sum(len(b) for b in bufs)


def test_refresh_aborts_when_mount_appears(monkeypatch, tmp_path):
    """Раздел подмонтировали в середине прогона — запись останавливается."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text("\n".join([
        json.dumps({"kind": "meta", "serial": "S1"}),
        json.dumps({"kind": "block", "lba": 0, "ms": 200.0}),
        json.dumps({"kind": "block", "lba": 2048, "ms": 200.0}),
    ]) + "\n", encoding="utf-8")
    state = {"mounted": False}
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device",
                        lambda d: ["/mnt/x"] if state["mounted"] else [])
    writes = []
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.os, "fsync", lambda fd: None)
    def fake_preadv(fd, bufs, off):
        state["mounted"] = True  # монтирование появилось после 1-го чтения
        return buffers_bytes(bufs)
    monkeypatch.setattr(_HELPER.os, "preadv", fake_preadv)
    monkeypatch.setattr(
        _HELPER.os, "pwritev",
        lambda fd, bufs, off: (writes.append(off), buffers_bytes(bufs))[1])
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert out["aborted"] is True
    assert writes == []  # ни один блок не записан поверх свежих данных ФС


def test_refresh_flush_failure_reported(monkeypatch, tmp_path):
    """Ошибка fsync → ok=False/flush_failed: «успех» без гарантии
    durability недопустим."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text(
        json.dumps({"kind": "meta", "serial": "S1"}) + "\n" +
        json.dumps({"kind": "block", "lba": 0, "ms": 200.0}) + "\n")
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.os, "preadv",
                        lambda fd, bufs, off: buffers_bytes(bufs))
    monkeypatch.setattr(_HELPER.os, "pwritev",
                        lambda fd, bufs, off: buffers_bytes(bufs))
    def boom(fd):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(_HELPER.os, "fsync", boom)
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 3 and not out["ok"] and out["error"] == "flush_failed"
    assert out["refreshed"] == 1  # записи сделаны, но durability не гарантирована


def test_seek_butterfly_alternates_ends(monkeypatch):
    """Паттерн читает поочерёдно начало и конец диска, сходясь к
    середине; позиции выровнены по размеру логического блока."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    sizes = {"queue/logical_block_size": 4096, "size": 10000}
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: sizes.get(rel, default))
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 42)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    times = iter([i * 0.01 for i in range(400)])
    monkeypatch.setattr(_HELPER.time, "monotonic", lambda: next(times))
    offsets = []
    def fake_preadv(fd, bufs, off):
        offsets.append(off)
        return buffers_bytes(bufs)
    monkeypatch.setattr(_HELPER.os, "preadv", fake_preadv)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan,
                       "/dev/sda", "butterfly", 10, _log())
    assert rc == 0
    blk = 4096
    last_blk = 10000 // 8 - 1
    last = last_blk * blk
    half = last_blk // 2 * blk
    # чередование: чётные — от начала вглубь до середины,
    # нечётные — от конца вглубь до середины; стороны не пересекаются
    evens = [offsets[i] for i in range(0, 10, 2)]
    odds = [offsets[i] for i in range(1, 10, 2)]
    assert evens == sorted(evens)
    assert odds == sorted(odds, reverse=True)
    assert evens[0] == 0 and odds[0] == last
    assert max(evens) <= half and min(odds) >= half
    # расстояние между парами не возрастает — головки сходятся
    gaps = [o - e for e, o in zip(evens, odds)]
    assert gaps == sorted(gaps, reverse=True)
    assert all(o % blk == 0 for o in offsets)  # 4Kn-выравнивание


def test_seek_insufficient_samples_rejected(monkeypatch):
    """Больше половины чтений упало — статистика недостоверна."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    sizes = {"queue/logical_block_size": 512, "size": 10000}
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: sizes.get(rel, default))
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 42)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.time, "monotonic",
                        (lambda g=iter(range(100)): lambda: next(g) * 0.01)())
    n_calls = {"n": 0}
    def flaky(fd, bufs, off):
        n_calls["n"] += 1
        if n_calls["n"] > 3:
            raise OSError(5, "EIO")
        return buffers_bytes(bufs)
    monkeypatch.setattr(_HELPER.os, "preadv", flaky)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan,
                       "/dev/sda", "random", 10, _log())
    assert rc == 3 and out["error"] == "insufficient_samples"


def test_security_expired_with_colon(monkeypatch):
    """hdparm печатает `expired: security count` — двоеточие должно
    давать True; `not expired` — False."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    ident = ("/dev/sda:\nSecurity:\n\tsupported\n\tenabled\n"
             "\tnot\tlocked\n\tnot\tfrozen\n\texpired: security count\n")
    def run(cmd, **kw):
        if "-I" in cmd:
            return MagicMock(returncode=0, stdout=ident, stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", run)
    rc, out = _run_cmd(_HELPER._cmd_drive_areas_info, "/dev/sda", _log())
    assert out["security"]["expired"] is True
    assert out["security"]["locked"] is False
    ident_neg = ident.replace("\texpired:", "\tnot\texpired:")
    def run2(cmd, **kw):
        if "-I" in cmd:
            return MagicMock(returncode=0, stdout=ident_neg, stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")
    monkeypatch.setattr(_HELPER.subprocess, "run", run2)
    rc, out = _run_cmd(_HELPER._cmd_drive_areas_info, "/dev/sda", _log())
    assert out["security"]["expired"] is False


def test_seek_odd_count_boundary(monkeypatch):
    """count=11, пять успехов и шесть ошибок → insufficient_samples
    (порог округляется вверх)."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    sizes = {"queue/logical_block_size": 512, "size": 10000}
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda d, rel, default: sizes.get(rel, default))
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 42)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.time, "monotonic",
                        (lambda g=iter(range(200)): lambda: next(g) * 0.01)())
    n_calls = {"n": 0}
    def flaky(fd, bufs, off):
        n_calls["n"] += 1
        if n_calls["n"] > 5:
            raise OSError(5, "EIO")
        return buffers_bytes(bufs)
    monkeypatch.setattr(_HELPER.os, "preadv", flaky)
    rc, out = _run_cmd(_HELPER._cmd_seek_scan,
                       "/dev/sda", "random", 11, _log())
    assert rc == 3 and out["error"] == "insufficient_samples"


def test_refresh_exclusive_open_blocks_mounted(monkeypatch, tmp_path):
    """EBUSY на O_EXCL-open → device_busy (устройство занято/смонтировано)."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text(
        json.dumps({"kind": "block", "lba": 0, "ms": 300}) + "\n")
    real_open = _HELPER.os.open
    def busy_open(path, *a, **k):
        if path == "/dev/sda":
            raise OSError(16, "Device or resource busy")
        return real_open(path, *a, **k)
    monkeypatch.setattr(_HELPER.os, "open", busy_open)
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 3 and out["error"] == "device_busy"


def test_refresh_refused_keeps_running_session(monkeypatch, tmp_path):
    """Отказанный прогон (device_busy) не должен стирать session-файл
    работающего refresh — иначе refresh-stop скажет no_running_refresh
    при живой записи."""
    import fcntl as _fcntl
    import os as _os
    _refresh_env(monkeypatch, tmp_path)
    sess = tmp_path / "refresh.session.json"
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sess)
    sess.write_text(json.dumps({"pid": 4242, "start_ticks": 1,
                                "device": "/dev/sda", "serial": "S1"}))
    held = _os.open(tmp_path / "op.lock", _os.O_RDWR | _os.O_CREAT, 0o600)
    _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    try:
        rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                           "/dev/sda", "S1", 150.0, 500, False, _log())
        assert rc == 2 and out["error"] == "device_busy"
    finally:
        _fcntl.flock(held, _fcntl.LOCK_UN)
        _os.close(held)
    assert json.loads(sess.read_text())["pid"] == 4242


def test_refresh_busy_keeps_running_session(monkeypatch, tmp_path):
    """То же для refresh_busy — отказ на глобальном локе тоже не трогает
    чужой session-дескриптор."""
    import fcntl as _fcntl
    import os as _os
    _refresh_env(monkeypatch, tmp_path)
    sess = tmp_path / "refresh.session.json"
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sess)
    sess.write_text(json.dumps({"pid": 4242, "start_ticks": 1,
                                "device": "/dev/sda", "serial": "S1"}))
    held = _os.open(tmp_path / "refresh.run.lock",
                    _os.O_RDWR | _os.O_CREAT, 0o600)
    _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    try:
        rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                           "/dev/sda", "S1", 150.0, 500, False, _log())
        assert rc == 2 and out["error"] == "refresh_busy"
    finally:
        _fcntl.flock(held, _fcntl.LOCK_UN)
        _os.close(held)
    assert json.loads(sess.read_text())["pid"] == 4242


def test_refresh_rechecks_serial_after_excl_open(monkeypatch, tmp_path):
    """Подмена диска между первичной проверкой S/N и эксклюзивным open:
    серийник перепроверяется после захвата fd, до первой записи."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text(
        json.dumps({"kind": "block", "lba": 0, "ms": 300}) + "\n")
    serials = iter(["S1", "OTHER"])
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl",
                        lambda d: next(serials))
    writes = []
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(
        _HELPER.os, "pwritev",
        lambda fd, bufs, off: (writes.append(off), 0)[1])
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 2 and out["error"] == "serial_mismatch"
    assert not writes


def test_refresh_stop_refuses_foreign_token(monkeypatch, tmp_path):
    """Отложенный stop с токеном прошлого прогона: новый refresh (другой
    токен в session-маркере) SIGTERM не получает."""
    _refresh_env(monkeypatch, tmp_path)
    sess = tmp_path / "refresh.session.json"
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sess)
    sess.write_text(json.dumps({"pid": 999, "token": "tok_B",
                                "start_ticks": 1}))
    killed = []
    monkeypatch.setattr(
        _HELPER.os, "kill", lambda pid, sig: killed.append(pid))
    import functools
    rc, out = _run_cmd(
        functools.partial(_HELPER._cmd_refresh_stop, expect_token="tok_A"),
        _log())
    assert out["error"] == "stale_session"
    assert not killed


def test_refresh_session_carries_run_token(monkeypatch, tmp_path):
    """refresh-run пишет токен вызова в session-маркер — отложенный стоп
    может привязаться именно к этому прогону."""
    _refresh_env(monkeypatch, tmp_path)
    sess = tmp_path / "refresh.session.json"
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sess)
    import os as _os
    assert _HELPER._write_refresh_session(
        pid=_os.getpid(), device="/dev/sda", serial="S1", token="tok_X")
    data = json.loads(
        (tmp_path / "refresh.session.json").read_text())
    assert data["token"] == "tok_X"


def test_queue_depth_set_refuses_diskseq_mismatch(monkeypatch, tmp_path):
    """Замена диска в окне pkexec-авторизации: diskseq в пиненном
    sysfs-объекте не совпал с ожидаемым — запись запрещена."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    (tmp_path / "sda" / "diskseq").write_text("7\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_diskseq="999")
    assert rc == 2 and res["error"] == "device_changed"
    assert (qd / "queue_depth").read_text() == "32\n"


def test_queue_depth_set_diskseq_match_writes(monkeypatch, tmp_path):
    """diskseq совпал — пиненная запись проходит."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    (tmp_path / "sda" / "diskseq").write_text("7\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_diskseq="7")
    assert res["ok"] and (qd / "queue_depth").read_text() == "1"


def test_queue_depth_set_no_diskseq_in_sysfs_refuses(monkeypatch, tmp_path):
    """Ядро <5.14: sysfs без diskseq — идентичность непроверяема,
    отказ cannot_verify_identity (а не молчаливая запись)."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_diskseq="7")
    assert rc == 2 and res["error"] == "cannot_verify_identity"


def test_queue_depth_set_serial_via_sysfs(monkeypatch, tmp_path):
    """Серийник сверяется через пиненный sysfs (device/serial), а не
    smartctl по изменчивому имени /dev/sdX."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    (qd / "serial").write_text("S3Z9NB0K123456\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_serial="S3Z9NB0K123456")
    assert res["ok"] and (qd / "queue_depth").read_text() == "1"


def test_queue_depth_set_serial_mismatch_refuses(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    (qd / "serial").write_text("OTHER_SERIAL\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_serial="S3Z9NB0K123456")
    assert rc == 2 and res["error"] == "serial_mismatch"
    assert (qd / "queue_depth").read_text() == "32\n"


def test_queue_depth_set_empty_serial_refuses(monkeypatch, tmp_path):
    """Пустой/пробельный expected_serial не должен проходить подстрокой —
    явный отказ cannot_verify_identity."""
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    qd = tmp_path / "sda" / "device"
    qd.mkdir(parents=True)
    (qd / "queue_depth").write_text("32\n")
    (qd / "serial").write_text("S3Z9NB0K123456\n")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path)
    rc, res = _run_cmd(
        _HELPER._cmd_queue_depth_set, "/dev/sda", 1, _log(),
        expected_serial="   ")
    assert rc == 2 and res["error"] == "cannot_verify_identity"
    assert (qd / "queue_depth").read_text() == "32\n"


def test_refresh_rereads_and_counts_still_slow(monkeypatch, tmp_path):
    """После записи блоки перечитываются; медленный попадает в still_slow,
    а сначала диск читает в стороне, чтобы вытеснить кэш."""
    _refresh_env(monkeypatch, tmp_path)
    (tmp_path / "scan.ndjson").write_text("\n".join([
        json.dumps({"kind": "block", "lba": 0, "ms": 200.0}),
        json.dumps({"kind": "block", "lba": 2048, "ms": 180.0}),
    ]) + "\n", encoding="utf-8")
    os.utime(tmp_path / "scan.ndjson", (1000, 1000))
    clock = {"t": 0.0}
    state = {"synced": False}
    reads = []

    def fake_read(fd, bufs, off):
        if state["synced"]:
            reads.append(off)
            clock["t"] += 0.5 if off == 2048 * 512 else 0.01
        return buffers_bytes(bufs)

    monkeypatch.setattr(_HELPER.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(_HELPER.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(_HELPER.os, "close", lambda fd: None)
    monkeypatch.setattr(_HELPER.os, "fsync",
                        lambda fd: state.update(synced=True))
    monkeypatch.setattr(_HELPER.os, "preadv", fake_read)
    monkeypatch.setattr(_HELPER.os, "pwritev",
                        lambda fd, bufs, off: buffers_bytes(bufs))
    rc, out = _run_cmd(_HELPER._cmd_refresh_run,
                       "/dev/sda", "S1", 150.0, 500, False, _log())
    assert rc == 0 and out["refreshed"] == 2 and out["still_slow"] == 1
    assert reads[-2:] == [0, 2048 * 512] and len(reads) > 2
    # Новые замеры дописаны в результат скана: повторное освежение и карта
    # видят только оставшийся медленным блок. Дата проверки прежняя.
    scan = tmp_path / "scan.ndjson"
    assert [json.loads(x) for x in scan.read_text().splitlines()][2:] == [
        {"kind": "recheck", "lba": 0, "ms": 10.0},
        {"kind": "recheck", "lba": 2048, "ms": 500.0}]
    assert _HELPER._scan_slow_blocks("/dev/sda", "S1", 150.0) == [2048]
    assert scan.stat().st_mtime == 1000
