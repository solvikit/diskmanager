"""Unit tests for helper badblocks commands (W3.2) — non-destructive write test."""

from __future__ import annotations

import errno
import fcntl
import importlib.util
import io
import json
import logging
import os
import re
import signal
from pathlib import Path
from unittest.mock import MagicMock, patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_badblocks", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_badblocks")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


# ---------------------------------------------------------------------------
# argv safety: strictly non-destructive
# ---------------------------------------------------------------------------

def test_badblocks_argv_exactly_fixed():
    """The spawned argv is the fixed non-destructive form from the spec."""
    argv = _HELPER._badblocks_argv(4096, "/run/diskmanager/bb.out", "/dev/sdb")
    # -X: supervisor держит O_EXCL — иначе проверка занятости e2fsprogs
    # получает EBUSY и роняет прогон до старта.
    assert argv == [
        "badblocks", "-n", "-X", "-s", "-v", "-b", "4096",
        "-o", "/run/diskmanager/bb.out", "/dev/sdb",
    ]


def test_helper_source_has_no_destructive_flag_near_badblocks():
    """The destructive write-mode flag must not appear in badblocks code."""
    source = _HELPER_PATH.read_text(encoding="utf-8")
    flag = re.compile(r'["\']-w["\']')
    bad_lines = [
        line for line in source.splitlines()
        if "badblocks" in line and flag.search(line)
    ]
    assert not bad_lines, f"destructive flag found: {bad_lines}"


# ---------------------------------------------------------------------------
# guards: same as remap minus lba_not_in_scan
# ---------------------------------------------------------------------------

def test_badblocks_rejects_usb_bridge():
    ok, err = _HELPER._validate_badblocks(mounts=[], via_usb=True)
    assert not ok and err == "usb_bridge_blocked"


def test_badblocks_rejects_system_disk():
    mounts = [{"device": "/dev/sda1", "mountpoint": "/home"}]
    ok, err = _HELPER._validate_badblocks(mounts=mounts, via_usb=False)
    assert not ok and err == "system_disk_blocked"


def test_badblocks_rejects_mounted_device():
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/media/data"}]
    ok, err = _HELPER._validate_badblocks(mounts=mounts, via_usb=False)
    assert not ok and err == "device_mounted"


def test_badblocks_guard_ok_when_clean():
    ok, err = _HELPER._validate_badblocks(mounts=[], via_usb=False)
    assert ok and err == ""


# ---------------------------------------------------------------------------
# start command
# ---------------------------------------------------------------------------

def test_badblocks_start_rejects_partition():
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sda1", "S1", _log()
    )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "invalid_device"


def test_badblocks_start_rejects_serial_mismatch():
    with patch.object(_HELPER, "_device_identity", return_value="REAL"):
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sdb", "WRONG", _log()
        )
    assert rc == 2
    assert payload["error"] == "serial_mismatch"


def test_badblocks_start_rejects_usb():
    with patch.object(_HELPER, "_device_identity", return_value="S1"), \
         patch.object(_HELPER, "_device_via_usb", return_value=True), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]):
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
        )
    assert rc == 2
    assert payload["error"] == "usb_bridge_blocked"


def test_badblocks_start_rejects_mounted():
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/media/data"}]
    with patch.object(_HELPER, "_device_identity", return_value="S1"), \
         patch.object(_HELPER, "_device_via_usb", return_value=False), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts):
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
        )
    assert rc == 2
    assert payload["error"] == "device_mounted"


def test_badblocks_start_rejects_system_mountpoint():
    mounts = [{"device": "/dev/sda2", "mountpoint": "/"}]
    with patch.object(_HELPER, "_device_identity", return_value="S1"), \
         patch.object(_HELPER, "_device_via_usb", return_value=False), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts):
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sda", "S1", _log()
        )
    assert rc == 2
    assert payload["error"] == "system_disk_blocked"


def test_badblocks_start_accepts_media_identity():
    """Съёмный диск (removable=1): UI шлёт media-… — сверять его надо с
    _device_identity, а не с серийником ридера из smartctl: иначе такая
    карта всегда получает serial_mismatch."""
    with patch.object(_HELPER, "_device_identity", return_value="media-9-100-b1"), \
         patch.object(_HELPER, "_device_serial_smartctl", return_value="READER-SN"), \
         patch.object(_HELPER, "_device_via_usb", return_value=True):
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sdb", "media-9-100-b1", _log()
        )
    # серийник сошёлся — дошли до следующего гейта
    assert payload["error"] == "usb_bridge_blocked"


# ---------------------------------------------------------------------------
# result import: badblocks -o block list -> surface sector records
# ---------------------------------------------------------------------------

def _mk_status(tmp_path, blocks, physical=4096):
    out = tmp_path / "badblocks.out"
    out.write_text("\n".join(str(b) for b in blocks) + "\n", encoding="utf-8")
    return {
        "state": "done",
        "exit_code": 0,
        "device": "/dev/sdb",
        "serial": "S1",
        "out_file": str(out),
        "physical": physical,
    }


def test_import_results_maps_blocks_to_lba(tmp_path, monkeypatch):
    """Сбойный физический блок импортируется весь: ремап сам прочитает
    каждый LBA и пропустит читаемые — сбойный сектор внутри блока не
    теряется (раньше писался только первый 512-сектор блока)."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    added = _HELPER._badblocks_import_results(_mk_status(tmp_path, [2, 3], physical=4096))
    assert added == 16  # два блока по 4096/512 = 8 LBA каждый
    records = [
        json.loads(line)
        for line in (tmp_path / "sdb.S1.ndjson").read_text().splitlines()
    ]
    sectors = {r["lba"]: r["error"] for r in records if r["kind"] == "sector"}
    assert sectors == {**{l: "badblocks" for l in range(16, 24)},
                       **{l: "badblocks" for l in range(24, 32)}}


def test_import_results_does_not_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    surface = tmp_path / "sdb.S1.ndjson"
    surface.write_text(
        '{"kind": "sector", "lba": 16, "error": "badblocks"}\n'
        '{"kind": "sector", "lba": 40, "error": "EIO"}\n'
    )
    added = _HELPER._badblocks_import_results(_mk_status(tmp_path, [2, 5], physical=4096))
    # Блок 2 → 16..23 (16 уже записан), блок 5 → 40..47 (40 занят EIO-
    # записью скана — тоже пропускаем). Новых: 7 + 7 = 14.
    assert added == 14
    sectors = [
        json.loads(line)["lba"]
        for line in surface.read_text().splitlines()
        if json.loads(line).get("error") == "badblocks"
    ]
    assert sectors.count(16) == 1
    assert set(sectors) == set(range(16, 24)) | set(range(41, 48))


def test_import_results_empty_out_file(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    assert _HELPER._badblocks_import_results(_mk_status(tmp_path, [])) == 0
    assert not (tmp_path / "sdb.S1.ndjson").exists()


# ---------------------------------------------------------------------------
# status / stop
# ---------------------------------------------------------------------------

def _patch_state(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_BADBLOCKS_SESSION_FILE", tmp_path / "badblocks.session.json")
    monkeypatch.setattr(_HELPER, "_BADBLOCKS_PID_FILE", tmp_path / "badblocks.pid")
    monkeypatch.setattr(_HELPER, "_BADBLOCKS_STATUS_FILE", tmp_path / "badblocks.status.json")
    monkeypatch.setattr(_HELPER, "_BADBLOCKS_LOCK_FILE", tmp_path / "badblocks.start.lock")
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)


def test_status_unknown_without_session_and_status_file(tmp_path, monkeypatch):
    """No session + no status file = 'unknown', NOT a finished run."""
    _patch_state(tmp_path, monkeypatch)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert rc == 0
    assert payload["ok"] is True
    assert payload.get("running") is None
    assert payload.get("note") == "unknown"


def test_status_after_start_is_not_finished(tmp_path, monkeypatch):
    """Right after a successful start (worker still validating, no status
    file from it yet) status must report starting/running — not finished."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    monkeypatch.setattr(_HELPER.subprocess, "Popen", lambda argv, **kw: MagicMock(pid=4321))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_pid", lambda pid: pid == 4321)
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)

    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True

    # unprivileged view: session file unreadable -> status file fallback
    monkeypatch.setattr(_HELPER, "_read_badblocks_session", lambda: None)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is True
    assert payload["pid"] == 4321


def test_status_running_reports_progress(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 123, "start_ticks": 1}))
    (tmp_path / "badblocks.status.json").write_text(json.dumps(
        {"state": "running", "percent": 42.5, "message": "Testing with random pattern"}
    ))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is True
    assert payload["pid"] == 123
    assert payload["percent"] == 42.5


def test_status_finished_imports_results(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    status = _mk_status(tmp_path, [2], physical=4096)
    (tmp_path / "badblocks.status.json").write_text(json.dumps(status))
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 123}))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: False)

    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is False
    assert payload["note"] == "finished"
    assert payload["exit_code"] == 0
    records = (tmp_path / "sdb.S1.ndjson").read_text().splitlines()
    # Файл, созданный импортом, начинается с meta — без неё maintenance
    # отвергнет результат (serial пуст у summarize()).
    assert json.loads(records[0])["kind"] == "meta"
    assert json.loads(records[0])["serial"] == "S1"
    sectors = [json.loads(l) for l in records if json.loads(l)["kind"] == "sector"]
    assert sectors == [
        {"kind": "sector", "lba": l, "error": "badblocks"}
        for l in range(16, 24)]  # весь экстент блока 2

    # second call: session already cleared, results must not duplicate
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert len((tmp_path / "sdb.S1.ndjson").read_text().splitlines()) == 9


def test_stop_without_session(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_stop, _log())
    assert rc == 0
    assert payload["ok"] is True


def test_stop_sends_sigterm_to_group(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 555}))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)
    killed = []
    monkeypatch.setattr(_HELPER.os, "killpg", lambda pgid, sig: killed.append((pgid, sig)))
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_stop, _log())
    assert rc == 0 and payload["ok"] is True
    assert killed and killed[0][0] == 555


def test_stop_refuses_mismatched_expect_pid(tmp_path, monkeypatch):
    """--expect-pid: session belongs to ANOTHER run — refuse, kill nothing."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 555}))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)
    killed = []
    monkeypatch.setattr(
        _HELPER.os, "killpg", lambda pgid, sig: killed.append((pgid, sig))
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_stop, _log(), expect_pid=777
    )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "stale_session"
    assert payload["pid"] == 555
    assert killed == []


def test_stop_sends_when_expect_pid_matches(tmp_path, monkeypatch):
    """--expect-pid matching the session pid = our run — SIGTERM goes out."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 555}))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)
    killed = []
    monkeypatch.setattr(
        _HELPER.os, "killpg", lambda pgid, sig: killed.append((pgid, sig))
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_stop, _log(), expect_pid=555
    )
    assert rc == 0 and payload["ok"] is True
    assert killed == [(555, signal.SIGTERM)]


# ---------------------------------------------------------------------------
# worker lock + session ownership (P1: two workers must never run in parallel)
# ---------------------------------------------------------------------------

class _FakeChild:
    def __init__(self, out: bytes = b"", rc: int = 0):
        self.stdout = io.BytesIO(out)
        self._rc = rc
        self.sent_signals: list[int] = []

    def wait(self) -> int:
        return self._rc

    def send_signal(self, sig: int) -> None:
        self.sent_signals.append(sig)


def _patch_run_guards(monkeypatch, sysfs=None):
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    monkeypatch.setattr(_HELPER, "_device_identity", lambda d: "S1")
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(
        _HELPER,
        "_sysfs_int",
        lambda dev, rel, default: (sysfs or {}).get(rel, 4096 if "physical" in rel else 512),
    )
    # O_EXCL-claim устройства: /dev/sdb в тесте не существует — отдаём
    # фиктивный fd для /dev-путей, всё остальное открываем по-настоящему.
    real_open = _HELPER.os.open
    real_close = _HELPER.os.close
    monkeypatch.setattr(
        _HELPER.os, "open",
        lambda path, *a, **k: 424242
        if str(path).startswith("/dev/") else real_open(path, *a, **k))
    monkeypatch.setattr(
        _HELPER.os, "close",
        lambda fd: None if fd == 424242 else real_close(fd))


def test_run_refuses_without_session(tmp_path, monkeypatch):
    """Direct badblocks-run call with no matching session must be refused."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 2


def test_run_refuses_foreign_session(tmp_path, monkeypatch):
    """Session describing another pid is not ours — refuse."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": 424242}))
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 2


def test_run_accepts_media_identity_serial(tmp_path, monkeypatch):
    """Воркер тоже сверяет с _device_identity: на съёмном диске serial
    равен media-…, иначе прогон умирал бы на serial_mismatch сразу."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    monkeypatch.setattr(_HELPER, "_device_identity", lambda d: "media-9-100-b1")
    monkeypatch.setattr(_HELPER, "_device_serial_smartctl", lambda d: "READER-SN")
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen", lambda argv, **kw: _FakeChild(b"done"))
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "media-9-100-b1", _log())
    assert rc == 0


def test_run_refuses_when_lock_held(tmp_path, monkeypatch):
    """A live worker holds the run lock for the whole operation."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    monkeypatch.setattr(_HELPER, "_BADBLOCKS_LOCK_ACQUIRE_TIMEOUT_S", 0.3)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    lock_path = tmp_path / "badblocks.start.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert rc == 2


def test_run_completes_and_imports_results(tmp_path, monkeypatch):
    """Worker holds the lock, writes final status and imports results itself —
    the GUI does not have to poll for the import to happen."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch, {"queue/logical_block_size": 512,
                                   "queue/physical_block_size": 4096})
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))

    def fake_popen(argv, **kw):
        assert argv[:2] == ["badblocks", "-n"]
        out_file = Path(argv[argv.index("-o") + 1])
        out_file.write_text("2\n", encoding="utf-8")
        return _FakeChild(b"Testing with random pattern:  99.9% done\r")

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0

    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["state"] == "done"
    assert status["exit_code"] == 0
    assert status["bad_blocks"] == 1
    assert status.get("imported") is True

    records = [
        json.loads(line)
        for line in (tmp_path / "sdb.S1.ndjson").read_text().splitlines()
    ]
    assert {"kind": "sector", "lba": 16, "error": "badblocks"} in records

    # lock released afterwards — another flock succeeds immediately
    lock_path = tmp_path / "badblocks.start.lock"
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


# ---------------------------------------------------------------------------
# graceful stop on session-write failure (no instant SIGKILL)
# ---------------------------------------------------------------------------

def test_start_session_write_failure_uses_sigterm_first(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    monkeypatch.setattr(_HELPER, "_write_badblocks_session", lambda **kw: False)

    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(_HELPER.os, "killpg", lambda pgid, sig: signals.append((pgid, sig)))

    def _gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(_HELPER.os, "kill", _gone)
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: MagicMock(pid=777777),
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 1
    assert payload["error"] == "session_write_failed"
    assert signals, "worker must be signalled on session-write failure"
    # First signal must be a graceful SIGTERM — SIGKILL first could leave a
    # half-restored test pattern inside a user data block.
    assert signals[0] == (777777, signal.SIGTERM)
    assert all(sig != signal.SIGKILL for _, sig in signals)


# ---------------------------------------------------------------------------
# status/stop must not clear a session that changed underneath (race with start)
# ---------------------------------------------------------------------------

def test_status_stale_does_not_clear_fresh_session(tmp_path, monkeypatch):
    """Status read session A; meanwhile start wrote session B — A's staleness
    must not delete B."""
    _patch_state(tmp_path, monkeypatch)
    fresh = {"pid": 888, "start_ticks": 2}
    (tmp_path / "badblocks.session.json").write_text(json.dumps(fresh))
    # what status had read before start rewrote the file:
    stale_read = {"pid": 555, "start_ticks": 1}
    monkeypatch.setattr(_HELPER, "_read_badblocks_session", lambda: dict(stale_read))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: False)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is False
    current = json.loads((tmp_path / "badblocks.session.json").read_text())
    assert current == fresh


def test_status_stale_clears_when_session_unchanged(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    stale = {"pid": 555, "start_ticks": 1}
    (tmp_path / "badblocks.session.json").write_text(json.dumps(stale))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: False)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is False
    assert not (tmp_path / "badblocks.session.json").exists()


# ---------------------------------------------------------------------------
# stale .out must never be imported into a new run's results
# ---------------------------------------------------------------------------

def test_start_imports_pending_then_removes_stale_out(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    out = tmp_path / "badblocks.sdb.out"
    out.write_text("1\n", encoding="utf-8")
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 0, "imported": False,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    monkeypatch.setattr(_HELPER.subprocess, "Popen", lambda argv, **kw: MagicMock(pid=999))
    monkeypatch.setattr(_HELPER, "_write_badblocks_session", lambda **kw: True)

    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True
    # previous run's blocks imported before the file is discarded
    records = (tmp_path / "sdb.S1.ndjson").read_text().splitlines()
    parsed = [json.loads(l) for l in records]
    assert parsed[0]["kind"] == "meta"  # привязка к диску для maintenance
    assert [r for r in parsed if r["kind"] == "sector"] == [
        {"kind": "sector", "lba": l, "error": "badblocks"}
        for l in range(8, 16)]  # весь экстент блока 1
    # stale .out removed — a new run can never inherit it
    assert not out.exists()


def test_import_results_missing_out_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    status = _mk_status(tmp_path, [2], physical=4096)
    Path(status["out_file"]).unlink()
    assert _HELPER._badblocks_import_results(status) is None


def test_start_refuses_when_pending_import_fails(tmp_path, monkeypatch):
    """Previous run finished with a REAL .out that cannot be imported — refuse
    the new start and KEEP the files instead of silently discarding them."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    out = tmp_path / "badblocks.sdb.out"
    out.write_text("7\n", encoding="utf-8")  # results exist
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 0, "imported": False,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    # surface target is a FILE -> append fails -> import returns None
    surface_blocker = tmp_path / "surface-blocker"
    surface_blocker.write_text("", encoding="utf-8")
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", surface_blocker)
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=999),
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error"] == "import_failed"
    assert not spawned
    # status file kept — the un-imported results are still recoverable
    assert (tmp_path / "badblocks.status.json").exists()


def test_start_allowed_when_prev_run_produced_no_results(tmp_path, monkeypatch):
    """badblocks binary missing -> worker wrote done+no_results and no .out:
    there is nothing to import, a new start must be allowed."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 127, "error": "badblocks_not_found",
        "no_results": True, "device": "/dev/sdb", "serial": "S1",
        "out_file": str(tmp_path / "badblocks.sdb.out"), "physical": 4096,
    }))
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=999),
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True
    assert spawned


def test_start_allowed_when_out_file_never_created(tmp_path, monkeypatch):
    """done-status whose .out was never created (no no_results flag either)
    means the run died before spawning badblocks — nothing to preserve."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 1, "error": "spawn_failed",
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(tmp_path / "badblocks.sdb.out"), "physical": 4096,
    }))
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=999),
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True
    assert spawned


def test_run_marks_no_results_when_binary_missing(tmp_path, monkeypatch):
    """Worker failing to spawn badblocks marks the status so the next start
    can tell 'no results' apart from 'un-imported results'."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()})
    )
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        MagicMock(side_effect=FileNotFoundError("badblocks")),
    )
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 127
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["state"] == "done"
    assert status["no_results"] is True


def test_status_reports_no_results_run_without_writing(tmp_path, monkeypatch):
    """A done run that never produced results: reported finished, but the
    status file is NOT rewritten — a lock-free 'imported' write could race a
    parallel start replacing the file; there is nothing to retry anyway."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 127, "error": "badblocks_not_found",
        "no_results": True, "device": "/dev/sdb", "serial": "S1",
        "out_file": str(tmp_path / "nope.out"), "physical": 4096,
    }))
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert rc == 0 and payload["running"] is False
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status.get("imported") is not True


# ---------------------------------------------------------------------------
# pending-results gate: only 'really absent' means nothing to import
# ---------------------------------------------------------------------------

def test_has_pending_results_means_out_on_disk(tmp_path):
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    assert _HELPER._badblocks_has_pending_results({"out_file": str(out)}) is True
    assert _HELPER._badblocks_has_pending_results(
        {"out_file": str(tmp_path / "missing.out")}
    ) is False
    assert _HELPER._badblocks_has_pending_results({"out_file": None}) is False
    assert _HELPER._badblocks_has_pending_results({}) is False
    assert _HELPER._badblocks_has_pending_results(
        {"out_file": str(out), "no_results": True}
    ) is False


def test_has_pending_results_stat_errors_are_pending(tmp_path, monkeypatch):
    """stat() failing for anything but ENOENT/ENOTDIR means 'unknown' —
    conservatively PENDING so the .out is never silently discarded."""
    out = tmp_path / "b.out"
    st = {"out_file": str(out)}
    real_stat = Path.stat

    def fake_stat(self, *a, **k):
        if str(self) == str(out):
            raise PermissionError(errno.EACCES, "denied")
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", fake_stat)
    assert _HELPER._badblocks_has_pending_results(st) is True

    def notdir_stat(self, *a, **k):
        if str(self) == str(out):
            raise NotADirectoryError(errno.ENOTDIR, "not a dir")
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", notdir_stat)
    assert _HELPER._badblocks_has_pending_results(st) is False


def test_status_does_not_mark_imported_when_out_unreadable(tmp_path, monkeypatch):
    """A real .out that cannot be imported must not get 'imported' stamped —
    the next poll retries instead of losing the blocks."""
    _patch_state(tmp_path, monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    blocker = tmp_path / "surface-blocker"   # a FILE — append must fail
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", blocker)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert rc == 0 and payload["running"] is False
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status.get("imported") is not True


def test_run_marks_no_results_on_spawn_oserror(tmp_path, monkeypatch):
    """Spawn refused by the OS (not just a missing binary) — same marker."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()})
    )
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        MagicMock(side_effect=OSError("exec format error")),
    )
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 1
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["state"] == "done"
    assert status["exit_code"] == 1
    assert status["no_results"] is True


# ---------------------------------------------------------------------------
# session clear is serialized against a parallel start (read-compare-delete)
# ---------------------------------------------------------------------------

def test_clear_if_same_returns_false_when_lock_held(tmp_path, monkeypatch):
    """While start owns the lock, a concurrent clear must not unlink a fresh
    session — it reports busy instead."""
    _patch_state(tmp_path, monkeypatch)
    stale = {"pid": 555, "start_ticks": 1}
    (tmp_path / "badblocks.session.json").write_text(json.dumps(stale))
    lock_path = tmp_path / "badblocks.start.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cleared = _HELPER._clear_badblocks_session_if_same(stale)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert cleared is False
    assert (tmp_path / "badblocks.session.json").exists()


# ---------------------------------------------------------------------------
# signal forwarding must stay live until child.wait() returns
# ---------------------------------------------------------------------------

def test_run_forwards_sigterm_until_child_exit(tmp_path, monkeypatch):
    """A progress/log write error must not strip the SIGTERM forwarding before
    the child exits: stop still reaches badblocks while the lock is held."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    lock_path = tmp_path / "badblocks.start.lock"
    lock_free_during_wait = []

    class CheckingChild(_FakeChild):
        def wait(self):
            # worker must still hold the run lock here
            fd = os.open(lock_path, os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_free_during_wait.append(True)
                except OSError:
                    lock_free_during_wait.append(False)
            finally:
                os.close(fd)
            # SIGTERM arriving NOW must still be forwarded to the child
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)
            return -signal.SIGTERM

    child = CheckingChild(b"12.0% done\n")

    def fake_popen(argv, **kw):
        Path(argv[argv.index("-o") + 1]).write_text("", encoding="utf-8")
        return child

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)

    class _BrokenStdout:
        def write(self, _s):
            raise OSError("broken pipe")
        def flush(self):
            pass

    monkeypatch.setattr(_HELPER.sys, "stdout", _BrokenStdout())
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())

    assert child.sent_signals == [signal.SIGTERM], (
        "SIGTERM must reach the child even after a log-write failure"
    )
    assert lock_free_during_wait == [False], "lock must be held until child exits"
    assert rc == -signal.SIGTERM
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status.get("stop_requested") is True


# ---------------------------------------------------------------------------
# unprivileged status path: session file unreadable -> trust status + live pid
# ---------------------------------------------------------------------------

def test_status_running_from_status_file_without_session(tmp_path, monkeypatch):
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "running", "pid": 321, "percent": 12.5,
    }))
    monkeypatch.setattr(_HELPER, "_verify_badblocks_pid", lambda pid: pid == 321)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is True
    assert payload["pid"] == 321
    assert payload["percent"] == 12.5


# ---------------------------------------------------------------------------
# client: status polling must not require pkexec each time
# ---------------------------------------------------------------------------

def test_client_status_tries_unprivileged_first(monkeypatch):
    from core import privileged_helper as ph
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return MagicMock(returncode=0, stdout='{"ok": true, "running": true, "pid": 7}')

    monkeypatch.setattr(ph.subprocess, "run", fake_run)
    res = ph.badblocks_status_via_helper()
    assert res["running"] is True
    assert calls and "pkexec" not in calls[0]
    assert "badblocks-status" in calls[0]


def test_client_status_falls_back_to_pkexec(monkeypatch):
    from core import privileged_helper as ph
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "pkexec" not in cmd:
            raise OSError("permission denied")
        return MagicMock(returncode=0, stdout='{"ok": true, "running": false}')

    monkeypatch.setattr(ph.subprocess, "run", fake_run)
    monkeypatch.setattr(ph.shutil, "which", lambda x: "/usr/bin/pkexec")
    res = ph.badblocks_status_via_helper()
    assert res["running"] is False
    assert any("pkexec" in c for c in calls)


# ---------------------------------------------------------------------------
# status import is serialized + re-evaluated under the run lock
# ---------------------------------------------------------------------------

def test_status_skips_import_while_lock_held(tmp_path, monkeypatch):
    """A busy run lock means a worker/start owns state — no import, no mark,
    but the payload must flag the pending results."""
    _patch_state(tmp_path, monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    status_file = tmp_path / "badblocks.status.json"
    status_file.write_text(json.dumps({
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    lock_path = tmp_path / "badblocks.start.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert payload["running"] is False
    assert payload.get("import_pending") is True
    status = json.loads(status_file.read_text())
    assert status.get("imported") is not True
    assert not (tmp_path / "sdb.S1.ndjson").exists()


def test_status_rereads_running_state_under_lock(tmp_path, monkeypatch):
    """Snapshot said done+pending; by lock time a fresh run replaced the
    status file — the answer must be re-evaluated, not stale 'not running'."""
    _patch_state(tmp_path, monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    stale = {
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }
    (tmp_path / "badblocks.status.json").write_text(json.dumps(
        {"state": "running", "pid": 4321, "percent": 12.0,
         "device": "/dev/sdb", "serial": "S1"}
    ))
    calls = iter([stale])
    real_read = _HELPER._read_badblocks_status
    monkeypatch.setattr(
        _HELPER, "_read_badblocks_status",
        lambda: next(calls, None) or real_read(),
    )
    monkeypatch.setattr(_HELPER, "_verify_badblocks_pid", lambda pid: pid == 4321)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is True
    assert payload["pid"] == 4321


def test_status_flags_import_pending_when_import_fails(tmp_path, monkeypatch):
    """Un-importable .out stays pending — the payload says so for the UI."""
    _patch_state(tmp_path, monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    blocker = tmp_path / "surface-blocker"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", blocker)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload.get("import_pending") is True


def test_has_pending_results_nonregular_and_eloop(tmp_path):
    """A directory or an unresolvable (ELOOP) path is NOT pending — eternal
    import_failed would otherwise block every later check."""
    d = tmp_path / "adir"
    d.mkdir()
    assert _HELPER._badblocks_has_pending_results({"out_file": str(d)}) is False
    loop = tmp_path / "loop"
    loop.symlink_to("loop")
    assert _HELPER._badblocks_has_pending_results({"out_file": str(loop)}) is False


def test_start_attempts_import_on_transient_stat_error(tmp_path, monkeypatch):
    """EACCES on stat = 'unknown' -> pending -> import attempted, and it
    succeeds — the gate must not silently skip it."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    (tmp_path / "badblocks.status.json").write_text(json.dumps({
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    real_stat = Path.stat

    def fake_stat(self, *a, **k):
        if str(self) == str(out):
            raise PermissionError(errno.EACCES, "denied")
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", fake_stat)
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=999),
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True
    assert spawned
    # import actually ran — the block landed in the surface file
    assert (tmp_path / "sdb.S1.ndjson").exists()


# ---------------------------------------------------------------------------
# badblocks-clear: explicit escape hatch for stuck pending results
# ---------------------------------------------------------------------------

def test_badblocks_clear_discards_stuck_results(tmp_path, monkeypatch):
    """clear removes status+.out so a never-importable run stops blocking
    new checks — an explicit data-loss acknowledgement."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    out = tmp_path / "badblocks.sdb.out"
    out.write_text("7\n", encoding="utf-8")
    (tmp_path / "badblocks.sdb.out.log").write_text("log", encoding="utf-8")
    status_file = tmp_path / "badblocks.status.json"
    status_file.write_text(json.dumps({
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }))
    blocker = tmp_path / "surface-blocker"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", blocker)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_clear, _log())
    assert rc == 0 and payload["ok"] is True
    assert not status_file.exists()
    assert not out.exists()
    assert not (tmp_path / "badblocks.sdb.out.log").exists()
    # and a new start no longer refuses with import_failed
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen", lambda argv, **kw: MagicMock(pid=999)
    )
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert rc == 0 and payload["ok"] is True


def test_badblocks_clear_refuses_running_session(tmp_path, monkeypatch):
    """clear must never discard an actively running check."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()})
    )
    monkeypatch.setattr(_HELPER, "_verify_badblocks_session", lambda s: True)
    status_file = tmp_path / "badblocks.status.json"
    status_file.write_text(json.dumps({"state": "running", "pid": os.getpid()}))
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_clear, _log())
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "already_running"
    assert status_file.exists()


def test_has_pending_results_inverted_errors(tmp_path, monkeypatch):
    """'No results' ONLY for known-permanent stat errors; every other
    OSError is 'unknown' -> pending — EMFILE/ENOMEM/ESTALE must not drop
    an un-imported block list."""
    out = tmp_path / "b.out"
    st = {"out_file": str(out)}
    real_stat = Path.stat

    for err in (errno.EMFILE, errno.ENOMEM, errno.ESTALE, errno.EACCES,
                errno.EIO):
        def fake_stat(self, *a, _e=err, **k):
            if str(self) == str(out):
                raise OSError(_e, os.strerror(_e))
            return real_stat(self, *a, **k)
        monkeypatch.setattr(Path, "stat", fake_stat)
        assert _HELPER._badblocks_has_pending_results(st) is True, err

    for err in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP,
                errno.ENAMETOOLONG, errno.EINVAL):
        def fake_stat(self, *a, _e=err, **k):
            if str(self) == str(out):
                raise OSError(_e, os.strerror(_e))
            return real_stat(self, *a, **k)
        monkeypatch.setattr(Path, "stat", fake_stat)
        assert _HELPER._badblocks_has_pending_results(st) is False, err


def test_status_does_not_recreate_vanished_status(tmp_path, monkeypatch):
    """The status file vanished between the snapshot and the lock: no import
    from the stale snapshot and NO write that would recreate a state-less
    status file."""
    _patch_state(tmp_path, monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    stale = {
        "state": "done", "exit_code": 0,
        "device": "/dev/sdb", "serial": "S1",
        "out_file": str(out), "physical": 4096,
    }
    (tmp_path / "badblocks.status.json").unlink(missing_ok=True)
    calls = iter([stale, None])
    monkeypatch.setattr(
        _HELPER, "_read_badblocks_status", lambda: next(calls, None)
    )
    writer = MagicMock()
    monkeypatch.setattr(_HELPER, "_write_badblocks_status", writer)
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_status, _log())
    assert payload["running"] is False
    assert writer.call_count == 0, \
        "no imported= write — the file must not be recreated state-less"
    assert not (tmp_path / "badblocks.status.json").exists()
    # итог завершённого прогона не теряется — отвечаем из снапшота
    assert payload["note"] == "finished"
    assert payload["exit_code"] == 0


def test_badblocks_clear_tolerates_unlink_failure(tmp_path, monkeypatch):
    """A failing unlink must not abort clear — artifacts still removed."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.status.json").mkdir()  # unlink() raises IsADirectory
    out = tmp_path / "badblocks.sdb.out"
    out.write_text("7\n", encoding="utf-8")
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_clear, _log())
    assert payload["ok"] is True
    assert not out.exists()


def test_run_helper_cmd_audit_ignores_flag_arg(monkeypatch):
    """cmd[3] may be '--expect-pid', not a device — audit must skip flags."""
    from core import privileged_helper as ph
    events = []
    monkeypatch.setattr(
        ph._audit, "event",
        lambda name, **kw: events.append((name, kw)),
    )
    monkeypatch.setattr(
        ph.subprocess, "run",
        lambda cmd, **kw: MagicMock(returncode=0, stdout='{"ok": true}'),
    )
    ph._run_helper_cmd(
        ["pkexec", "/helper", "badblocks-stop", "--expect-pid", "1"],
        log=ph.logger,
    )
    assert events
    assert events[0][1].get("device") != "--expect-pid"


def test_client_stop_passes_expect_pid(monkeypatch):
    from core import privileged_helper as ph
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return MagicMock(returncode=0, stdout='{"ok": true}')

    monkeypatch.setattr(ph.subprocess, "run", fake_run)
    monkeypatch.setattr(ph.shutil, "which", lambda x: "/usr/bin/pkexec")
    ph.badblocks_stop_via_helper(expect_pid=42)
    assert calls and "--expect-pid" in calls[0]
    assert "42" in calls[0]


def test_client_clear_wrapper_exists(monkeypatch):
    from core import privileged_helper as ph
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return MagicMock(returncode=0, stdout='{"ok": true}')

    monkeypatch.setattr(ph.subprocess, "run", fake_run)
    monkeypatch.setattr(ph.shutil, "which", lambda x: "/usr/bin/pkexec")
    res = ph.badblocks_clear_via_helper()
    assert res.get("ok") is True
    assert any("badblocks-clear" in c for c in calls)


def test_start_keeps_out_when_stat_error_transient(tmp_path, monkeypatch):
    """Временный сбой stat() = pending → start пытается импорт; при
    неудаче импорта — отказ, и .out НЕ стёрт (данные не потеряны)."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    out = tmp_path / "b.out"
    out.write_text("7\n", encoding="utf-8")
    _HELPER._write_badblocks_status(
        state="done", exit_code=0, device="/dev/sdb", serial="S1",
        out_file=str(out), physical=4096)
    real_stat = Path.stat

    def fake_stat(self, *a, **k):
        if str(self) == str(out):
            raise OSError(errno.EMFILE, "too many open files")
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(
        _HELPER, "_badblocks_import_results", lambda st: None)
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
    )
    assert payload["ok"] is False
    assert payload["error"] == "import_failed"
    # os.stat не патчен (только Path.stat) — файл обязан остаться на диске
    assert os.stat(str(out)).st_size > 0, \
        "pending .out must survive a refused start"
    assert (tmp_path / "badblocks.status.json").exists()


def test_stop_leaves_stale_foreign_session_alone(tmp_path, monkeypatch):
    """expect-pid mismatch на ПРОТУХШЕЙ чужой сессии — отказ ДО проверки
    живости: чужой файл сессии не трогаем, никого не убиваем."""
    _patch_state(tmp_path, monkeypatch)
    sess = tmp_path / "badblocks.session.json"
    sess.write_text(json.dumps({"pid": 555}))
    monkeypatch.setattr(
        _HELPER, "_verify_badblocks_session", lambda s: False)  # протухла
    killed = []
    monkeypatch.setattr(
        _HELPER.os, "killpg", lambda pgid, sig: killed.append((pgid, sig)))
    cleared = []
    monkeypatch.setattr(
        _HELPER, "_clear_badblocks_session_if_same",
        lambda s: cleared.append(s))
    rc, payload = _capture_emit(
        _HELPER._cmd_badblocks_stop, _log(), expect_pid=777)
    assert payload["ok"] is False
    assert payload["error"] == "stale_session"
    assert killed == []
    assert cleared == [], "чужую протухшую сессию не чистим"
    assert json.loads(sess.read_text())["pid"] == 555


def test_clear_reports_status_removal_failure(tmp_path, monkeypatch):
    """Сбой unlink статус-файла — виден в ответе (status_removed=False),
    а не молча проглочен."""
    _patch_state(tmp_path, monkeypatch)
    (tmp_path / "badblocks.status.json").mkdir()  # unlink() → IsADirectory
    out = tmp_path / "badblocks.sdb.out"
    out.write_text("7\n", encoding="utf-8")
    rc, payload = _capture_emit(_HELPER._cmd_badblocks_clear, _log())
    assert payload["ok"] is True
    assert payload["status_removed"] is False
    assert not out.exists()


def test_run_helper_cmd_audit_includes_expect_pid(monkeypatch):
    """Аудит badblocks-stop без expect_pid теряет смысл команды."""
    from core import privileged_helper as ph
    events = []
    monkeypatch.setattr(
        ph._audit, "event",
        lambda name, **kw: events.append((name, kw)),
    )
    monkeypatch.setattr(
        ph.subprocess, "run",
        lambda cmd, **kw: MagicMock(returncode=0, stdout='{"ok": true}'),
    )
    ph._run_helper_cmd(
        ["pkexec", "/helper", "badblocks-stop", "--expect-pid", "42"],
        log=ph.logger,
    )
    assert events
    data = events[0][1].get("data") or {}
    assert data.get("expect_pid") == "42"


# ---------------------------------------------------------------------------
# shared per-device op lock (P1): badblocks must coordinate with
# surface-scan / sector-remap / recovery copy — pattern writes must never
# interleave with other ops on the same disk.
# ---------------------------------------------------------------------------

def _hold_device_op_lock(tmp_path, device="/dev/sdb"):
    """Take the device-op lock the way scan/remap/recovery take it."""
    lock_path = _HELPER._device_op_lock_path(device)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_start_refuses_when_device_op_lock_held(tmp_path, monkeypatch):
    """Scan/remap/copy держит device-op lock → badblocks-start = device_busy,
    worker вообще не спавнится."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or MagicMock(pid=1),
    )
    fd = _hold_device_op_lock(tmp_path)
    try:
        rc, payload = _capture_emit(
            _HELPER._cmd_badblocks_start, "/dev/sdb", "S1", _log()
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "device_busy"
    assert spawned == []


def test_run_refuses_when_device_op_lock_held(tmp_path, monkeypatch):
    """Worker под занятым device-op lock'ом — отказ rc=2, отказ виден
    в status-файле (не молчаливый)."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))
    fd = _hold_device_op_lock(tmp_path)
    try:
        rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert rc == 2
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["state"] == "done"
    assert status["error"] == "device_busy"


def test_run_holds_device_op_lock_for_whole_child(tmp_path, monkeypatch):
    """Worker держит общий lock на всё время работы дочернего badblocks —
    remap/scan/copy на этом диске видят device_busy, а после прогона
    lock освобождается."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))

    observed = []

    def fake_popen(argv, **kw):
        # пока badblocks «работает», общий lock обязан быть занят
        fd, err = _HELPER._try_device_op_lock("/dev/sdb")
        observed.append(err)
        if fd is not None:
            _HELPER._release_device_op_lock(fd)
        return _FakeChild(b"")

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0
    assert observed == ["device_busy"], "op lock не держался на время прогона"

    # после завершения lock свободен — другая операция может его взять
    fd, err = _HELPER._try_device_op_lock("/dev/sdb")
    assert fd is not None and err is None
    _HELPER._release_device_op_lock(fd)


def test_remap_and_scan_see_busy_while_badblocks_holds_lock(
        tmp_path, monkeypatch):
    """Обратное направление: пока badblocks держит device-op lock,
    sector-remap на том же диске отказывает device_busy (surface-scan-run
    берёт тот же путь lock'а — покрыт test_helper_sector_remap)."""
    _patch_state(tmp_path, monkeypatch)
    fd = _hold_device_op_lock(tmp_path)
    try:
        with patch.object(_HELPER, "_device_identity",
                          return_value="S1"), \
             patch.object(_HELPER, "_get_mounts_for_device",
                          return_value=[]), \
             patch.object(_HELPER, "_device_via_usb", return_value=False):
            rc, payload = _capture_emit(
                _HELPER._cmd_sector_remap, "/dev/sdb", "S1", 19, False,
                _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"


def test_recovery_run_refuses_while_badblocks_holds_lock(
        tmp_path, monkeypatch):
    """Copy: recovery-run не начинает ddrescue на диске, занятом
    badblocks-прогоном (destination И source оба под общим lock'ом)."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_RECOVERY_SESSION_FILE", tmp_path / "recovery.session.json")
    (tmp_path / "recovery.session.json").write_text(json.dumps({"pid": 1}))
    recorded = []
    monkeypatch.setattr(
        _HELPER, "_record_recovery_exit_code",
        lambda rc, logger, error=None: recorded.append((rc, error)))
    fd = _hold_device_op_lock(tmp_path, "/dev/sdb")
    try:
        with patch.object(_HELPER.subprocess, "Popen") as popen:
            rc = _HELPER._cmd_recovery_run(
                tool="ddrescue", source="/dev/sda", destination="/dev/sdb",
                mapfile="/tmp/r.map", phase="FAST_COPY", profile="balanced",
                max_retries=-1, logger=_log(),
            )
        assert rc == 2
        popen.assert_not_called()
        assert recorded and recorded[0][1] == "device_busy"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_recovery_run_refuses_source_while_badblocks_holds_lock(
        tmp_path, monkeypatch):
    """badblocks -n пишет паттерн на тестируемый диск — копия, ЧИТАЮЩАЯ
    этот диск как источник, тоже обязана отказать."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_RECOVERY_SESSION_FILE", tmp_path / "recovery.session.json")
    (tmp_path / "recovery.session.json").write_text(json.dumps({"pid": 1}))
    monkeypatch.setattr(
        _HELPER, "_record_recovery_exit_code", lambda *a, **kw: None)
    fd = _hold_device_op_lock(tmp_path, "/dev/sda")
    try:
        with patch.object(_HELPER.subprocess, "Popen") as popen:
            rc = _HELPER._cmd_recovery_run(
                tool="ddrescue", source="/dev/sda", destination="/dev/sdb",
                mapfile="/tmp/r.map", phase="FAST_COPY", profile="balanced",
                max_retries=-1, logger=_log(),
            )
        assert rc == 2
        popen.assert_not_called()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_recovery_start_reports_device_busy(tmp_path, monkeypatch):
    """recovery-start отвечает device_busy заранее, не спавня runner'а."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    fd = _hold_device_op_lock(tmp_path, "/dev/sdb")
    try:
        spawned = []
        monkeypatch.setattr(
            _HELPER.subprocess, "Popen",
            lambda argv, **kw: spawned.append(argv) or MagicMock(pid=1),
        )
        rc, payload = _capture_emit(
            _HELPER._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _log(),
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "device_busy"
    assert payload["device"] == "/dev/sdb"
    assert spawned == []


def test_run_refuses_when_device_claimed(tmp_path, monkeypatch):
    """O_EXCL занят (смонтирован/захвачен другим) → отказ, статус фиксирует."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))
    real_open = _HELPER.os.open  # уже подменённый _patch_run_guards
    def busy_open(path, *a, **k):
        if str(path).startswith("/dev/"):
            raise OSError(16, "Device or resource busy")
        return real_open(path, *a, **k)
    monkeypatch.setattr(_HELPER.os, "open", busy_open)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 2
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["error"] == "device_busy"


def test_run_holds_excl_claim_during_child(tmp_path, monkeypatch):
    """Пока жив child — O_EXCL-claim держится (fd не закрыт)."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))
    opened = []
    closed = []
    real_open = _HELPER.os.open
    real_close = _HELPER.os.close
    def spy_open(path, *a, **k):
        if str(path).startswith("/dev/"):
            opened.append(path)
            return 424242
        return real_open(path, *a, **k)
    def spy_close(fd):
        if fd == 424242:
            closed.append(fd)
            return
        return real_close(fd)
    monkeypatch.setattr(_HELPER.os, "open", spy_open)
    monkeypatch.setattr(_HELPER.os, "close", spy_close)

    def fake_popen(argv, **kw):
        # Child spawn при уже взятом claim'е.
        assert opened, "claim должен быть взят до spawn"
        assert not closed, "claim освобождён до завершения child"
        out_file = Path(argv[argv.index("-o") + 1])
        out_file.write_text("2\n", encoding="utf-8")
        return _FakeChild(b"99.9% done\r")

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0
    assert opened == ["/dev/sdb"]
    assert closed == [424242]  # claim отпущен после финала


def test_run_sigterm_during_spawn_marks_stop_not_crash(tmp_path, monkeypatch):
    """badblocks-stop в окне между Popen и биндингом child раньше убивал
    supervisor'а — op-lock и O_EXCL отпускались, пока badblocks ещё
    восстанавливал блоки. Обработчик теперь стоит ДО spawn."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    child = _FakeChild(b"Testing with random pattern:  50.0% done\r")

    def fake_popen(argv, **kw):
        os.kill(os.getpid(), signal.SIGTERM)  # «stop» прямо во время spawn
        return child

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0  # supervisor дожил до конца, а не умер по SIGTERM
    assert child.sent_signals == [signal.SIGTERM]  # spawn-окно의 스탑도 전달
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["state"] == "done"
    assert status.get("stop_requested") is True


def test_run_refuses_when_device_repointed(tmp_path, monkeypatch):
    """Подмена /dev/sdX между проверкой S/N и spawn — badblocks -n не
    должен уйти на чужой диск: identity сверяется с excl-fd."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: False)
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or _FakeChild())
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 2
    assert not spawned
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["error"] == "device_changed"


def test_run_rechecks_serial_after_exclusive_open(tmp_path, monkeypatch):
    """Подмена диска между первичной проверкой S/N и эксклюзивным open:
    серийник перепроверяется ПОСЛЕ захвата — замена отклоняется."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(json.dumps({"pid": os.getpid()}))
    serials = iter(["S1", "OTHER"])
    monkeypatch.setattr(_HELPER, "_device_identity",
                        lambda d: next(serials))
    spawned = []
    monkeypatch.setattr(
        _HELPER.subprocess, "Popen",
        lambda argv, **kw: spawned.append(argv) or _FakeChild())
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 2
    assert not spawned
    status = json.loads((tmp_path / "badblocks.status.json").read_text())
    assert status["error"] == "serial_mismatch"


def test_run_child_inherits_lock_fds(tmp_path, monkeypatch):
    """badblocks  lock/op/excl fd——supervisor 
     badblocks  O_EXCL  op-lock，。"""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))
    seen = {}

    def fake_popen(argv, **kw):
        seen["pass_fds"] = kw.get("pass_fds", ())
        # spawn  fd （424242  fd，fstat  —— ）
        alive = 0
        for fd in kw["pass_fds"]:
            try:
                os.fstat(fd)
                alive += 1
            except OSError:
                pass
        seen["real_fds_alive"] = alive
        Path(argv[argv.index("-o") + 1]).write_text("", encoding="utf-8")
        return _FakeChild(b"")

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0
    # lock_fd + op_lock_fd（ fd，spawn ）+ excl_fd（ 424242）
    assert 424242 in seen["pass_fds"]
    assert len(seen["pass_fds"]) == 3
    assert seen["real_fds_alive"] == 2


def test_run_child_targets_pinned_fd_path(tmp_path, monkeypatch):
    """badblocks получает /proc/self/fd/N эксклюзивного дескриптора —
    подмена /dev/sdX между проверкой и его собственным open() невозможна."""
    _patch_state(tmp_path, monkeypatch)
    _patch_run_guards(monkeypatch)
    (tmp_path / "badblocks.session.json").write_text(
        json.dumps({"pid": os.getpid()}))
    seen = {}

    def fake_popen(argv, **kw):
        seen["argv"] = list(argv)
        Path(argv[argv.index("-o") + 1]).write_text("", encoding="utf-8")
        return _FakeChild(b"")

    monkeypatch.setattr(_HELPER.subprocess, "Popen", fake_popen)
    rc = _HELPER._cmd_badblocks_run("/dev/sdb", "S1", _log())
    assert rc == 0
    # фиктивный fd устройства в _patch_run_guards — 424242
    assert seen["argv"][-1] == "/proc/self/fd/424242"


def test_badblocks_test_block_covers_capacity():
    """32-битная нумерация badblocks: блок поднимается степенью двойки,
    пока num_blocks не влезет в 0xFFFFFFFF."""
    t = _HELPER._badblocks_test_block
    TIB = 1 << 40
    # <=2TiB при 512 — блока хватает
    assert t(512, 512, (2 * TIB) // 512 - 8) == 512
    # >2TiB при 512 — поднимаем до 1024+
    assert t(512, 512, (3 * TIB) // 512) == 1024
    # >16TiB при 4Kn — поднимаем выше physical
    assert t(4096, 4096, (20 * TIB) // 512) == 8192
    # неизвестный размер — как раньше, physical
    assert t(512, 4096, 0) == 4096
    # кратность логическому сохраняется
    assert t(4096, 4096, (18 * TIB) // 512) % 4096 == 0


def test_badblocks_import_uses_test_block(tmp_path, monkeypatch):
    """out-файл нумерован тестовым блоком: lba = block * test_block / 512 —
    при большом test_block конверсия по нему, не по physical."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    out = tmp_path / "bb.out"
    out.write_text("7\n")
    added = _HELPER._badblocks_import_results({
        "device": "/dev/sdb", "serial": "SN1",
        "out_file": str(out), "physical": 512, "test_block": 4096,
    })
    assert added == 8  # блок 7 покрывает LBA 56..63
    recs = [json.loads(l) for l in
            (tmp_path / "sdb.SN1.ndjson").read_text().splitlines()
            if l.strip() and json.loads(l).get("kind") == "sector"]
    assert {r["lba"] for r in recs} == set(range(56, 64))


def test_badblocks_import_falls_back_to_physical(tmp_path, monkeypatch):
    """Старые сессии без test_block — конверсия по physical (512)."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    out = tmp_path / "bb.out"
    out.write_text("3\n")
    added = _HELPER._badblocks_import_results({
        "device": "/dev/sdc", "serial": "SN9",
        "out_file": str(out), "physical": 512,
    })
    assert added == 1
