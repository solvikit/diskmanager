"""Unit tests for helper surface-scan commands (W1.3)."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_surface", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_surface_scan")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def test_surface_scan_start_rejects_partition():
    rc, payload = _capture_emit(
        _HELPER._cmd_surface_scan_start, "/dev/sda1", "S1", _log()
    )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "invalid_device"


def test_surface_scan_start_allows_non_system_mount():
    """Read-only скан пропускает несистемный маунт — доходит до serial-проверки."""
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/media/user/DATA1"}]
    # serial mismatch — ранний выход до Popen: ничего не порождаем в тесте.
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts),          patch.object(_HELPER, "_device_serial_smartctl", return_value="OTHER"):
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_scan_start, "/dev/sdb", "S1", _log()
        )
    assert rc == 2
    assert payload["error"] == "serial_mismatch"


def test_surface_scan_start_blocks_system_mount():
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/"}]
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts):
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_scan_start, "/dev/sdb", "S1", _log()
        )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "system_mount_blocked"


def test_surface_scan_start_rejects_serial_mismatch():
    smart_json = json.dumps({"serial_number": "REAL-SERIAL"})
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=smart_json, stderr="")
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_scan_start, "/dev/sda", "WRONG-SERIAL", _log()
        )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "serial_mismatch"


def test_surface_scan_loop_regular_file(tmp_path, monkeypatch):
    fake = tmp_path / "disk.bin"
    size_bytes = 64 * 1024
    fake.write_bytes(b"\0" * size_bytes)

    # O_DIRECT does not work on tmpfs — drop the flag for the test.
    monkeypatch.setattr(_HELPER.os, "O_DIRECT", 0, raising=False)
    sysfs = {"queue/logical_block_size": 512, "size": size_bytes // 512}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )

    out = io.StringIO()
    _HELPER._surface_scan_loop(str(fake), out, block_sectors=8)

    records = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(records) == size_bytes // (8 * 512)
    assert all(r["kind"] == "block" and "error" not in r and "ms" in r for r in records)
    assert [r["lba"] for r in records] == list(range(0, size_bytes // 512, 8))


def test_surface_scan_loop_short_read_is_error(tmp_path, monkeypatch):
    """preadv returning fewer bytes than expected must not count as a good block."""
    fake = tmp_path / "disk.bin"
    fake.write_bytes(b"\0" * 64 * 1024)
    monkeypatch.setattr(_HELPER.os, "O_DIRECT", 0, raising=False)
    sysfs = {"queue/logical_block_size": 512, "size": 128}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )
    monkeypatch.setattr(_HELPER.os, "preadv", lambda fd, buffers, offset: 0)

    out = io.StringIO()
    _HELPER._surface_scan_loop(str(fake), out, block_sectors=8)

    records = [json.loads(line) for line in out.getvalue().splitlines()]
    blocks = [r for r in records if r["kind"] == "block"]
    sectors = [r for r in records if r["kind"] == "sector"]
    assert blocks and all("error" in r for r in blocks)
    assert sectors and all("error" in r for r in sectors)


def test_surface_scan_loop_partial_tail_ok(tmp_path, monkeypatch):
    """A legitimately short read at the very end of the device is not an error."""
    fake = tmp_path / "disk.bin"
    fake.write_bytes(b"\0" * 10 * 512)
    monkeypatch.setattr(_HELPER.os, "O_DIRECT", 0, raising=False)
    sysfs = {"queue/logical_block_size": 512, "size": 10}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )

    out = io.StringIO()
    _HELPER._surface_scan_loop(str(fake), out, block_sectors=8)

    records = [json.loads(line) for line in out.getvalue().splitlines()]
    assert all("error" not in r for r in records)
    assert [r["lba"] for r in records] == [0, 8]


def test_surface_scan_start_serializes_concurrent_starts(tmp_path, monkeypatch):
    """Two parallel starts must not both spawn workers (check+spawn under lock)."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_SESSION_FILE", tmp_path / "surface.session.json")
    monkeypatch.setattr(_HELPER, "_SURFACE_PID_FILE", tmp_path / "surface.pid")
    monkeypatch.setattr(
        _HELPER, "_SURFACE_LOCK_FILE", tmp_path / "surface.start.lock", raising=False
    )
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(
        _HELPER, "_system_mount_block", lambda d: (False, [])
    )
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl", lambda d: "S1")
    monkeypatch.setattr(_HELPER, "_verify_surface_session", lambda s: True)

    emitted, spawned = [], []
    monkeypatch.setattr(
        _HELPER, "_emit", lambda payload, code=0: emitted.append(payload) or code
    )

    class _FakeProc:
        pid = 424242

    def fake_popen(argv, **kw):
        time.sleep(0.3)  # widen the check->spawn window
        spawned.append(argv)
        return _FakeProc()

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)

    threads = [
        threading.Thread(
            target=_HELPER._cmd_surface_scan_start, args=("/dev/sda", "S1", _log())
        )
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(spawned) == 1
    assert sum(1 for p in emitted if p.get("ok")) == 1
    assert sum(1 for p in emitted if p.get("error") == "already_running") == 1


def test_surface_scan_run_fails_on_unknown_size(tmp_path, monkeypatch):
    """Unreadable/zero sysfs size must fail the scan instead of a fake success."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(
        _HELPER, "_check_fs_repair_mount_guard", lambda d: (True, None, [])
    )
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl", lambda d: "S1")
    monkeypatch.setattr(
        _HELPER,
        "_sysfs_int",
        lambda dev, rel, default: 0 if rel == "size" else 512,
    )

    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc != 0
    records = [
        json.loads(line)
        for line in (tmp_path / "sda.S1.ndjson").read_text().splitlines()
    ]
    assert any(r.get("kind") == "fatal" for r in records)
    assert not any(r.get("kind") == "done" for r in records)


def test_surface_scan_stop_refuses_foreign_session(tmp_path, monkeypatch):
    """Скан A завершился и начался B за время pkexec-авторизации: stop,
    привязанный к pid прошлой сессии, не должен слать SIGTERM новому прогону."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_SESSION_FILE",
                        tmp_path / "surface.session.json")
    monkeypatch.setattr(_HELPER, "_SURFACE_LOCK_FILE",
                        tmp_path / "surface.start.lock", raising=False)
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_verify_surface_session", lambda s: True)
    (tmp_path / "surface.session.json").write_text(
        json.dumps({"pid": 999, "device": "/dev/sda"}))

    emitted, killed = [], []
    monkeypatch.setattr(
        _HELPER, "_emit", lambda p, c=0: emitted.append(p) or c)
    monkeypatch.setattr(
        _HELPER.os, "killpg", lambda pgid, sig: killed.append(pgid))

    _HELPER._cmd_surface_scan_stop(_log(), expected_pid=111)

    assert emitted[-1].get("note") == "session_mismatch"
    assert not killed


def test_surface_scan_status_returns_last_result_file_without_session(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_LOCK_FILE", str(tmp_path / "lock"), raising=False)
    result = _HELPER._surface_result_path("/dev/sda", "S1")
    result.write_text('{"kind": "done"}\n')
    rc, payload = _capture_emit(_HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "S1")
    assert rc == 0 and payload["running"] is False
    assert payload["file"] == str(result)
    rc, payload = _capture_emit(_HELPER._cmd_surface_scan_status, _log(), "/dev/sdb", "S2")
    assert "file" not in payload


def _patch_scan_start_env(monkeypatch, tmp_path, *, size=1_000_000):
    """Окружение, в котором _cmd_surface_scan_start доходит до лога/Popen."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_SURFACE_SESSION_FILE", tmp_path / "surface.session.json"
    )
    monkeypatch.setattr(_HELPER, "_SURFACE_PID_FILE", tmp_path / "surface.pid")
    monkeypatch.setattr(
        _HELPER, "_SURFACE_LOCK_FILE", tmp_path / "surface.start.lock",
        raising=False,
    )
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_system_mount_block", lambda d: (False, []))
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl", lambda d: "S1")
    sysfs = {"queue/logical_block_size": 512, "size": size}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )


def _patch_scan_run_env(monkeypatch, tmp_path, *, size=1_000_000):
    """Окружение, в котором _cmd_surface_scan_run доходит до op-lock/скана."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_system_mount_block", lambda d: (False, []))
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl", lambda d: "S1")
    sysfs = {
        "queue/logical_block_size": 512,
        "queue/physical_block_size": 512,
        "size": size,
    }
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )


def _write_result_meta(path, device="/dev/sda", serial="S1"):
    path.write_text(
        json.dumps({"kind": "meta", "device": device, "serial": serial}) + "\n"
    )


def test_surface_scan_loop_start_lba(tmp_path, monkeypatch):
    """Resume: первый прочитанный блок — start_lba, а не 0."""
    fake = tmp_path / "disk.bin"
    size_bytes = 64 * 1024
    fake.write_bytes(b"\0" * size_bytes)

    monkeypatch.setattr(_HELPER.os, "O_DIRECT", 0, raising=False)
    sysfs = {"queue/logical_block_size": 512, "size": size_bytes // 512}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )

    out = io.StringIO()
    _HELPER._surface_scan_loop(str(fake), out, block_sectors=8, start_lba=16)

    records = [json.loads(line) for line in out.getvalue().splitlines()]
    assert records[0]["kind"] == "block"
    assert records[0]["lba"] == 16
    assert [r["lba"] for r in records] == list(range(16, size_bytes // 512, 8))


def test_surface_scan_start_rejects_invalid_start_lba(tmp_path, monkeypatch):
    _patch_scan_start_env(monkeypatch, tmp_path, size=100)
    for bad in (-1, "abc", 100, 10**9):
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_scan_start, "/dev/sda", "S1", _log(),
            start_lba=bad,
        )
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "invalid_start_lba", bad


def test_surface_scan_start_aligns_start_lba_to_block(tmp_path, monkeypatch):
    _patch_scan_start_env(monkeypatch, tmp_path)
    _write_result_meta(_HELPER._surface_result_path("/dev/sda", "S1"))

    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=31337),
    )

    rc, payload = _capture_emit(
        _HELPER._cmd_surface_scan_start, "/dev/sda", "S1", _log(), start_lba=3000
    )
    assert rc == 0 and payload["ok"] is True
    assert len(spawned) == 1
    argv = spawned[0]
    # 3000 выравнивается вниз до границы блока 2048 и уходит в runner.
    assert argv[argv.index("--start-lba") + 1] == "2048"


def test_surface_scan_start_resume_mismatch(tmp_path, monkeypatch):
    _patch_scan_start_env(monkeypatch, tmp_path)
    result = _HELPER._surface_result_path("/dev/sda", "S1")

    # Файла результата нет — «продолжать» нечего.
    rc, payload = _capture_emit(
        _HELPER._cmd_surface_scan_start, "/dev/sda", "S1", _log(), start_lba=2048
    )
    assert rc == 2 and payload["error"] == "resume_mismatch"

    # Meta другого serial — файл «чужой», смешивать результаты нельзя.
    _write_result_meta(result, serial="OTHER")
    rc, payload = _capture_emit(
        _HELPER._cmd_surface_scan_start, "/dev/sda", "S1", _log(), start_lba=2048
    )
    assert rc == 2 and payload["error"] == "resume_mismatch"


def test_surface_scan_run_resume_appends(tmp_path, monkeypatch):
    """run с --start-lba: файл дополняется, новая meta несёт resumed_from."""
    _patch_scan_run_env(monkeypatch, tmp_path)
    out_path = _HELPER._surface_result_path("/dev/sda", "S1")
    out_path.write_text(
        json.dumps({"kind": "meta", "device": "/dev/sda", "serial": "S1"}) + "\n"
        + json.dumps({"kind": "block", "lba": 0, "ms": 1}) + "\n"
    )

    seen = {}

    def fake_loop(device, out, block_sectors, start_lba=0):
        seen["start_lba"] = start_lba
        out.write(json.dumps({"kind": "block", "lba": start_lba, "ms": 1}) + "\n")

    monkeypatch.setattr(_HELPER, "_surface_scan_loop", fake_loop)

    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log(), start_lba=2048)
    assert rc == 0
    assert seen["start_lba"] == 2048

    lines = [json.loads(l) for l in out_path.read_text().splitlines()]
    # Прежние строки на месте — файл дописан, не перезаписан.
    assert lines[0] == {"kind": "meta", "device": "/dev/sda", "serial": "S1"}
    assert lines[1] == {"kind": "block", "lba": 0, "ms": 1}
    metas = [r for r in lines if r.get("kind") == "meta"]
    assert metas[-1]["resumed_from"] == 2048
    assert lines[-1]["kind"] == "done"


def test_surface_scan_run_resume_mismatch(tmp_path, monkeypatch):
    """run — отдельный процесс: без файла результата resume отклоняется."""
    _patch_scan_run_env(monkeypatch, tmp_path)
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log(), start_lba=2048)
    assert rc == 2
    status = json.loads((tmp_path / "sda.S1.status.json").read_text())
    assert status["state"] == "refused"
    assert status["error"] == "resume_mismatch"


def test_surface_scan_resume_refused_on_finished_file(tmp_path, monkeypatch):
    """Прогон с done/fatal в файле «продолжать» нельзя — иначе после done
    появятся новые блоки и summarize посчитает дубли."""
    _patch_scan_start_env(monkeypatch, tmp_path)
    result = _HELPER._surface_result_path("/dev/sda", "S1")
    for tail in ('{"kind": "done", "scanned": 8}',
                 '{"kind": "fatal", "error": "io"}'):
        result.write_text(
            json.dumps({"kind": "meta", "device": "/dev/sda", "serial": "S1"})
            + "\n" + tail + "\n"
        )
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_scan_start, "/dev/sda", "S1", _log(),
            start_lba=2048,
        )
        assert rc == 2 and payload["error"] == "resume_mismatch"
