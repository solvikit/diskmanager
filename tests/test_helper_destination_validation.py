"""Tests for helper destination validation and PID verification.

Covers:
  - scripts/diskmanager-helper.py :: _validate_destination
  - scripts/diskmanager-helper.py :: _verify_recovery_pid
  - scripts/diskmanager-helper.py :: _cmd_recovery_precheck (destination gate)
  - scripts/diskmanager-helper.py :: _cmd_recovery_start (destination gate)

Run: venv/bin/python3 -m pytest tests/test_helper_destination_validation.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_helper_path = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_file_location("diskmanager_helper", _helper_path)
_helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helper)


def _make_logger():
    import logging
    return logging.getLogger("test_helper_dst")


@pytest.fixture(autouse=True)
def _recovery_state_tmpdir(tmp_path, monkeypatch):
    """Helper state files live in /run/diskmanager (root-only) — redirect to tmp."""
    monkeypatch.setattr(_helper, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_helper, "_RECOVERY_PID_FILE", tmp_path / "recovery.pid")
    monkeypatch.setattr(_helper, "_RECOVERY_SESSION_FILE", tmp_path / "recovery.session.json")
    # Legacy /tmp fallbacks are read (and cleared) by session commands too —
    # keep tests hermetic regardless of real machine state.
    monkeypatch.setattr(
        _helper, "_LEGACY_RECOVERY_SESSION_FILE",
        tmp_path / "diskmanager-recovery.session.json")
    monkeypatch.setattr(
        _helper, "_LEGACY_RECOVERY_PID_FILE",
        tmp_path / "diskmanager-recovery.pid")


def _capture(fn, *args, **kwargs):
    """Call fn(*args, **kwargs), capture stdout JSON, return (rc, payload)."""
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = fn(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


# ---------------------------------------------------------------------------
# _validate_destination — unit tests
# ---------------------------------------------------------------------------

class TestValidateDestination:
    """Unit tests for _validate_destination()."""

    # --- Block devices ---

    def test_valid_block_device_sdb(self):
        ok, err = _helper._validate_destination("/dev/sdb")
        assert ok is True
        assert err == ""

    def test_valid_block_device_nvme(self):
        ok, err = _helper._validate_destination("/dev/nvme0n1")
        assert ok is True

    def test_invalid_block_device_pattern(self):
        ok, err = _helper._validate_destination("/dev/../../etc/passwd")
        assert ok is False
        assert err == "invalid_destination_device"

    def test_invalid_block_device_random_name(self):
        ok, err = _helper._validate_destination("/dev/xyzzy999")
        assert ok is False
        assert err == "invalid_destination_device"

    # --- Image files under safe prefixes ---

    def test_valid_image_in_tmp_subdir(self):
        ok, err = _helper._validate_destination("/tmp/diskmanager/backup.img")
        assert ok is True

    def test_valid_image_in_home(self):
        ok, err = _helper._validate_destination("/home/user/images/disk.img")
        assert ok is True

    def test_valid_image_in_mnt_subdir(self):
        ok, err = _helper._validate_destination("/mnt/backup/disk.img")
        assert ok is True

    def test_valid_image_in_media(self):
        ok, err = _helper._validate_destination("/media/user/usb/disk.img")
        assert ok is True

    def test_valid_image_in_var_tmp_subdir(self):
        ok, err = _helper._validate_destination("/var/tmp/diskmanager/disk.img")
        assert ok is True

    # --- Image files in unsafe / system paths ---

    def test_image_in_etc_rejected(self):
        ok, err = _helper._validate_destination("/etc/passwd")
        assert ok is False

    def test_image_in_usr_rejected(self):
        ok, err = _helper._validate_destination("/usr/bin/evil.img")
        assert ok is False

    def test_image_in_boot_rejected(self):
        ok, err = _helper._validate_destination("/boot/disk.img")
        assert ok is False

    def test_image_in_proc_rejected(self):
        ok, err = _helper._validate_destination("/proc/1/mem")
        assert ok is False

    def test_image_in_sys_rejected(self):
        ok, err = _helper._validate_destination("/sys/kernel/config")
        assert ok is False

    def test_image_in_run_rejected(self):
        ok, err = _helper._validate_destination("/run/secret.img")
        assert ok is False

    def test_image_outside_safe_prefixes_rejected(self):
        # /opt is not in _SAFE_IMAGE_DEST_PREFIXES
        ok, err = _helper._validate_destination("/opt/images/disk.img")
        assert ok is False

    def test_image_in_var_log_rejected(self):
        # /var/log is not in _SAFE_IMAGE_DEST_PREFIXES
        ok, err = _helper._validate_destination("/var/log/diskmanager/disk.img")
        assert ok is False

    def test_path_traversal_in_image_rejected(self):
        ok, err = _helper._validate_destination("/tmp/../etc/passwd")
        assert ok is False

    def test_system_path_exact_match_rejected(self):
        # Exact match of a system prefix (e.g. /etc itself)
        ok, err = _helper._validate_destination("/etc")
        assert ok is False
        assert "system_path" in err or "unsafe" in err or "destination" in err


# ---------------------------------------------------------------------------
# _cmd_recovery_precheck — destination gate
# ---------------------------------------------------------------------------

class TestRecoveryPrecheckDestinationGate:
    """_cmd_recovery_precheck must reject invalid destinations early."""

    def _run_precheck(self, source, destination, tool="ddrescue"):
        return _capture(
            _helper._cmd_recovery_precheck,
            source, destination, tool, _make_logger(),
        )

    def test_valid_dev_destination_passes_gate(self):
        # Gate passes; further checks (mount, size) may fail — that's OK
        with (
            patch.object(_helper, "_get_mounts_for_device", return_value=[]),
            patch.object(_helper, "_get_device_bytes", return_value=0),
            patch.object(_helper, "_get_lsblk_meta", return_value={}),
            patch("shutil.which", return_value="/usr/bin/ddrescue"),
        ):
            rc, payload = self._run_precheck("/dev/sda", "/dev/sdb")
        # Gate passed — no destination error
        assert payload.get("error") != "invalid_destination_device"

    def test_image_in_tmp_subdir_passes_gate(self):
        with (
            patch.object(_helper, "_get_mounts_for_device", return_value=[]),
            patch.object(_helper, "_get_device_bytes", return_value=0),
            patch.object(_helper, "_get_lsblk_meta", return_value={}),
        ):
            import shutil as _shutil
            with patch.object(_shutil, "which", return_value="/usr/bin/ddrescue"):
                rc, payload = self._run_precheck("/dev/sda", "/tmp/diskmanager/backup.img")
        # Gate passed — no destination-related error
        assert payload.get("error") not in (
            "invalid_destination_device", "unsafe_destination_path",
            "destination_in_system_path",
        )

    def test_system_path_destination_rejected(self):
        rc, payload = self._run_precheck("/dev/sda", "/etc/passwd")
        assert rc == 2
        assert payload["ok"] is False
        assert "system_path" in payload["error"] or "unsafe" in payload["error"]

    def test_invalid_dev_path_destination_rejected(self):
        rc, payload = self._run_precheck("/dev/sda", "/dev/../../etc/shadow")
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "invalid_destination_device"

    def test_arbitrary_path_outside_safe_prefixes_rejected(self):
        rc, payload = self._run_precheck("/dev/sda", "/opt/images/disk.img")
        assert rc == 2
        assert payload["ok"] is False

    def test_usr_bin_destination_rejected(self):
        rc, payload = self._run_precheck("/dev/sda", "/usr/bin/evil")
        assert rc == 2
        assert payload["ok"] is False

    def test_boot_destination_rejected(self):
        rc, payload = self._run_precheck("/dev/sda", "/boot/vmlinuz")
        assert rc == 2
        assert payload["ok"] is False


# ---------------------------------------------------------------------------
# _cmd_recovery_start — destination gate
# ---------------------------------------------------------------------------

class TestRecoveryStartDestinationGate:
    """_cmd_recovery_start must reject invalid destinations before launching ddrescue."""

    def _run_start(self, source, destination, mapfile="/tmp/test.map",
                   logfile="/tmp/test.log", phase="FAST_COPY"):
        return _capture(
            _helper._cmd_recovery_start,
            source, destination, mapfile, logfile, phase, _make_logger(),
        )

    def test_system_path_destination_rejected(self):
        rc, payload = self._run_start("/dev/sda", "/etc/crontab")
        assert rc == 2
        assert payload["ok"] is False
        assert "system_path" in payload["error"] or "unsafe" in payload["error"]

    def test_invalid_dev_destination_rejected(self):
        rc, payload = self._run_start("/dev/sda", "/dev/xyzzy")
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "invalid_destination_device"

    def test_proc_destination_rejected(self):
        rc, payload = self._run_start("/dev/sda", "/proc/1/mem")
        assert rc == 2
        assert payload["ok"] is False

    def test_valid_dev_destination_passes_gate(self):
        # Gate passes; ddrescue launch will fail (not installed in test env) — that's OK
        import subprocess as _subprocess
        with patch.object(_subprocess, "Popen", side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_start("/dev/sda", "/dev/sdb")
        # Error must be about ddrescue, not destination
        assert payload.get("error") in ("tool_not_found", "start_failed", "session_write_failed")

    def test_tmp_subdir_image_destination_passes_gate(self):
        import subprocess as _subprocess
        with patch.object(_subprocess, "Popen", side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_start("/dev/sda", "/tmp/diskmanager/disk.img")
        assert payload.get("error") in ("tool_not_found", "start_failed", "session_write_failed")


# ---------------------------------------------------------------------------
# _verify_recovery_pid — unit tests
# ---------------------------------------------------------------------------

class TestVerifyRecoveryPid:
    """Unit tests for _verify_recovery_pid()."""

    def test_returns_true_for_ddrescue_process(self, tmp_path):
        pid = 12345
        proc_dir = tmp_path / "proc" / str(pid)
        proc_dir.mkdir(parents=True)
        cmdline_file = proc_dir / "cmdline"
        # NUL-separated argv: ddrescue --force /dev/sda /dev/sdb map
        cmdline_file.write_bytes(b"ddrescue\x00--force\x00/dev/sda\x00/dev/sdb\x00")

        with patch.object(
            _helper.Path, "__new__",
            side_effect=lambda cls, *a, **kw: Path(*a, **kw),
        ):
            # Patch Path(f"/proc/{pid}/cmdline") to point to our tmp file
            with patch("builtins.open", side_effect=OSError):
                pass  # not used

        # Direct approach: patch the helper's Path to resolve to our tmp_path
        original_path_class = _helper.Path

        def patched_path(s):
            if isinstance(s, str) and s == f"/proc/{pid}/cmdline":
                return tmp_path / "proc" / str(pid) / "cmdline"
            return original_path_class(s)

        with patch.object(_helper, "Path", side_effect=patched_path):
            result = _helper._verify_recovery_pid(pid)
        assert result is True

    def test_returns_false_for_nonexistent_pid(self):
        # PID 999999999 almost certainly doesn't exist
        result = _helper._verify_recovery_pid(999999999)
        assert result is False

    def test_returns_false_for_non_ddrescue_process(self, tmp_path):
        pid = 99998
        proc_dir = tmp_path / "proc" / str(pid)
        proc_dir.mkdir(parents=True)
        cmdline_file = proc_dir / "cmdline"
        cmdline_file.write_bytes(b"python3\x00some_script.py\x00")

        original_path_class = _helper.Path

        def patched_path(s):
            if isinstance(s, str) and s == f"/proc/{pid}/cmdline":
                return tmp_path / "proc" / str(pid) / "cmdline"
            return original_path_class(s)

        with patch.object(_helper, "Path", side_effect=patched_path):
            result = _helper._verify_recovery_pid(pid)
        assert result is False

    def test_returns_false_when_cmdline_unreadable(self):
        # Simulate permission error
        with patch.object(_helper.Path, "exists", return_value=True), \
             patch.object(_helper.Path, "read_bytes", side_effect=PermissionError):
            result = _helper._verify_recovery_pid(1)
        assert result is False


# ---------------------------------------------------------------------------
# _cmd_recovery_pause / stop / status — stale PID guard
# ---------------------------------------------------------------------------

class TestStalePidGuard:
    """pause/stop/status must refuse to signal a non-ddrescue PID."""

    def _setup_pid_file(self, pid: int):
        _helper._RECOVERY_PID_FILE.write_text(str(pid))

    def _cleanup_pid_file(self):
        _helper._RECOVERY_PID_FILE.unlink(missing_ok=True)

    def test_pause_rejects_non_ddrescue_pid(self):
        self._setup_pid_file(99997)
        try:
            with (
                patch.object(_helper, "_read_recovery_session", return_value={"pid": 99997}),
                patch.object(_helper, "_verify_recovery_session", return_value=True),
                patch.object(_helper, "_verify_recovery_pid", return_value=False),
                patch.object(_helper, "_clear_recovery_session"),
            ):
                rc, payload = _capture(_helper._cmd_recovery_pause, _make_logger())
            assert rc == 1
            assert payload["ok"] is False
            assert payload["error"] == "pid_not_ddrescue"
        finally:
            self._cleanup_pid_file()

    def test_stop_clears_stale_session(self):
        self._setup_pid_file(99996)
        try:
            with (
                patch.object(_helper, "_read_recovery_session", return_value={"pid": 99996}),
                patch.object(_helper, "_verify_recovery_session", return_value=False),
                patch.object(_helper, "_clear_recovery_session") as mock_clear,
            ):
                rc, payload = _capture(_helper._cmd_recovery_stop, _make_logger())
            assert rc == 0
            assert payload["ok"] is True
            assert "stale" in payload.get("note", "")
            mock_clear.assert_called_once()
        finally:
            self._cleanup_pid_file()

    def test_status_reports_not_running_for_stale_session(self):
        self._setup_pid_file(99995)
        try:
            with (
                patch.object(_helper, "_read_recovery_session", return_value={"pid": 99995}),
                patch.object(_helper, "_verify_recovery_session", return_value=False),
                patch.object(_helper, "_clear_recovery_session"),
            ):
                rc, payload = _capture(_helper._cmd_recovery_status, _make_logger())
            assert rc == 0
            assert payload["ok"] is True
            assert payload["running"] is False
        finally:
            self._cleanup_pid_file()

    def test_pause_proceeds_for_valid_ddrescue_pid(self):
        self._setup_pid_file(99994)
        try:
            with (
                patch.object(_helper, "_read_recovery_session", return_value={"pid": 99994}),
                patch.object(_helper, "_verify_recovery_session", return_value=True),
                patch.object(_helper, "_verify_recovery_pid", return_value=True),
                patch("os.kill", return_value=None),
            ):
                rc, payload = _capture(_helper._cmd_recovery_pause, _make_logger())
            assert rc == 0
            assert payload["ok"] is True
            assert payload["action"] == "SIGINT"
        finally:
            self._cleanup_pid_file()


# ---------------------------------------------------------------------------
# _cmd_recovery_run — supervisor must re-validate every parameter (pkexec path)
# ---------------------------------------------------------------------------

class TestRecoveryRunValidation:
    """recovery-run is pkexec-reachable: bad params must be refused (rc=2)
    BEFORE any subprocess is spawned."""

    def _call(self, **over):
        args = dict(
            tool="ddrescue",
            source="/dev/sdz",
            destination="/dev/sdy",
            mapfile="/tmp/recovery-test.map",
            phase="FAST_COPY",
            profile="balanced",
            max_retries=-1,
            logger=_make_logger(),
        )
        args.update(over)
        with patch.object(_helper.subprocess, "Popen") as popen:
            rc = _helper._cmd_recovery_run(**args)
        return rc, popen

    def test_mapfile_outside_safe_prefixes_rejected(self):
        rc, popen = self._call(mapfile="/etc/cron.d/evil.map")
        assert rc == 2
        popen.assert_not_called()

    def test_mapfile_traversal_rejected(self):
        rc, popen = self._call(mapfile="/tmp/../../etc/evil.map")
        assert rc == 2
        popen.assert_not_called()

    def test_unknown_tool_rejected(self):
        rc, popen = self._call(tool="shred")
        assert rc == 2
        popen.assert_not_called()

    def test_invalid_phase_rejected(self):
        rc, popen = self._call(phase="NUKE")
        assert rc == 2
        popen.assert_not_called()

    def test_invalid_source_rejected(self):
        rc, popen = self._call(source="/tmp/not-a-device")
        assert rc == 2
        popen.assert_not_called()

    def test_invalid_destination_rejected(self):
        rc, popen = self._call(destination="/etc/shadow")
        assert rc == 2
        popen.assert_not_called()


# ---------------------------------------------------------------------------
# _cmd_recovery_process_check — read-only liveness (не потребляет exit_code)
# ---------------------------------------------------------------------------

class TestRecoveryProcessCheck:
    """recovery-process-check проверяет живость процесса, НИКОГДА не удаляя
    session-файл и не забирая записанный exit_code (его доставляет
    recovery-status worker'у SafeCopy). Неподтверждённое завершение
    (pid мёртв без exit_code) → confirmed=False, а не «не работает»."""

    def test_no_session_is_confirmed_idle(self):
        rc, payload = _capture(
            _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["ok"] is True
        assert payload["running"] is False
        assert payload["confirmed"] is True

    def test_finished_session_not_consumed(self):
        session = {"pid": 99991, "exit_code": 0}
        with (
            patch.object(_helper, "_read_recovery_session",
                         return_value=session),
            patch.object(_helper, "_clear_recovery_session") as mock_clear,
        ):
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        assert payload["confirmed"] is True
        assert payload["note"] == "finished"
        mock_clear.assert_not_called()

    def test_live_process_running(self):
        session = {"pid": 99990, "tool": "ddrescue"}
        with (
            patch.object(_helper, "_read_recovery_session",
                         return_value=session),
            patch.object(_helper, "_verify_recovery_session",
                         return_value=True),
            patch.object(_helper, "_clear_recovery_session") as mock_clear,
        ):
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is True
        assert payload["confirmed"] is True
        assert payload["pid"] == 99990
        mock_clear.assert_not_called()

    def test_dead_pid_without_exit_code_is_unconfirmed(self):
        # Процесс умер, не записав exit_code — завершение не подтверждено:
        # потомок recovery-инструмента мог остаться сиротой.
        session = {"pid": 99989}
        with (
            patch.object(_helper, "_read_recovery_session",
                         return_value=session),
            patch.object(_helper, "_verify_recovery_session",
                         return_value=False),
            patch.object(_helper, "_clear_recovery_session") as mock_clear,
        ):
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        assert payload["confirmed"] is False
        mock_clear.assert_not_called()

    def test_corrupt_session_is_unconfirmed(self, tmp_path, monkeypatch):
        # Реальный парсер: битый JSON в session-файле → «не подтверждено»,
        # а не «сессии нет» — файл существует, доверять ему нельзя.
        _helper._RECOVERY_SESSION_FILE.write_text("{broken json")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE",
            tmp_path / "no-legacy.session.json")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", tmp_path / "no-legacy.pid")
        with patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        assert payload["confirmed"] is False
        mock_clear.assert_not_called()

    def test_supervisor_alive_no_exit_code_is_running(
            self, tmp_path, monkeypatch):
        # Живой супервизор, exit_code ещё не записан → running.
        # Реальный _read/_write путь (fixture указывает state-файлы в tmp).
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE",
            tmp_path / "no-legacy.session.json")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", tmp_path / "no-legacy.pid")
        assert _helper._write_recovery_session(
            pid=os.getpid(), argv=["ddrescue"],
            source="/dev/sdz", destination="/dev/sdy",
            mapfile="/tmp/recovery-test.map",
            logfile="/tmp/recovery-test.log", phase="FAST_COPY")
        with patch.object(_helper, "_verify_recovery_pid",
                          return_value=True):
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is True
        assert payload["confirmed"] is True
        assert payload["pid"] == os.getpid()
        # session-файл не потреблён — на месте
        assert _helper._RECOVERY_SESSION_FILE.exists()


class TestLegacyRecoveryFiles:
    """Fallback на /tmp (world-writable) доверяется только root-owned
    regular-файлу с правами <=0o600 — иначе любой локальный пользователь
    подделывает session/exit_code и обходит занятость."""

    def _plant(self, tmp_path, monkeypatch, name, text):
        f = tmp_path / name
        f.write_text(text)
        return f

    def test_forged_legacy_session_ignored(self, tmp_path, monkeypatch):
        # Файл «записан обычным пользователем» (st_uid != 0 в тесте) —
        # подделанный живой pid не должен быть принят.
        forged = tmp_path / "diskmanager-recovery.session.json"
        forged.write_text(json.dumps({"pid": os.getpid()}))
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE", forged)
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", tmp_path / "absent.pid")
        session = _helper._read_recovery_session()
        assert session is None  # подделка проигнорирована

    def test_forged_legacy_pid_file_ignored(self, tmp_path, monkeypatch):
        forged_pid = tmp_path / "diskmanager-recovery.pid"
        forged_pid.write_text(str(os.getpid()))
        monkeypatch.setattr(_helper, "_RECOVERY_PID_FILE",
                            tmp_path / "absent.pid")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", forged_pid)
        assert _helper._read_recovery_pid() is None

    def test_root_owned_legacy_session_accepted(
            self, tmp_path, monkeypatch):
        # Положительный путь: root-owned regular file 0o600 — доверяем.
        legacy = tmp_path / "diskmanager-recovery.session.json"
        legacy.write_text(json.dumps({"pid": 4242, "exit_code": 1}))
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE", legacy)
        fake_st = os.stat_result((0o100600, 1, 1, 1, 0, 0, 42, 0, 0, 0))
        monkeypatch.setattr(_helper.os, "fstat", lambda _fd: fake_st)
        session = _helper._read_recovery_session()
        assert session == {"pid": 4242, "exit_code": 1}

    def test_world_writable_legacy_session_ignored(
            self, tmp_path, monkeypatch):
        # Даже root-owned файл с правами 0o666 не доверяем.
        legacy = tmp_path / "diskmanager-recovery.session.json"
        legacy.write_text(json.dumps({"pid": 4242, "exit_code": 0}))
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE", legacy)
        fake_st = os.stat_result((0o100666, 1, 1, 1, 0, 0, 42, 0, 0, 0))
        monkeypatch.setattr(_helper.os, "fstat", lambda _fd: fake_st)
        assert _helper._read_recovery_session() is None


class TestLegacyFifoAndModes:
    """Доп. случаи доверия к /tmp-файлам: FIFO (DoS через блокирующий open)
    и слишком широкие права."""

    def test_fifo_legacy_session_ignored_not_hanging(
            self, tmp_path, monkeypatch):
        # mkfifo от любого пользователя: os.open(O_RDONLY) без O_NONBLOCK
        # висел бы навечно на root-helper'е — все recovery-команды встали бы.
        import threading
        fifo = tmp_path / "diskmanager-recovery.session.json"
        os.mkfifo(fifo)
        monkeypatch.setattr(
            _helper, "_RECOVERY_SESSION_FILE", tmp_path / "absent.session")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE", fifo)
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", tmp_path / "absent.pid")
        result: list = []
        errors: list = []

        def _run():
            try:
                result.append(_helper._read_recovery_session())
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), "_read_recovery_session завис на FIFO"
        assert not errors, f"исключение в потоке: {errors}"
        assert result == [None]

    def test_mode_0644_legacy_session_ignored(self, tmp_path, monkeypatch):
        # world-readable (и тем более writable) legacy-файл не доверяем,
        # даже если владелец root.
        legacy = tmp_path / "diskmanager-recovery.session.json"
        legacy.write_text(json.dumps({"pid": 4242, "exit_code": 0}))
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE", legacy)
        fake_st = os.stat_result((0o100644, 1, 1, 1, 0, 0, 42, 0, 0, 0))
        monkeypatch.setattr(_helper.os, "fstat", lambda _fd: fake_st)
        assert _helper._read_recovery_session() is None


class TestRecoveryProcessCheckCorruptPid:
    def test_valid_json_nonint_pid_is_unconfirmed(
            self, tmp_path, monkeypatch):
        # Валидный JSON, но pid не int — файл есть, доверять нельзя.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": "not-an-int", "tool": "ddrescue"}))
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_SESSION_FILE",
            tmp_path / "no-legacy.session.json")
        monkeypatch.setattr(
            _helper, "_LEGACY_RECOVERY_PID_FILE", tmp_path / "no-legacy.pid")
        with patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_process_check, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        assert payload["confirmed"] is False
        mock_clear.assert_not_called()


class TestRecoveryRunDeviceOpLock:
    """recovery-run держит общий per-device op lock на всё время копии —
    badblocks/scan/remap на этих дисках видят device_busy."""

    def _call(self, **over):
        args = dict(
            tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
            mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
            profile="balanced", max_retries=-1, logger=_make_logger(),
        )
        args.update(over)
        return _helper._cmd_recovery_run(**args)

    def _hold(self, device):
        import fcntl
        lock_path = _helper._device_op_lock_path(device)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def test_busy_destination_refused(self, tmp_path, monkeypatch):
        import fcntl
        monkeypatch.setattr(
            _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
        fd = self._hold("/dev/sdy")
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = self._call()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()

    def test_op_locks_held_for_child_duration(self, tmp_path, monkeypatch):
        """Пока дочерний ddrescue работает — оба диска заняты общим lock'ом;
        после завершения — свободны."""
        observed = {}

        class _Child:
            def wait(self):
                return 0

            def send_signal(self, sig):
                pass

        def fake_popen(argv, **kw):
            for dev in ("/dev/sdz", "/dev/sdy"):
                fd, err = _helper._try_device_op_lock(dev)
                observed[dev] = err
                if fd is not None:
                    _helper._release_device_op_lock(fd)
            return _Child()

        monkeypatch.setattr(
            _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
        with patch.object(_helper.subprocess, "Popen", fake_popen):
            rc = self._call()
        assert rc == 0
        assert observed == {"/dev/sdz": "device_busy",
                            "/dev/sdy": "device_busy"}
        for dev in ("/dev/sdz", "/dev/sdy"):
            fd, err = _helper._try_device_op_lock(dev)
            assert fd is not None and err is None, dev
            _helper._release_device_op_lock(fd)


# ---------------------------------------------------------------------------
# _cmd_recovery_resume — expected destination identity (P1: подменённый
# на том же /dev-пути диск не должен получить карту старой сессии)
# ---------------------------------------------------------------------------

class TestResumeExpectedIdentity:
    """--expect-{source,destination}-{serial,model}: сверка с живым lsblk.

    Отсутствующие ожидания = прежнее поведение (обратная совместимость).
    """

    def _run_resume(self, **kw):
        return _capture(
            _helper._cmd_recovery_resume,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger(), **kw,
        )

    def _lsblk_meta(self, mapping):
        def meta(device):
            return mapping.get(device, {"model": "", "serial": ""})
        return meta

    def test_destination_serial_mismatch_refused(self):
        """Замена назначения на том же /dev-пути → отказ до спавна."""
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sdb": {"model": "M2", "serial": "SN-NEW"},
                         })),
            patch.object(_helper.subprocess, "Popen") as popen,
        ):
            rc, payload = self._run_resume(expected_destination_serial="SN-OLD")
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "destination_serial_mismatch"
        assert payload["device"] == "/dev/sdb"
        popen.assert_not_called()

    def test_destination_model_mismatch_refused(self):
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sdb": {"model": "Other", "serial": "SN1"},
                         })),
            patch.object(_helper.subprocess, "Popen") as popen,
        ):
            rc, payload = self._run_resume(expected_destination_model="M1")
        assert rc == 2
        assert payload["error"] == "destination_model_mismatch"
        popen.assert_not_called()

    def test_destination_serial_unknown_refused(self):
        """Ожидание задано, а live-serial не читается → отказ (не пропуск)."""
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sdb": {"model": "M2", "serial": ""},
                         })),
            patch.object(_helper.subprocess, "Popen") as popen,
        ):
            rc, payload = self._run_resume(expected_destination_serial="SN1")
        assert rc == 2
        assert payload["error"] == "destination_serial_unknown"
        popen.assert_not_called()

    def test_source_serial_mismatch_refused(self):
        """Тот же гвард для источника — по образцу назначения."""
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sda": {"model": "M1", "serial": "SN-NEW"},
                         })),
            patch.object(_helper.subprocess, "Popen") as popen,
        ):
            rc, payload = self._run_resume(expected_source_serial="SN-OLD")
        assert rc == 2
        assert payload["error"] == "source_serial_mismatch"
        assert payload["device"] == "/dev/sda"
        popen.assert_not_called()

    def test_expected_serial_for_image_destination_refused(self):
        """Serial-ожидание для image-файла назначения проверить нечем → отказ."""
        rc, payload = _capture(
            _helper._cmd_recovery_resume,
            "/dev/sda", "/tmp/diskmanager/disk.img",
            "/tmp/r.map", "/tmp/r.log", "FAST_COPY", _make_logger(),
            expected_destination_serial="SN1",
        )
        assert rc == 2
        assert payload["error"] == "destination_identity_not_applicable"

    def test_matching_identity_proceeds(self):
        """Совпавший serial → проверка пройдена, доходим до спавна runner'а."""
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sda": {"model": "M1", "serial": "SN-A"},
                             "/dev/sdb": {"model": "M2", "serial": "SN-B"},
                         })),
            patch.object(_helper.subprocess, "Popen",
                         side_effect=FileNotFoundError("ddrescue")),
        ):
            rc, payload = self._run_resume(
                expected_source_serial="SN-A",
                expected_destination_serial="SN-B",
            )
        # Идентичность прошла — упали уже на отсутствующем бинаре.
        assert payload.get("error") == "tool_not_found"

    def test_media_change_behind_same_serial_refused(self):
        """Ридер отдаёт один серийник на все карты — решает метка подключения."""
        meta = self._lsblk_meta({
            "/dev/sda": {"model": "M1", "serial": "SN-A"},
            "/dev/sdb": {"model": "M2", "serial": "SN-B"},
        })
        live = {"/dev/sda": "7-100", "/dev/sdb": "9-100"}
        with (
            patch.object(_helper, "_get_lsblk_meta", side_effect=meta),
            patch.object(_helper, "_media_state", side_effect=live.get),
            patch.object(_helper.subprocess, "Popen",
                         side_effect=FileNotFoundError("ddrescue")) as popen,
        ):
            want = dict(expected_source_serial="SN-A",
                        expected_destination_serial="SN-B",
                        expected_source_state="7-100",
                        expected_destination_state="9-100")
            _rc, payload = self._run_resume(**want)
            assert payload.get("error") == "tool_not_found"
            argv = popen.call_args[0][0]
            assert argv[argv.index("--expect-source-state") + 1] == "7-100"
            assert argv[argv.index("--expect-destination-state") + 1] == "9-100"

            popen.reset_mock()
            live["/dev/sda"] = "8-100"
            rc, payload = self._run_resume(**want)
            assert rc == 2 and payload["error"] == "source_media_changed"
            live.update({"/dev/sda": "7-100", "/dev/sdb": "10-100"})
            rc, payload = self._run_resume(**want)
            assert rc == 2 and payload["error"] == "destination_media_changed"
            assert _helper._cmd_recovery_run(
                tool="ddrescue", source="/dev/sda", destination="/dev/sdb",
                mapfile="/tmp/r.map", phase="FAST_COPY", profile="balanced",
                max_retries=-1, logger=_make_logger(), **want) == 2
            popen.assert_not_called()

    def test_no_expectations_keeps_old_behavior(self):
        """Без expect-* — прежнее поведение: serial не проверяется вовсе."""
        with patch.object(_helper.subprocess, "Popen",
                          side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_resume()
        assert payload.get("error") == "tool_not_found"

    def test_recovery_run_rechecks_destination_identity(self):
        """recovery-run (pkexec-путь) повторно сверяет идентификатор —
        прямой вызов не обходит проверку resume."""
        with (
            patch.object(_helper, "_get_lsblk_meta",
                         side_effect=self._lsblk_meta({
                             "/dev/sdy": {"model": "M", "serial": "SN-NEW"},
                         })),
            patch.object(_helper.subprocess, "Popen") as popen,
        ):
            rc = _helper._cmd_recovery_run(
                tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
                mapfile="/tmp/r.map", phase="FAST_COPY", profile="balanced",
                max_retries=-1, logger=_make_logger(),
                expected_destination_serial="SN-OLD",
            )
        assert rc == 2
        popen.assert_not_called()

class TestPrecheckDestinationSerial:
    """recovery-precheck должен отдавать destination_serial — UI сохраняет
    его в сессию для resume-гварда."""

    def test_precheck_returns_destination_serial(self):
        with (
            patch.object(_helper, "_get_mounts_for_device", return_value=[]),
            patch.object(_helper, "_get_device_bytes", return_value=0),
            patch.object(
                _helper, "_get_lsblk_meta",
                side_effect=lambda d: {
                    "/dev/sda": {"model": "M1", "serial": "SN-A"},
                    "/dev/sdb": {"model": "M2", "serial": "SN-B"},
                }.get(d, {})),
            patch("shutil.which", return_value="/usr/bin/ddrescue"),
        ):
            rc, payload = _capture(
                _helper._cmd_recovery_precheck,
                "/dev/sda", "/dev/sdb", "ddrescue", _make_logger(),
            )
        assert payload.get("destination_serial") == "SN-B"
        assert payload.get("destination_model") == "M2"


# ---------------------------------------------------------------------------
# device-op lock identity: раздел и его родительский диск — одни сектора,
# один lock.  Копия на /dev/sdb1 и badblocks/scan/remap на /dev/sdb не должны
# идти параллельно (P1: раньше lock'и строились по литеральным именам).
# ---------------------------------------------------------------------------

class TestDeviceOpLockWholeDiskIdentity:
    """_device_op_lock_path резолвит раздел к целому диску."""

    def test_partition_lock_path_is_parent_disk(self):
        assert (_helper._device_op_lock_path("/dev/sdb1")
                == _helper._device_op_lock_path("/dev/sdb"))
        assert (_helper._device_op_lock_path("/dev/nvme0n1p2")
                == _helper._device_op_lock_path("/dev/nvme0n1"))
        assert (_helper._device_op_lock_path("/dev/mmcblk0p1")
                == _helper._device_op_lock_path("/dev/mmcblk0"))

    def test_whole_disk_keeps_own_identity(self):
        assert (_helper._device_op_lock_path("/dev/sdb")
                != _helper._device_op_lock_path("/dev/sdc"))

    def test_op_devices_dedup_by_disk_identity(self):
        assert _helper._recovery_op_devices("/dev/sdb1", "/dev/sdb") == ["/dev/sdb"]
        assert _helper._recovery_op_devices("/dev/sdb", "/dev/sdb1") == ["/dev/sdb"]
        # раздел-источник и раздел-назначение одного диска — один lock
        assert _helper._recovery_op_devices("/dev/sdb1", "/dev/sdb2") == ["/dev/sdb"]
        assert _helper._recovery_op_devices("/dev/sda", "/dev/sdb2") == [
            "/dev/sda", "/dev/sdb"]
        # image-файл назначения lock'а не берёт
        assert _helper._recovery_op_devices("/dev/sda", "/tmp/img") == ["/dev/sda"]

    def _hold_disk_lock(self, device):
        import fcntl
        lock_path = _helper._device_op_lock_path(device)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def test_partition_copy_refused_while_disk_op_lock_held(self):
        """Целая-дисковая операция на /dev/sdb держит lock → копия на
        партицию /dev/sdb1 = device_busy (та же поверхность секторов)."""
        import fcntl
        fd = self._hold_disk_lock("/dev/sdb")
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc, payload = _capture(
                    _helper._cmd_recovery_start,
                    "/dev/sda", "/dev/sdb1", "/tmp/r.map", "/tmp/r.log",
                    "FAST_COPY", _make_logger())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "device_busy"
        assert payload["device"] == "/dev/sdb"
        popen.assert_not_called()

    def test_disk_op_refused_while_partition_copy_holds_lock(self):
        """Обратное направление: пока копия держит lock по партиции
        /dev/sdb1, sector-remap на /dev/sdb видит device_busy."""
        import fcntl
        fd = self._hold_disk_lock("/dev/sdb1")
        try:
            rc, payload = _capture(
                _helper._cmd_sector_remap,
                "/dev/sdb", "S1", 19, False, _make_logger())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "device_busy"


# ---------------------------------------------------------------------------
# recovery session lock: session-файл — синглтон. recovery-start/resume
# владеют им эксклюзивно: вторая сессия при живой → session_busy
# (не путать с device_busy — это per-disk op lock).
# ---------------------------------------------------------------------------

class TestRecoverySessionLock:
    def _run_start(self):
        return _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())

    def test_second_start_refused_while_session_live(self, monkeypatch):
        """Живая сессия (session-файл + подтверждённый pid) → второй
        start = session_busy, её файл не перетирается."""
        session = {"pid": 4242, "tool": "ddrescue", "start_ticks": 7}
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps(session))
        monkeypatch.setattr(
            _helper, "_verify_recovery_session", lambda s: True)
        with patch.object(_helper.subprocess, "Popen") as popen:
            rc, payload = self._run_start()
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_busy"
        assert payload["pid"] == 4242
        popen.assert_not_called()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == session

    def test_resume_refused_while_session_live(self, monkeypatch):
        """recovery-resume — тот же путь: живой сессии → session_busy."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "tool": "ddrescue"}))
        monkeypatch.setattr(
            _helper, "_verify_recovery_session", lambda s: True)
        rc, payload = _capture(
            _helper._cmd_recovery_resume,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())
        assert rc == 2
        assert payload["error"] == "session_busy"

    def test_start_refused_while_session_lock_held(self):
        """Держатель session lock'а (живой runner / другой start) →
        session_busy — даже до чтения session-файла."""
        import fcntl
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc, payload = self._run_start()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_busy"
        popen.assert_not_called()

    def test_start_allowed_after_finished_session(self):
        """Сессия с записанным exit_code — завершённая: новый старт проходит
        до спавна runner'а (падаем на отсутствии бинаря)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        with patch.object(_helper.subprocess, "Popen",
                          side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_start()
        assert payload.get("error") == "tool_not_found"
        # Отклонённый старт НЕ съедает несчитанный результат: владелец
        # ещё получит exit_code через recovery-status — завершённый
        # дескриптор очищается только после успешного спавна.
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_finished_result_survives_device_busy_refusal(self):
        """Завершённая сессия + device_busy на диске назначения → отказ,
        но exit_code прошлой сессии остаётся нетронутым."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        lock_path = _helper._device_op_lock_path("/dev/sdb")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        dev_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(dev_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc, payload = _capture(
                    _helper._cmd_recovery_start,
                    "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
                    "FAST_COPY", _make_logger())
        finally:
            fcntl.flock(dev_fd, fcntl.LOCK_UN)
            os.close(dev_fd)
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "device_busy"
        popen.assert_not_called()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_finished_result_survives_spawn_failure(self):
        """Завершённая сессия + сбой спавна runner'а (tool_not_found) →
        exit_code прошлой сессии цел — её polling-worker его получит."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        with patch.object(_helper.subprocess, "Popen",
                          side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_start()
        assert payload.get("error") == "tool_not_found"
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_successful_start_replaces_finished_session(self):
        """Спавн прошёл → завершённый дескриптор замещается новой сессией
        (старое состояние не протекает в новый прогон)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        with patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc), \
             patch.object(
                 _helper, "_wait_for_recovery_runner_ready",
                 return_value=True):
            rc, payload = self._run_start()
        assert payload["ok"] is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 4243
        assert "exit_code" not in data

    def test_status_running_while_supervisor_finishing(self):
        """Окно публикации результата: exit_code записан, но session lock
        ещё у супервизора → status отвечает running и результат НЕ
        потребляется (иначе следующий start упал бы в session_busy).
        После освобождения лока — finished + consume."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0,
                        "finished_at": "2024-01-01T00:00:00+00:00"}))
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 0
        assert payload["ok"] is True
        assert payload["running"] is True
        # результат не потреблён — session-файл на месте
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text())["exit_code"] == 0
        # лок свободен → результат отдан и потреблён
        rc, payload = _capture(_helper._cmd_recovery_status, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        assert payload["note"] == "finished"
        assert payload["exit_code"] == 0
        assert not _helper._RECOVERY_SESSION_FILE.exists()

    def test_start_allowed_after_stale_session(self, monkeypatch):
        """Мёртвый pid без exit_code — протухшая сессия: старт разрешён."""
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({"pid": 424242}))
        monkeypatch.setattr(
            _helper, "_verify_recovery_session", lambda s: False)
        with patch.object(_helper.subprocess, "Popen",
                          side_effect=FileNotFoundError("ddrescue")):
            rc, payload = self._run_start()
        assert payload.get("error") == "tool_not_found"

    def test_recovery_run_refuses_when_session_lock_held(self):
        """Прямой pkexec recovery-run при занятой сессии → отказ rc=2 БЕЗ
        записи exit_code — session-файл чужой сессии не перетирается."""
        import fcntl
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen, \
                 patch.object(
                     _helper, "_record_recovery_exit_code") as record:
                rc = _helper._cmd_recovery_run(
                    tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
                    mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
                    profile="balanced", max_retries=-1,
                    logger=_make_logger())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()
        record.assert_not_called()

    def test_recovery_run_holds_session_lock_for_child_duration(
            self, monkeypatch):
        """Пока работает дочерний ddrescue — session lock занят; после
        прогона освобождён (следующий start не увидит session_busy)."""
        import fcntl
        observed = {}

        class _Child:
            def wait(self):
                return 0

            def send_signal(self, sig):
                pass

        def fake_popen(argv, **kw):
            fd2 = os.open(
                _helper._recovery_session_lock_path(), os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    observed["held"] = False
                except OSError:
                    observed["held"] = True
            finally:
                os.close(fd2)
            return _Child()

        monkeypatch.setattr(
            _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
        with patch.object(_helper.subprocess, "Popen", fake_popen):
            rc = _helper._cmd_recovery_run(
                tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
                mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
                profile="balanced", max_retries=-1, logger=_make_logger())
        assert rc == 0
        assert observed["held"] is True, "session lock must cover the run"
        fd2 = os.open(_helper._recovery_session_lock_path(), os.O_RDWR)
        try:
            fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            fcntl.flock(fd2, fcntl.LOCK_UN)
            os.close(fd2)

    def test_exit_code_not_recorded_into_foreign_session(self, monkeypatch):
        """Pid-гвард: session-файл чужой сессии не получает наш exit_code."""
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({"pid": 424242}))
        _helper._record_recovery_exit_code(0, _make_logger())
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data == {"pid": 424242}

    def test_finished_result_survives_session_write_failure(self):
        """Сбой публикации нового дескриптора: runner убит, ответ
        session_write_failed — а несчитанный exit_code прежнего владельца
        ВОССТАНОВЛЕН (дескриптор замещается атомарно, без pre-clear)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        _helper._RECOVERY_PID_FILE.write_text("4242")
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch.object(
                _helper, "_write_recovery_session", return_value=False),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "session_write_failed"
        killpg.assert_called_once()
        # Прежний дескриптор на месте — polling-worker ещё заберёт
        # результат через recovery-status.
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}
        assert _helper._RECOVERY_PID_FILE.read_text() == "4242"

    def test_successful_start_drops_legacy_shadow(self):
        """После успешной публикации legacy-файлы убраны — не воскреснут
        как «старое» состояние после consume первичного дескриптора."""
        _helper._LEGACY_RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 31337, "exit_code": 0}))
        _helper._LEGACY_RECOVERY_PID_FILE.write_text("31337")
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        with patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc), \
             patch.object(
                 _helper, "_wait_for_recovery_runner_ready",
                 return_value=True):
            rc, payload = self._run_start()
        assert payload["ok"] is True
        assert not _helper._LEGACY_RECOVERY_SESSION_FILE.exists()
        assert not _helper._LEGACY_RECOVERY_PID_FILE.exists()


# ---------------------------------------------------------------------------
# recovery-run start handshake: runner ждёт СВОЙ дескриптор перед exec
# инструмента — быстрый финиш не теряет exit_code (P2: файл ещё держал
# прежний pid, запись молча пропадала → «неизвестный провал»).
# ---------------------------------------------------------------------------

class TestRecoveryRunStartHandshake:
    """Runner, заспавненный recovery-start (inherited session lock fd),
    запускает инструмент только после появления своего pid в session-файле."""

    def _hold_inherited_lock(self, monkeypatch):
        """Эмуляция спавна start'ом: залоченный session lock + env-fd.

        Runner в проде — отдельный процесс и закрывает свой inherited fd
        при выходе; в тесте процесс один, поэтому в env отдаём dup — наша
        копия держит лок до cleanup.
        """
        import fcntl
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inherited = os.dup(fd)
        monkeypatch.setenv(_helper._SESSION_LOCK_ENV, str(inherited))
        return fd

    def _call_run(self):
        return _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
            mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
            profile="balanced", max_retries=-1, logger=_make_logger())

    def test_runner_records_exit_code_after_delayed_publish(self, monkeypatch):
        """P2-регрессия: инструмент финиширует мгновенно, а дескриптор
        публикуется родителем с задержкой → exit_code всё равно записан
        (раньше файл ещё держал чужой pid и запись молча терялась)."""
        import fcntl
        import threading
        import time
        # Прежний завершённый дескриптор — как в реальном start'е.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fd = self._hold_inherited_lock(monkeypatch)
        try:
            def publish():
                time.sleep(0.2)
                _helper._write_recovery_session(
                    pid=os.getpid(), argv=["ddrescue"],
                    source="/dev/sdz", destination="/dev/sdy",
                    mapfile="/tmp/r.map", logfile="/tmp/r.log",
                    phase="FAST_COPY", tool="ddrescue")
                # Третья фаза: как настоящий родитель — отпускаем
                # runner'а (go) только после его runner_ready ack.
                for _ in range(100):
                    try:
                        data = json.loads(
                            _helper._RECOVERY_SESSION_FILE.read_text())
                        if (data.get("pid") == os.getpid()
                                and data.get("runner_ready")):
                            break
                    except Exception:
                        pass
                    time.sleep(0.05)
                _helper._flag_recovery_session_field(
                    "go", True, pid=os.getpid())
            t = threading.Thread(target=publish)
            t.start()

            class _Child:
                def wait(self):
                    return 0

                def send_signal(self, sig):
                    pass

            with patch.object(
                    _helper.subprocess, "Popen", return_value=_Child()):
                rc = self._call_run()
            t.join(timeout=5)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 0
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == os.getpid()
        assert data["exit_code"] == 0

    def test_runner_refuses_when_marker_never_published(self, monkeypatch):
        """Родитель умер до публикации → runner НЕ запускает инструмент
        (писать в destination без способа отчитаться нельзя) и чужой
        дескриптор не трогает."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({"pid": 4242}))
        fd = self._hold_inherited_lock(monkeypatch)
        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_START_TIMEOUT", 0.5)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = self._call_run()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {"pid": 4242}

    def test_direct_call_skips_handshake(self, monkeypatch):
        """Прямой pkexec recovery-run (без inherited fd) — прежнее
        поведение: лок берётся самим runner'ом, ожидания нет."""
        monkeypatch.delenv(_helper._SESSION_LOCK_ENV, raising=False)

        class _Child:
            def wait(self):
                return 0

            def send_signal(self, sig):
                pass

        monkeypatch.setattr(
            _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
        with patch.object(
                _helper.subprocess, "Popen", return_value=_Child()) as popen:
            rc = self._call_run()
        assert rc == 0
        popen.assert_called_once()

    def test_runner_execs_tool_after_go(self, monkeypatch):
        """Третья фаза: родитель успел отпустить runner'а — `go` в его
        дескрипторе → инструмент стартует."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s",
                        "go": True}))
        fd = self._hold_inherited_lock(monkeypatch)

        class _Child:
            def wait(self):
                return 0

            def send_signal(self, sig):
                pass

        try:
            with patch.object(
                    _helper.subprocess, "Popen",
                    return_value=_Child()) as popen:
                rc = self._call_run()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 0
        popen.assert_called_once()

    def test_runner_exits_without_tool_when_parent_aborts(
            self, monkeypatch):
        """Гонка таймаута: родитель решил failed, runner уже ждёт go —
        увидев `aborted`, выходит НЕ запуская инструмент."""
        import fcntl
        import threading
        import time
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        fd = self._hold_inherited_lock(monkeypatch)
        try:
            def abort():
                time.sleep(0.2)
                _helper._flag_recovery_session_field(
                    "aborted", True, pid=os.getpid())
            t = threading.Thread(target=abort)
            t.start()
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = self._call_run()
            t.join(timeout=5)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()

    def test_runner_go_timeout_exits_without_tool(self, monkeypatch):
        """`go` так и не пришёл → bounded wait истекает, инструмент не
        запускается (rc=2) — runner'а без разрешения не бывает."""
        import fcntl
        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_GO_TIMEOUT", 0.3)
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        fd = self._hold_inherited_lock(monkeypatch)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = self._call_run()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()

    def test_runner_records_go_timeout_as_terminal_state(self, monkeypatch):
        """P2: go-дедлайн истёк — runner пишет exit_code=2 +
        error=go_timeout в СВОЙ дескриптор: отставший родитель увидит
        завершённый запуск, а не протухший runner_ready-ack (иначе он
        отпустил бы `go` несуществующему читателю и ответил ok)."""
        import fcntl
        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_GO_TIMEOUT", 0.3)
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        fd = self._hold_inherited_lock(monkeypatch)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = self._call_run()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == os.getpid()
        assert data["runner_ready"] is True
        assert data["exit_code"] == 2
        assert data["error"] == "go_timeout"
        assert data["finished_at"]

    def test_runner_revalidates_identity_after_handshake(self, monkeypatch):
        """P1: destination-узел подменён другим диском во время
        marker→ready→go → повторная проверка serial ПОСЛЕ go и op-lock'ов
        отклоняет запуск: инструмент не стартует, а в дескриптор записан
        exit_code=2 + identity-mismatch (дескриптор не теряется)."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s",
                        "go": True}))
        fd = self._hold_inherited_lock(monkeypatch)
        # 1-я проверка (до handshake): диск на месте.
        # 2-я проверка (после go + op locks): тот же /dev/sdy — другой
        # serial (udev-переназначение в окне handshake).
        metas = iter([
            {"serial": "SN-EXPECTED", "model": "M"},
            {"serial": "SN-REPLACED", "model": "M"},
        ])
        monkeypatch.setattr(
            _helper, "_get_lsblk_meta", lambda dev: next(metas))
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = _helper._cmd_recovery_run(
                    tool="ddrescue", source="/dev/sdz",
                    destination="/dev/sdy",
                    mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
                    profile="balanced", max_retries=-1,
                    logger=_make_logger(),
                    expected_destination_serial="SN-EXPECTED")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == os.getpid()
        assert data["exit_code"] == 2
        assert data["error"] == "destination_serial_mismatch"

    def test_runner_revalidates_source_identity_after_handshake(
            self, monkeypatch):
        """P1 (source): подмена касается и читаемого диска — читать
        чужой диск как источник тоже нельзя."""
        import fcntl
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s",
                        "go": True}))
        fd = self._hold_inherited_lock(monkeypatch)
        metas = iter([
            {"serial": "SN-SRC", "model": "M"},
            {"serial": "SN-SRC-OTHER", "model": "M"},
        ])
        monkeypatch.setattr(
            _helper, "_get_lsblk_meta", lambda dev: next(metas))
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = _helper._cmd_recovery_run(
                    tool="ddrescue", source="/dev/sdz",
                    destination="/dev/sdy",
                    mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
                    profile="balanced", max_retries=-1,
                    logger=_make_logger(),
                    expected_source_serial="SN-SRC")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["exit_code"] == 2
        assert data["error"] == "source_serial_mismatch"


# ---------------------------------------------------------------------------
# Publish ordering (marker = last step) + session-lock guarded stale cleanup
# ---------------------------------------------------------------------------

class TestPublishOrderAndGuardedCleanup:
    """A2: runner освобождается только ПОСЛЕДНИМ шагом публикации;
    stale-cleanup status/pause/stop — только под пробой session-lock
    с повторным чтением дескриптора, иначе concurrent start теряет
    свежее опубликованное session."""

    def _hold_session_lock(self):
        import fcntl
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def _release_session_lock(self, fd):
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def test_session_marker_is_last_publish_step(self, monkeypatch):
        """HIGH-регрессия: replace session JSON (маркер, отпускающий
        runner'а на exec инструмента) — ПОСЛЕДНИЙ шаг: pid-файл к этому
        моменту уже записан. Иначе сбой после маркера убивал бы уже
        запущенный инструмент (запись в destination могла начаться)."""
        observed = {}
        real_replace = os.replace

        def spy_replace(src, target):
            if Path(target) == _helper._RECOVERY_SESSION_FILE:
                observed["pid_at_marker"] = (
                    _helper._RECOVERY_PID_FILE.read_text())
            return real_replace(src, target)

        monkeypatch.setattr(_helper.os, "replace", spy_replace)
        assert _helper._write_recovery_session(
            pid=987654, argv=["ddrescue"], source="/dev/sdz",
            destination="/dev/sdy", mapfile="/tmp/r.map",
            logfile="/tmp/r.log", phase="FAST_COPY")
        assert observed["pid_at_marker"] == "987654"
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 987654

    def test_failed_publish_never_creates_marker(self, monkeypatch):
        """Сбой fallible-шага (запись pid-файла) ДО маркера → session JSON
        не появляется: runner в _wait_for_recovery_session_marker не
        освобождается → инструмент НИКОГДА не стартует."""
        broken_pid_file = MagicMock()
        broken_pid_file.write_text.side_effect = OSError("disk full")
        broken_pid_file.read_text.side_effect = OSError("disk full")
        monkeypatch.setattr(_helper, "_RECOVERY_PID_FILE", broken_pid_file)
        assert _helper._write_recovery_session(
            pid=987655, argv=["ddrescue"], source="/dev/sdz",
            destination="/dev/sdy", mapfile="/tmp/r.map",
            logfile="/tmp/r.log", phase="FAST_COPY") is False
        assert not _helper._RECOVERY_SESSION_FILE.exists()
        # Читатель видит отсутствие дескриптора — маркер не публиковался.
        assert _helper._read_recovery_session() is None

    def test_status_stale_cleanup_skipped_while_session_owned(self):
        """Medium-регрессия: status читает протухший pid, но session lock
        занят (публикация замены в полёте) → running/session_busy и
        дескриптор НЕ удаляется — иначе runner ждал бы стёртый маркер."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 424242}))
        fd = self._hold_session_lock()
        try:
            with patch.object(
                    _helper, "_verify_recovery_session",
                    return_value=False), \
                 patch.object(
                     _helper, "_clear_recovery_session") as mock_clear:
                rc, payload = _capture(
                    _helper._cmd_recovery_status, _make_logger())
        finally:
            self._release_session_lock(fd)
        assert rc == 0
        assert payload["ok"] is True
        assert payload["running"] is True
        assert payload["note"] == "session_busy"
        mock_clear.assert_not_called()
        assert _helper._RECOVERY_SESSION_FILE.exists()

    def test_status_does_not_delete_descriptor_replaced_mid_check(self):
        """status↔start чередование: status прочитал stale pid=424242,
        пока проверял — start опубликовал новый дескриптор. Под локом
        виден fresh с ДРУГОЙ идентичностью → чужая сессия: явный
        session_changed, дескриптор B не трогаем (не удаляем и не
        отвечаем по ней — её результат цел для своего владельца)."""
        new_desc = {"pid": os.getpid()}
        reads = [{"pid": 424242}, new_desc]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_changed"
        mock_clear.assert_not_called()

    def test_status_consumes_exit_code_recorded_mid_check(self):
        """Тот же re-read под локом подхватывает exit_code, записанный
        супервизором уже после первого чтения status'а."""
        stale_read = {"pid": 424242}
        finished = {"pid": 424242, "exit_code": 0,
                    "finished_at": "2024-01-01T00:00:00+00:00"}
        reads = [stale_read, finished, finished]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_verify_recovery_session",
                          return_value=False), \
             patch.object(_helper, "_clear_recovery_session"):
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert payload["running"] is False
        assert payload["note"] == "finished"
        assert payload["exit_code"] == 0

    def test_pause_stale_cleanup_skipped_while_session_owned(self):
        """pause при занятом session lock → session_busy без удаления —
        свежая публикация выживает."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 424242}))
        fd = self._hold_session_lock()
        try:
            with patch.object(
                    _helper, "_verify_recovery_session",
                    return_value=False), \
                 patch.object(
                     _helper, "_clear_recovery_session") as mock_clear:
                rc, payload = _capture(
                    _helper._cmd_recovery_pause, _make_logger())
        finally:
            self._release_session_lock(fd)
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_busy"
        mock_clear.assert_not_called()
        assert _helper._RECOVERY_SESSION_FILE.exists()

    def test_stop_preserves_result_recorded_mid_check(self):
        """stop прочитал живую сессию, но к чистке супервизор уже записал
        exit_code → дескриптор результата сохранён для recovery-status."""
        stale_read = {"pid": 424242}
        finished = {"pid": 424242, "exit_code": 0}
        reads = [stale_read, finished]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_verify_recovery_session",
                          return_value=False), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(_helper._cmd_recovery_stop, _make_logger())
        assert payload["ok"] is True
        assert payload["note"] == "already_finished"
        assert payload["exit_code"] == 0
        mock_clear.assert_not_called()


# ---------------------------------------------------------------------------
# P1: consume del resultado — solo si el descriptor re-leído sigue siendo
# la MISMA sesión.  status lee el resultado terminal de A, toma el lock y
# re-lee: si en medio A fue consumida y se publicó (y terminó) una sesión
# B, sin esta guarda status borra el descriptor de B y devuelve el
# exit_code de B al worker de A (A-fail 1 → 0).  La identidad esperada se
# FIJA para todo el request (—session explícita o primer descriptor
# leído): un mismatch ya no re-evalúa la sesión ajena — responde
# session_changed y deja su descriptor intacto para su dueño.
# ---------------------------------------------------------------------------

class TestStatusConsumeSessionIdentity:
    """_write_recovery_session publica un session_id único por sesión;
    el consume de recovery-status verifica que el re-read bajo lock siga
    siendo el descriptor con que entró."""

    def test_published_session_has_unique_session_id(self):
        """Cada publicación genera su session_id — distinguible aun con
        el mismo pid."""
        assert _helper._write_recovery_session(
            pid=987660, argv=["ddrescue"], source="/dev/sdz",
            destination="/dev/sdy", mapfile="/tmp/r.map",
            logfile="/tmp/r.log", phase="FAST_COPY")
        first = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert _helper._write_recovery_session(
            pid=987660, argv=["ddrescue"], source="/dev/sdz",
            destination="/dev/sdy", mapfile="/tmp/r.map",
            logfile="/tmp/r.log", phase="FAST_COPY")
        second = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert first["session_id"]
        assert first["session_id"] != second["session_id"]
        assert not _helper._same_recovery_session(first, second)

    def test_consume_rejects_descriptor_replaced_mid_check(self):
        """Replace-mid-consume: status leyó A-finalizada, pero bajo el
        lock el descriptor es de B (publicada entre lecturas).  La
        identidad está fijada para todo el request → session_changed,
        el descriptor de B queda intacto para su propio dueño (reportar
        "running pid=B" aquí haría girar en falso al worker de A)."""
        a_finished = {"pid": 424241, "session_id": "sessA",
                      "exit_code": 1,
                      "finished_at": "2024-01-01T00:00:00+00:00"}
        b_live = {"pid": os.getpid(), "session_id": "sessB",
                  "tool": "ddrescue"}
        reads = [a_finished, b_live]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_changed"
        # El descriptor de B no se consume ni se borra.
        mock_clear.assert_not_called()

    def test_consume_rejects_replaced_finished_session(self):
        """A-fin reemplazada por B-fin entre lecturas — el caso original
        del defecto: el exit_code=1 de A se "convertía" en el 0 de B.
        Ahora: session_changed, el resultado de B NO se consume."""
        a_finished = {"pid": 424241, "session_id": "sessA", "exit_code": 1}
        b_finished = {"pid": 424243, "session_id": "sessB", "exit_code": 0,
                      "finished_at": "2024-02-02T00:00:00+00:00"}
        reads = [a_finished, b_finished]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_changed"
        # El exit_code de B jamás llega al requester de A.
        assert "exit_code" not in payload
        mock_clear.assert_not_called()

    def test_consume_result_already_taken_concurrently(self):
        """Consumo concurrente: otro poll ya se llevó el resultado de A —
        bajo el lock ya no hay descriptor → not running, sin doble
        borrado."""
        a_finished = {"pid": 424241, "session_id": "sessA", "exit_code": 1}
        reads = [a_finished, None]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert rc == 0
        assert payload["running"] is False
        mock_clear.assert_not_called()

    def test_consume_rejects_replaced_stale_session(self):
        """A-fin reemplazada por un descriptor B MUERTO sin exit_code:
        igual que con una B viva/finalizada — la identidad está fijada,
        B es ajena → session_changed y su descriptor no se limpia desde
        un request que no la fijó."""
        a_finished = {"pid": 424241, "session_id": "sessA", "exit_code": 1}
        b_dead = {"pid": 424242, "session_id": "sessB"}
        reads = [a_finished, b_dead]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger())
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_changed"
        mock_clear.assert_not_called()

    # -----------------------------------------------------------------
    # --session: identidad esperada fijada por el caller (worker)
    # -----------------------------------------------------------------

    def test_status_with_expected_session_rejects_foreign_descriptor(self):
        """--session sessA, pero el descriptor es de B → session_changed
        ya en la primera lectura, sin tocar el lock ni el descriptor."""
        b_live = {"pid": os.getpid(), "session_id": "sessB",
                  "tool": "ddrescue"}
        with patch.object(
                _helper, "_read_recovery_session",
                return_value=b_live), \
             patch.object(
                 _helper, "_try_recovery_session_lock") as mock_lock, \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger(),
                expected_session_id="sessA")
        assert rc == 2
        assert payload["ok"] is False
        assert payload["error"] == "session_changed"
        mock_lock.assert_not_called()
        mock_clear.assert_not_called()

    def test_status_with_expected_session_consumes_own_result(self):
        """--session sessA + descriptor de A finalizado → consume normal
        (misma identidad): finished + exit_code, archivo limpiado."""
        a_finished = {"pid": 424241, "session_id": "sessA", "exit_code": 0,
                      "finished_at": "2024-01-01T00:00:00+00:00"}
        with patch.object(
                _helper, "_read_recovery_session",
                return_value=a_finished), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger(),
                expected_session_id="sessA")
        assert rc == 0
        assert payload["running"] is False
        assert payload["note"] == "finished"
        assert payload["exit_code"] == 0
        mock_clear.assert_called_once()

    def test_status_with_expected_session_reports_own_live_run(self):
        """--session sessA + descriptor de A vivo → running (la verificación
        de identidad no rompe el camino feliz)."""
        a_live = {"pid": os.getpid(), "session_id": "sessA",
                  "tool": "ddrescue"}
        with patch.object(
                _helper, "_read_recovery_session",
                return_value=a_live), \
             patch.object(_helper, "_verify_recovery_session",
                          return_value=True), \
             patch.object(_helper, "_verify_recovery_pid",
                          return_value=True):
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger(),
                expected_session_id="sessA")
        assert rc == 0
        assert payload["running"] is True
        assert payload["pid"] == os.getpid()

    def test_status_with_expected_session_rejects_consume_of_replacement(self):
        """--session sessA: A-fin leída, pero bajo el lock el descriptor
        ya es de B → session_changed, B intacta (protección dentro de un
        mismo request, no solo entre requests)."""
        a_finished = {"pid": 424241, "session_id": "sessA", "exit_code": 0}
        b_finished = {"pid": 424243, "session_id": "sessB", "exit_code": 0}
        reads = [a_finished, b_finished]

        def fake_read():
            return reads.pop(0) if len(reads) > 1 else reads[0]

        with patch.object(
                _helper, "_read_recovery_session",
                side_effect=fake_read), \
             patch.object(_helper, "_clear_recovery_session") as mock_clear:
            rc, payload = _capture(
                _helper._cmd_recovery_status, _make_logger(),
                expected_session_id="sessA")
        assert rc == 2
        assert payload["error"] == "session_changed"
        mock_clear.assert_not_called()


# ---------------------------------------------------------------------------
# P2: bounded ack tras la publicación — el padre confirma un runner vivo.
# El runner sale a los _RECOVERY_RUNNER_START_TIMEOUT s sin ver su marker;
# si la publicación del padre tardó más, antes respondía ok para una sesión
# muerta (el tool nunca corrió, el exit_code nunca llegaba y el resultado
# anterior ya había sido reemplazado).  Ahora el runner marca runner_ready
# en su descriptor y el padre espera ese ack (≤ _RECOVERY_RUNNER_ACK_TIMEOUT)
# o la muerte del runner; sin ack -> start_failed + rollback del descriptor.
# ---------------------------------------------------------------------------

class TestRunnerReadyHandshake:
    """recovery-start espera runner_ready; sin ack -> start_failed +
    rollback del descriptor (resultado no consumido de la sesión previa
    preservado)."""

    def _run_start(self):
        return _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())

    def test_start_fails_when_runner_died_before_ack(self):
        """Reproducción P2: la publicación sobrevivió al marker-timeout
        del runner — el proc ya está muerto.  start -> error +
        kill-intento + rollback del descriptor."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        _helper._RECOVERY_PID_FILE.write_text("4242")
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 2  # marker timeout -> exit(2)
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "start_failed"
        assert payload["details"] == "runner_not_ready"
        killpg.assert_called_once()
        # Descriptor previo restaurado — el resultado pendiente no se pierde.
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}
        assert _helper._RECOVERY_PID_FILE.read_text() == "4242"

    def test_start_fails_when_runner_ack_times_out(self, monkeypatch):
        """Runner vivo pero runner_ready nunca aparece -> bounded wait
        expira -> start_failed + rollback."""
        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_ACK_TIMEOUT", 0.3)
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None  # vivo, pero sin ack
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "start_failed"
        killpg.assert_called_once()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_start_ok_when_runner_marks_ready(self):
        """Camino feliz: el runner puso runner_ready en su descriptor ->
        start responde ok y el descriptor queda publicado."""
        import threading
        import time
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None

        def ack():
            # Imita a _mark_recovery_runner_ready del lado del runner:
            # espera a su descriptor y pone el flag.
            for _ in range(50):
                try:
                    data = json.loads(
                        _helper._RECOVERY_SESSION_FILE.read_text())
                    if data.get("pid") == 4243:
                        data["runner_ready"] = True
                        _helper._RECOVERY_SESSION_FILE.write_text(
                            json.dumps(data))
                        return
                except Exception:
                    pass
                time.sleep(0.05)

        t = threading.Thread(target=ack)
        t.start()
        try:
            with patch.object(
                    _helper.subprocess, "Popen", return_value=fake_proc):
                rc, payload = self._run_start()
        finally:
            t.join(timeout=10)
        assert rc == 0
        assert payload["ok"] is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 4243
        assert data["runner_ready"] is True
        # Третья фаза: после ack родитель отпускает runner'а флагом go.
        assert data["go"] is True
        assert data["session_id"]

    def test_runner_marks_ready_in_own_descriptor(self):
        """_mark_recovery_runner_ready solo escribe el flag en SU
        descriptor (guarda de pid, como _record_recovery_exit_code)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        assert _helper._mark_recovery_runner_ready(_make_logger()) is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["runner_ready"] is True
        assert data["runner_ready_at"]
        # Descriptor ajeno — no tocarlo.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 424242}))
        assert _helper._mark_recovery_runner_ready(_make_logger()) is False
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {"pid": 424242}

    def test_runner_refuses_when_ready_ack_fails(self, monkeypatch):
        """spawned_by_start + marker leído, pero no se puede grabar el
        ack -> el runner se niega ANTES de spawnear el tool (el padre
        de todas formas daría rollback al start)."""
        import fcntl
        lock_path = _helper._recovery_session_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inherited = os.dup(fd)
        monkeypatch.setenv(_helper._SESSION_LOCK_ENV, str(inherited))
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        monkeypatch.setattr(
            _helper, "_mark_recovery_runner_ready", lambda logger: False)
        try:
            with patch.object(_helper.subprocess, "Popen") as popen:
                rc = _helper._cmd_recovery_run(
                    tool="ddrescue", source="/dev/sdz",
                    destination="/dev/sdy", mapfile="/tmp/recovery-test.map",
                    phase="FAST_COPY", profile="balanced", max_retries=-1,
                    logger=_make_logger())
        finally:
            # inherited lo cierra el propio runner (como su copia del fd).
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert rc == 2
        popen.assert_not_called()

    def test_go_written_only_after_ack(self):
        """Фаза 3: `go` пишется в дескриптор ТОЛЬКО после runner_ready —
        до ack родитель не отпускает runner'а."""
        import threading
        import time
        seen = {}
        real_flag = _helper._flag_recovery_session_field

        def spy(field, value, **kw):
            if field == "go":
                try:
                    seen["ready_at_go"] = json.loads(
                        _helper._RECOVERY_SESSION_FILE.read_text()
                    ).get("runner_ready")
                except Exception:
                    seen["ready_at_go"] = None
            return real_flag(field, value, **kw)

        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None

        def ack():
            for _ in range(50):
                try:
                    data = json.loads(
                        _helper._RECOVERY_SESSION_FILE.read_text())
                    if data.get("pid") == 4243:
                        data["runner_ready"] = True
                        _helper._RECOVERY_SESSION_FILE.write_text(
                            json.dumps(data))
                        return
                except Exception:
                    pass
                time.sleep(0.05)

        t = threading.Thread(target=ack)
        t.start()
        try:
            with patch.object(
                    _helper.subprocess, "Popen", return_value=fake_proc), \
                 patch.object(
                     _helper, "_flag_recovery_session_field", spy):
                rc, payload = self._run_start()
        finally:
            t.join(timeout=10)
        assert rc == 0
        assert payload["ok"] is True
        # В момент записи go дескриптор уже нёс подтверждённый ack.
        assert seen.get("ready_at_go") is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["go"] is True

    def test_failed_start_aborted_then_kill_then_reap_then_rollback(
            self, monkeypatch):
        """Отказ: `aborted` в дескриптор → killpg → reap runner'а
        (proc.wait) → и только потом откат.  `go` не пишется никогда."""
        events = []
        real_flag = _helper._flag_recovery_session_field
        real_restore = _helper._restore_recovery_session_files

        def flag_spy(field, value, **kw):
            events.append(field)
            return real_flag(field, value, **kw)

        def restore_spy(*a, **kw):
            events.append("restore")
            return real_restore(*a, **kw)

        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_ACK_TIMEOUT", 0.3)
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None  # жив, но без ack
        fake_proc.wait.side_effect = (
            lambda timeout=None: events.append("wait") or 2)
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch.object(
                _helper, "_flag_recovery_session_field", flag_spy),
            patch.object(
                _helper, "_restore_recovery_session_files", restore_spy),
            patch("os.killpg",
                  side_effect=lambda *a, **kw: events.append("killpg")),
        ):
            rc, payload = self._run_start()
        assert rc == 1
        assert payload["ok"] is False
        assert payload["details"] == "runner_not_ready"
        assert "go" not in events
        assert events == ["aborted", "killpg", "wait", "restore"]
        # Откат всё равно восстановил прежний дескриптор.
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_go_publish_failure_aborts_start(self):
        """ack получен, но запись `go` не удалась → runner'а не
        отпустить: abort-path как при обычном провале."""
        import threading
        import time
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None

        def ack():
            for _ in range(50):
                try:
                    data = json.loads(
                        _helper._RECOVERY_SESSION_FILE.read_text())
                    if data.get("pid") == 4243:
                        data["runner_ready"] = True
                        _helper._RECOVERY_SESSION_FILE.write_text(
                            json.dumps(data))
                        return
                except Exception:
                    pass
                time.sleep(0.05)

        t = threading.Thread(target=ack)
        t.start()
        try:
            with patch.object(
                    _helper.subprocess, "Popen", return_value=fake_proc), \
                 patch.object(
                     _helper, "_flag_recovery_session_field",
                     lambda *a, **kw: False), \
                 patch("os.killpg") as killpg:
                rc, payload = self._run_start()
        finally:
            t.join(timeout=10)
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "start_failed"
        assert payload["details"] == "go_publish_failed"
        killpg.assert_called_once()
        fake_proc.wait.assert_called_once()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}

    def test_wait_for_recovery_go_states(self, monkeypatch):
        """Юнит _wait_for_recovery_go: go / aborted / откат / пропавший
        дескриптор / таймаут."""
        monkeypatch.setattr(_helper, "_RECOVERY_RUNNER_GO_TIMEOUT", 0.2)
        log = _make_logger()
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "go": True}))
        assert _helper._wait_for_recovery_go(log) == "go"
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "aborted": True}))
        assert _helper._wait_for_recovery_go(log) == "aborted"
        # Дескриптор переписан чужой сессией → наш откатан.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 424242}))
        assert _helper._wait_for_recovery_go(log) == "aborted"
        # Дескриптор пропал после marker-check → rollback родителя.
        _helper._RECOVERY_SESSION_FILE.unlink()
        assert _helper._wait_for_recovery_go(log) == "aborted"
        # Ни go, ни aborted → bounded timeout.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid()}))
        assert _helper._wait_for_recovery_go(log) == "timeout"

    def test_flag_recovery_session_field_guards(self):
        """Поле пишется только в СВОЙ дескриптор (pid + session_id),
        чужой не трогается."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4243, "session_id": "s1"}))
        assert _helper._flag_recovery_session_field(
            "go", True, pid=4243, session_id="s1") is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["go"] is True
        assert data["session_id"] == "s1"
        # session_id не совпал — дескриптор не трогаем.
        assert _helper._flag_recovery_session_field(
            "aborted", True, pid=4243, session_id="other") is False
        assert "aborted" not in json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text())
        # Чужой pid — отказ, файл без изменений.
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 9}))
        assert _helper._flag_recovery_session_field(
            "go", True, pid=4243) is False
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {"pid": 9}
# увидел ack.  Раньше poll() шёл ДО чтения дескриптора → "runner_not_ready" +
# откат уничтожал настоящий результат.  Теперь дескриптор проверяется первым,
# а при обнаружении смерти — повторный re-read закрывает гонку read↔poll.
# ---------------------------------------------------------------------------

class TestRunnerFastFinish:
    """Подтверждённо завершившийся запуск — НЕ провал старта: результат
    остаётся в дескрипторе для recovery-status, start отвечает ok."""

    def _run_start(self):
        return _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())

    def _finish_on_publish(self, exit_code):
        """Обертка _write_recovery_session: сразу после публикации нашего
        дескриптора записывает в него runner_ready + exit_code — имитация
        runner'а, завершившего фазу до первого чтения родителя."""
        real_write = _helper._write_recovery_session

        def wrapper(**kwargs):
            ok = real_write(**kwargs)
            if ok:
                data = json.loads(
                    _helper._RECOVERY_SESSION_FILE.read_text())
                if data.get("pid") == kwargs["pid"]:
                    data["runner_ready"] = True
                    data["exit_code"] = exit_code
                    data["finished_at"] = "2024-03-03T00:00:00+00:00"
                    _helper._RECOVERY_SESSION_FILE.write_text(
                        json.dumps(data))
            return ok

        return wrapper

    def test_fast_finish_exit_zero_is_valid_start(self, monkeypatch):
        """exit_code=0 до истечения ack-окна при уже мёртвом runner'е →
        ok + finished, дескриптор с результатом сохранён (без отката)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 0  # уже завершился
        monkeypatch.setattr(
            _helper, "_write_recovery_session",
            self._finish_on_publish(0))
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 0
        assert payload["ok"] is True
        assert payload["finished"] is True
        assert payload["exit_code"] == 0
        assert payload["session_id"]
        killpg.assert_not_called()
        # Дескриптор с результатом на месте — его заберёт recovery-status.
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 4243
        assert data["exit_code"] == 0
        assert data["session_id"] == payload["session_id"]

    def test_fast_finish_nonzero_exit_is_valid_start(self, monkeypatch):
        """Тот же быстрый финиш с ненулевым кодом: результат тоже валиден —
        реальный exit_code сохранён и сообщается, отката нет."""
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 1
        monkeypatch.setattr(
            _helper, "_write_recovery_session",
            self._finish_on_publish(1))
        with (
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 0
        assert payload["ok"] is True
        assert payload["finished"] is True
        assert payload["exit_code"] == 1
        killpg.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["exit_code"] == 1

    def test_wait_ready_returns_finished_when_runner_died(self):
        """Юнит _wait_for_recovery_runner_ready: дескриптор нашего pid
        с exit_code + мёртвый proc → 'finished', не 'failed'."""
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({
            "pid": 4243, "session_id": "s", "runner_ready": True,
            "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 0
        assert _helper._wait_for_recovery_runner_ready(
            fake_proc, _make_logger()) == "finished"

    def test_wait_ready_rereads_descriptor_after_proc_death(self):
        """Гонка read↔poll: первое чтение ещё без результата, proc уже
        мёртв → повторный re-read подхватывает только что записанный
        exit_code → 'finished'."""
        no_result = {"pid": 4243, "session_id": "s"}
        finished = {"pid": 4243, "session_id": "s",
                    "runner_ready": True, "exit_code": 0}
        reads = [no_result, finished]

        class _StagedFile:
            def read_text(self, encoding="utf-8"):
                item = reads.pop(0) if len(reads) > 1 else reads[0]
                return json.dumps(item)

        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 0
        with patch.object(
                _helper, "_RECOVERY_SESSION_FILE", _StagedFile()):
            assert _helper._wait_for_recovery_runner_ready(
                fake_proc, _make_logger()) == "finished"

    def test_wait_ready_failed_when_runner_died_without_result(self):
        """Мёртвый runner, в дескрипторе ни ack, ни exit_code → 'failed'
        (rollback и start_failed — прежнее поведение для настоящего
        провала старта)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4243, "session_id": "s"}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 2
        assert _helper._wait_for_recovery_runner_ready(
            fake_proc, _make_logger()) == "failed"


# ---------------------------------------------------------------------------
# P2: протухший runner_ready от мёртвого runner'а — НЕ валидный ack.
# Runner ack'нул, исчерпал свой go-дедлайн и вышел до того, как родитель
# прочитал ack: приняв такой runner_ready, родитель отпустил бы `go`
# несуществующему читателю и ответил ok для прогона, который не стартовал.
# ---------------------------------------------------------------------------

class TestStaleRunnerReadyAck:
    """runner_ready + мёртвый proc + отсутствие exit_code → 'failed';
    runner, исчерпавший go-дедлайн, сам пишет терминальное состояние —
    родитель видит 'finished' (already_finished), не ok."""

    def _run_start(self):
        return _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())

    def _ack_on_publish(self, **extra):
        """Обертка _write_recovery_session: сразу после публикации
        дескриптора записывает в него runner_ready (+extra) — имитация
        runner'а, чей ack родитель увидел слишком поздно."""
        real_write = _helper._write_recovery_session

        def wrapper(**kwargs):
            ok = real_write(**kwargs)
            if ok:
                data = json.loads(
                    _helper._RECOVERY_SESSION_FILE.read_text())
                if data.get("pid") == kwargs["pid"]:
                    data["runner_ready"] = True
                    data.update(extra)
                    _helper._RECOVERY_SESSION_FILE.write_text(
                        json.dumps(data))
            return ok

        return wrapper

    def test_stale_ack_dead_runner_is_failed_not_ready(self):
        """Юнит _wait_for_recovery_runner_ready: runner_ready мёртвого
        runner'а без exit_code → 'failed' (не 'ready')."""
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({
            "pid": 4243, "session_id": "s", "runner_ready": True}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 2
        assert _helper._wait_for_recovery_runner_ready(
            fake_proc, _make_logger()) == "failed"

    def test_start_refuses_stale_ack_from_dead_runner(self):
        """Сквозной сценарий: ack виден, proc мёртв, результата нет →
        start_failed + rollback, `go` не пишется (некому читать)."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        _helper._RECOVERY_PID_FILE.write_text("4242")
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 2  # go-дедлайн исчерпан, rc=2
        with (
            patch.object(
                _helper, "_write_recovery_session",
                self._ack_on_publish()),
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "start_failed"
        assert payload["details"] == "runner_not_ready"
        killpg.assert_called_once()
        assert json.loads(
            _helper._RECOVERY_SESSION_FILE.read_text()) == {
            "pid": 4242, "exit_code": 0}
        assert _helper._RECOVERY_PID_FILE.read_text() == "4242"

    def test_start_reports_finished_when_runner_hit_go_deadline(self):
        """Родитель отстал за go-дедлайн runner'а: тот сам записал
        exit_code=2 + go_timeout → start отвечает already_finished
        (не ok-running), `go` в мёртвый дескриптор не пишется."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = 2
        with (
            patch.object(
                _helper, "_write_recovery_session",
                self._ack_on_publish(
                    exit_code=2, error="go_timeout",
                    finished_at="2024-03-03T00:00:00+00:00")),
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 0
        assert payload["ok"] is True
        assert payload["finished"] is True
        assert payload["note"] == "already_finished"
        assert payload["exit_code"] == 2
        killpg.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 4243
        assert data["exit_code"] == 2
        assert data["error"] == "go_timeout"
        assert "go" not in data


# ---------------------------------------------------------------------------
# Гонка RMW дескриптора: go-публикация родителя против терминальной записи
# runner'а (go_timeout).  Раньше родитель читал дескриптор ДО записи runner'а
# и публиковал устаревший снапшот с go=True — exit_code стирался, start
# отвечал ok запуску, который никогда не работал.  Теперь оба писателя
# сериализуются на recovery.session.json.lock и re-read идёт внутри лока.
# ---------------------------------------------------------------------------

class TestDescriptorRmwRace:
    """Межпроцессный лок RMW дескриптора: терминальный результат
    не стирается конкурентной go-публикацией; уникальные tmp-имена."""

    def _run_start(self):
        return _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())

    def test_go_not_published_over_terminal_descriptor(self):
        """Юнит _flag_recovery_session_field: re-read под локом видит
        exit_code → `go` не пишется, терминальные поля на месте."""
        _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({
            "pid": 4243, "session_id": "s", "runner_ready": True,
            "exit_code": 2, "error": "go_timeout",
            "finished_at": "2024-03-03T00:00:00+00:00"}))
        assert _helper._flag_recovery_session_field(
            "go", True, pid=4243, session_id="s",
            logger=_make_logger()) is True
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert "go" not in data
        assert data["exit_code"] == 2
        assert data["error"] == "go_timeout"
        assert data["finished_at"] == "2024-03-03T00:00:00+00:00"

    def test_concurrent_go_and_timeout_writes_preserve_terminal(
            self, tmp_path):
        """Детерминированное перекрытие: поток-runner пишет go_timeout,
        поток-родитель — go, оба через _record_recovery_exit_code /
        _flag_recovery_session_field.  При любом порядке лока
        терминальный результат обязан остаться (стёртый exit_code —
        регрессия)."""
        import threading
        log = _make_logger()

        def runner_write():
            _helper._record_recovery_exit_code(
                2, log, error="go_timeout")

        def parent_write():
            _helper._flag_recovery_session_field(
                "go", True, pid=os.getpid(), session_id="s", logger=log)

        for _ in range(30):
            _helper._RECOVERY_SESSION_FILE.write_text(json.dumps({
                "pid": os.getpid(), "session_id": "s",
                "runner_ready": True}))
            barrier = threading.Barrier(2)

            def synced(fn):
                def run():
                    barrier.wait()
                    fn()
                return run

            t1 = threading.Thread(target=synced(runner_write))
            t2 = threading.Thread(target=synced(parent_write))
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)
            assert not t1.is_alive() and not t2.is_alive()
            data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
            assert data["pid"] == os.getpid()
            assert data["exit_code"] == 2
            assert data["error"] == "go_timeout"
            assert data["finished_at"]
        # Уникальные tmp-имена ушли в rename — хвостов не осталось.
        assert not list(tmp_path.glob("recovery.session.json.*.tmp"))

    def test_start_reports_finished_when_go_races_terminal_write(self):
        """Сквозной: терминальная запись runner'а приземляется ровно в
        окно go-публикации родителя → start отвечает already_finished
        (не ok-running), дескриптор держит exit_code и не получает go."""
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": 4242, "exit_code": 0}))
        _helper._RECOVERY_PID_FILE.write_text("4242")
        real_write = _helper._write_recovery_session
        real_flag = _helper._flag_recovery_session_field

        def ack_on_publish(**kwargs):
            ok = real_write(**kwargs)
            if ok:
                data = json.loads(
                    _helper._RECOVERY_SESSION_FILE.read_text())
                if data.get("pid") == kwargs["pid"]:
                    data["runner_ready"] = True
                    _helper._RECOVERY_SESSION_FILE.write_text(
                        json.dumps(data))
            return ok

        def terminal_before_go(field, value, **kw):
            # Имитация проигранной runner'ом гонки дедлайнов: его
            # go_timeout-запись ложится между ack-пробой родителя и
            # собственно RMW публикации go.
            if field == "go":
                data = json.loads(
                    _helper._RECOVERY_SESSION_FILE.read_text())
                if data.get("pid") == 4243:
                    data["exit_code"] = 2
                    data["error"] = "go_timeout"
                    data["finished_at"] = "2024-03-03T00:00:00+00:00"
                    _helper._RECOVERY_SESSION_FILE.write_text(
                        json.dumps(data))
            return real_flag(field, value, **kw)

        fake_proc = MagicMock()
        fake_proc.pid = 4243
        fake_proc.poll.return_value = None  # runner ещё жив при ack-пробе
        with (
            patch.object(
                _helper, "_write_recovery_session", ack_on_publish),
            patch.object(
                _helper, "_flag_recovery_session_field",
                terminal_before_go),
            patch.object(
                _helper.subprocess, "Popen", return_value=fake_proc),
            patch("os.killpg") as killpg,
        ):
            rc, payload = self._run_start()
        assert rc == 0
        assert payload["ok"] is True
        assert payload["finished"] is True
        assert payload["note"] == "already_finished"
        assert payload["exit_code"] == 2
        killpg.assert_not_called()
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["pid"] == 4243
        assert data["exit_code"] == 2
        assert data["error"] == "go_timeout"
        assert "go" not in data

    def test_runner_terminal_write_waits_on_held_descriptor_lock(self):
        """Терминальная запись runner'а идёт под тем же RMW-локом:
        пока другой держатель (наш fd — роль родителя) не отпустит,
        _record_recovery_exit_code не проскакивает критическую секцию."""
        import threading
        import time
        _helper._RECOVERY_SESSION_FILE.write_text(
            json.dumps({"pid": os.getpid(), "session_id": "s"}))
        # Отдельный OFD на том же lock-файле — как у реального родителя.
        fd = _helper._recovery_descriptor_lock()
        assert fd is not None
        done = []
        t = threading.Thread(
            target=lambda: done.append(
                _helper._record_recovery_exit_code(
                    2, _make_logger(), error="go_timeout")))
        t.start()
        try:
            time.sleep(0.3)
            assert done == []  # blocked on the held lock
        finally:
            _helper._release_recovery_descriptor_lock(fd)
            t.join(timeout=10)
        assert done == [None]
        data = json.loads(_helper._RECOVERY_SESSION_FILE.read_text())
        assert data["exit_code"] == 2
        assert data["error"] == "go_timeout"


def test_recovery_run_sigterm_during_spawn_forwards_after_bind(monkeypatch):
    """Отмена в окне Popen→bind раньше убивала supervisor'а — op-lock'и
    отпускались, а ddrescue продолжал запись без присмотра. Обработчик
    теперь стоит до spawn и дожидается подтверждённого wait()."""
    import signal as _sig
    state = {"term_seen": False}

    class _Child:
        def __init__(self):
            self.sent = []

        def send_signal(self, sig):
            self.sent.append(sig)

        def wait(self):
            return 0

    child = _Child()

    def fake_popen(argv, **kw):
        # «recovery-stop» прямо во время spawn — до биндинга child_holder.
        os.kill(os.getpid(), _sig.SIGTERM)
        state["term_seen"] = True
        return child

    monkeypatch.setattr(
        _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
    with patch.object(_helper.subprocess, "Popen", fake_popen):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz", destination="/dev/sdy",
            mapfile="/tmp/recovery-test.map", phase="FAST_COPY",
            profile="balanced", max_retries=-1, logger=_make_logger())
    # Supervisor дожил до конца wait(), а не умер по SIGTERM —
    # 그리고 spawn-окне 걸린 취소가 child에 재전달됐다.
    assert rc == 0 and state["term_seen"] is True
    assert child.sent == [_sig.SIGTERM]


def test_resume_refuses_missing_image_with_mapfile(tmp_path, monkeypatch):
    """mapfile이 'spасён' диапазон을 표시하는데 이미지가 삭제됐다면 —
    재개 시 그 구간이 빈 채로 남는다. 헬퍼가 spawn 전에 거절."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(tmp_path / "gone.img"),
            mapfile=str(mapfile), phase="FAST_COPY",
            profile="balanced", max_retries=-1, logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()


def test_resume_refuses_truncated_image(tmp_path, monkeypatch):
    """mapfile보다 작아진 이미지(잘림/교체)도 spawn 전에 거절."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n0x00001000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 16)  # mapfile은 8192바이트를 spасён으로 표시
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()


def test_resume_refuses_sparse_mapfile_short_image(tmp_path):
    """Разрежённый mapfile: спасено 4KiB на смещении 1GiB — образ в 8KiB
    проходит проверку по сумме, но не по max(pos+size). Отказ."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text(
        "0x00000000  0x40000000  ?\n0x40000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)  # > суммы '+', но << max_end
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()


def test_resume_passes_when_image_covers_rescued_end(tmp_path):
    """Образ не короче самого дальнего спасённого диапазона — resume идёт."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)

    class _Child:
        def send_signal(self, sig):
            pass
        def wait(self):
            return 0

    with patch.object(_helper.subprocess, "Popen",
                      return_value=_Child()):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 0


def test_resume_refuses_replaced_image_same_size(tmp_path):
    """Подмена образа файлом той же длины: st_ino не совпадает с ожиданием
    из записи сессии — ddrescue не должен получить чужой mapfile+файл."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_ino=img.stat().st_ino + 424242)
    assert rc == 2
    popen.assert_not_called()


def test_resume_accepts_matching_image_identity(tmp_path):
    """Тот же файл (dev+ino совпадают) — гарда пропускает."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()

    class _Child:
        def send_signal(self, sig):
            pass
        def wait(self):
            return 0

    with patch.object(_helper.subprocess, "Popen",
                      return_value=_Child()):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_dev=st.st_dev,
            expected_image_ino=st.st_ino)
    assert rc == 0


def test_recovery_start_refuses_orphaned_tool(tmp_path, monkeypatch):
    """Супервизор умер без exit_code, а его ddrescue осиротел и жив —
    новый прогон на том же mapfile должен быть отклонён (orphan_active)."""
    session = {"pid": 4242, "tool": "ddrescue", "start_ticks": 7}
    _helper._RECOVERY_SESSION_FILE.write_text(json.dumps(session))
    monkeypatch.setattr(
        _helper, "_verify_recovery_session", lambda s: False)
    monkeypatch.setattr(_helper, "_find_recovery_orphan", lambda m: 777)
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc, payload = _capture(
            _helper._cmd_recovery_start,
            "/dev/sda", "/dev/sdb", "/tmp/r.map", "/tmp/r.log",
            "FAST_COPY", _make_logger())
    assert rc == 2
    assert payload["error"] == "orphan_active"
    popen.assert_not_called()


def test_find_recovery_orphan_returns_none_without_match(tmp_path):
    """Нет процесса с этим mapfile в argv — None."""
    assert _helper._find_recovery_orphan(
        str(tmp_path / "no-such.map")) is None


def test_recovery_run_binds_child_to_pinned_image_fd(tmp_path):
    """ddrescue получает /proc/self/fd/N открытого и проверенного образа:
    подмена пути между проверкой и его open() исключена."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    spawned = {}

    class _Child:
        def send_signal(self, sig):
            pass
        def wait(self):
            return 0

    def fake_popen(argv, **kw):
        spawned["argv"] = list(argv)
        spawned["kw"] = kw
        return _Child()

    with patch.object(_helper.subprocess, "Popen", fake_popen):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 0
    dest_arg = spawned["argv"][-2]
    assert dest_arg.startswith("/proc/self/fd/")
    fd_no = int(dest_arg.rsplit("/", 1)[1])
    passed = spawned["kw"]["pass_fds"]
    # fd образа + session-lock + op-lock(s) — ребёнок удерживает защиты,
    # если супервизор умрёт раньше него.
    assert fd_no in passed
    assert len(passed) >= 2
    # Маркер идентичности записан до спауна — переживёт крэш прогона.
    marker = json.loads((tmp_path / "run.map.identity").read_text())
    assert marker["dest_ino"] == img.stat().st_ino
    assert marker["destination"] == str(img)


def test_device_path_same_rejects_diskseq_mismatch(tmp_path, monkeypatch):
    """Одинаковый major/minor ≠ тот же диск: ядро переиспользует dev_t
    при замене. diskseq различает поколения устройства."""
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.touch()
    b.touch()  # regular files: st_rdev одинаковый (0)

    fd = os.open(a, os.O_RDONLY)
    seqs = iter([10, 11])
    monkeypatch.setattr(_helper, "_fd_diskseq", lambda f: next(seqs))
    try:
        assert _helper._device_path_same(fd, str(b)) is False
    finally:
        os.close(fd)

    monkeypatch.setattr(_helper, "_fd_diskseq", lambda f: 10)
    fd = os.open(a, os.O_RDONLY)
    try:
        assert _helper._device_path_same(fd, str(b)) is True
    finally:
        os.close(fd)


def test_device_path_same_without_diskseq_falls_back_to_rdev(
        tmp_path, monkeypatch):
    """Ядро/файл без diskseq → старое поведение (только st_rdev); частичная
    поддержка (одна сторона None) — fail closed."""
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.touch()
    b.touch()

    monkeypatch.setattr(_helper, "_fd_diskseq", lambda f: None)
    fd = os.open(a, os.O_RDONLY)
    try:
        # обе стороны без diskseq, st_rdev совпадает (0 == 0) → True
        assert _helper._device_path_same(fd, str(b)) is True
    finally:
        os.close(fd)

    seqs = iter([10, None])
    monkeypatch.setattr(_helper, "_fd_diskseq", lambda f: next(seqs))
    fd = os.open(a, os.O_RDONLY)
    try:
        assert _helper._device_path_same(fd, str(b)) is False
    finally:
        os.close(fd)

    fd = os.open(a, os.O_RDONLY)
    try:
        assert _helper._device_path_same(
            fd, str(tmp_path / "gone")) is False
    finally:
        os.close(fd)


def test_recovery_run_child_inherits_session_and_op_locks(tmp_path):
    """ddrescue наследует session-lock и op-lock fd'ы: смерть супервизора
    не отпускает защиты, пока ребёнок ещё пишет."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    spawned = {}

    class _Child:
        def send_signal(self, sig):
            pass
        def wait(self):
            return 0

    def fake_popen(argv, **kw):
        spawned.update(kw)
        # В момент spawn все передаваемые fd живы — после завершения run
        # супервизор их закроет, поэтому проверяем здесь.
        spawned["fds_alive"] = all(
            os.fstat(fd) is not None for fd in kw["pass_fds"])
        return _Child()

    with patch.object(_helper.subprocess, "Popen", fake_popen):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 0
    passed = spawned["pass_fds"]
    # session lock fd + op-lock fd источника + fd образа
    assert len(passed) == 3
    assert spawned["fds_alive"]


def test_image_identity_marker_does_not_follow_symlink(tmp_path):
    """Подставленный <map>.identity.tmp-симлинк не должен дать root-запись
    в посторонний файл: ссылка заменяется, цель не трогается."""
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP")
    mapfile = tmp_path / "run.map"
    (tmp_path / "run.map.identity.tmp").symlink_to(victim)
    _helper._write_image_identity_marker(
        str(mapfile), 11, 22, str(tmp_path / "out.img"), _make_logger())
    assert victim.read_text() == "KEEP"
    marker = json.loads((tmp_path / "run.map.identity").read_text())
    assert marker["dest_ino"] == 22


def test_recovery_run_refuses_image_mismatching_marker(tmp_path):
    """Образ заменён между фазами (та же длина, другой ino): метка прошлого
    прогона не совпадает → отказ, и метка НЕ перезаписывается."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino + 7,
        "destination": str(img)}))
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()
    kept = json.loads((tmp_path / "run.map.identity").read_text())
    assert kept["dest_ino"] == st.st_ino + 7


def test_recovery_run_accepts_image_matching_marker(tmp_path):
    """Метка прошлой фазы с тем же ino → прогон идёт дальше."""
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": str(img)}))

    class _Child:
        def send_signal(self, sig):
            pass
        def wait(self):
            return 0

    with patch.object(
            _helper.subprocess, "Popen", lambda *a, **k: _Child()):
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 0


def test_invoker_uid_gid_parses_env(monkeypatch):
    """PKEXEC_UID → (uid, pw_gid); без env → None."""
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_UID", raising=False)
    assert _helper._invoker_uid_gid() is None
    monkeypatch.setenv("PKEXEC_UID", str(os.getuid()))
    uid_gid = _helper._invoker_uid_gid()
    assert uid_gid is not None
    assert uid_gid[0] == os.getuid()
    monkeypatch.setenv("PKEXEC_UID", "garbage")
    monkeypatch.delenv("SUDO_UID", raising=False)
    assert _helper._invoker_uid_gid() is None


def test_recovery_run_refuses_symlink_destination(tmp_path):
    """Назначение-симлинк: O_NOFOLLOW отклоняет открытие — root не пишет
    (и не chown'ит) в цель ссылки."""
    real = tmp_path / "real.img"
    real.write_bytes(b"\x00" * 8192)
    link = tmp_path / "out.img"
    link.symlink_to(real)
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    chowned = []
    monkey = os
    orig_fchown = os.fchown
    os.fchown = lambda *a: chowned.append(a)
    try:
        with patch.object(_helper.subprocess, "Popen") as popen:
            rc = _helper._cmd_recovery_run(
                tool="ddrescue", source="/dev/sdz",
                destination=str(link), mapfile=str(mapfile),
                phase="FAST_COPY", profile="balanced", max_retries=-1,
                logger=_make_logger())
    finally:
        os.fchown = orig_fchown
    assert rc == 2
    popen.assert_not_called()
    assert chowned == []
    # цель не тронута, метки нет
    assert real.read_bytes() == b"\x00" * 8192
    assert not (tmp_path / "run.map.identity").exists()


def test_recovery_run_refuses_non_regular_destination(tmp_path):
    """Назначение не обычный файл (FIFO) — отказ: ddrescue писал бы в
    дескриптор другого типа."""
    fifo = tmp_path / "out.img"
    os.mkfifo(fifo)
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(fifo), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()


def test_recovery_run_identity_mismatch_no_chown(tmp_path, monkeypatch):
    """fchown — только после проверки идентичности: при несовпадении ino
    владелец файла не меняется."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    chowned = []
    monkeypatch.setattr(os, "fchown", lambda *a: chowned.append(a))
    monkeypatch.setenv("PKEXEC_UID", "1000")  # инициатор «есть» — chown был бы
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_ino=st.st_ino + 9,
            expected_image_dev=st.st_dev)
    assert rc == 2
    popen.assert_not_called()
    assert chowned == []


def test_recovery_run_accepts_dev_drift_with_fsid_marker(
        tmp_path, monkeypatch):
    """st_dev изменился (перемонтирование), но метка с uuid ФС + тот же
    inode подтверждают файл — resume разрешён."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev + 777,   # «перемонтировали» — dev другой
        "dest_ino": st.st_ino,
        "dest_fsid": "aa11bb22",
        "destination": str(img),
    }))
    monkeypatch.setattr(_helper, "_fs_uuid_of_fd", lambda fd: "aa11bb22")
    monkeypatch.setattr(
        _helper, "_record_recovery_exit_code", lambda *a, **kw: None)
    with patch.object(_helper.subprocess, "Popen") as popen:
        popen.return_value = MagicMock(
            pid=4321, wait=MagicMock(return_value=0))
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_dev=st.st_dev,  # запись со старым dev
            expected_image_ino=st.st_ino)
    assert rc == 0
    popen.assert_called()


def test_recovery_run_rejects_fsid_mismatch(tmp_path, monkeypatch):
    """uuid ФС в метке другой — файл на другой ФС (подмена после
    перемонтирования) — отказ."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev + 777,
        "dest_ino": st.st_ino,
        "dest_fsid": "aa11bb22",
        "destination": str(img),
    }))
    monkeypatch.setattr(_helper, "_fs_uuid_of_fd", lambda fd: "DIFFERENT")
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_dev=st.st_dev,
            expected_image_ino=st.st_ino)
    assert rc == 2
    popen.assert_not_called()


def test_recovery_run_legacy_marker_still_requires_dev(
        tmp_path, monkeypatch):
    """Старая метка без fsid: dev-расхождение остаётся отказом."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev + 777,
        "dest_ino": st.st_ino,
        "destination": str(img),
    }))
    monkeypatch.setattr(_helper, "_fs_uuid_of_fd", lambda fd: None)
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger())
    assert rc == 2
    popen.assert_not_called()


def test_recovery_run_fsid_confirm_requires_destination(
        tmp_path, monkeypatch):
    """btrfs-аналогия: subvolume-ы делят uuid ФС и inode-space начинается
    с 256 — совпадение (ino, fsid) без совпадения пути не доказывает тот
    же файл. Метка для другого destination не подтверждает dev-drift."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8192)
    st = img.stat()
    mapfile = tmp_path / "run.map"
    mapfile.write_text("0x00000000  0x00001000  +\n")
    (tmp_path / "run.map.identity").write_text(json.dumps({
        "dest_dev": st.st_dev + 777,
        "dest_ino": st.st_ino,          # тот же inode
        "dest_fsid": "aa11bb22",        # та же ФС
        "destination": "/mnt/other_subvol/out.img",  # НО другой путь
    }))
    monkeypatch.setattr(_helper, "_fs_uuid_of_fd", lambda fd: "aa11bb22")
    with patch.object(_helper.subprocess, "Popen") as popen:
        rc = _helper._cmd_recovery_run(
            tool="ddrescue", source="/dev/sdz",
            destination=str(img), mapfile=str(mapfile),
            phase="FAST_COPY", profile="balanced", max_retries=-1,
            logger=_make_logger(),
            expected_image_dev=st.st_dev + 777,  # dev «перемонтировался»
            expected_image_ino=st.st_ino)
    assert rc == 2
    popen.assert_not_called()
