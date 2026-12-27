"""Замер скорости: «Остановить» в raw-режиме, случайное чтение по всему диску, запись."""

import importlib.util
import json
import logging
from pathlib import Path

import pytest

pytest.importorskip("PyQt6")

from core import benchmark_manager as bm  # noqa: E402
from core.health_gatekeeper import evaluate  # noqa: E402

_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_bench", _HELPER_PATH)
helper = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(helper)


class _Stdin:
    closed = False

    def close(self):
        self.closed = True


def _raw_worker(**kw):
    return bm.BenchmarkWorker(
        device="/dev/sda", health_status="Good", target_dir=kw.pop("target_dir", ""),
        gatekeeper_decision=evaluate("Good"), raw_device="/dev/sda", **kw)


def test_stop_in_raw_mode_does_not_signal_root_process(monkeypatch):
    """pkexec-процесс принадлежит root: terminate/kill дают PermissionError.
    Останавливаем закрытием stdin, исключение из потока не вылетает."""
    w = _raw_worker()
    procs = []

    class RootPopen:
        def __init__(self, *a, **kw):
            self.stdin = _Stdin() if kw.get("stdin") is not None else None
            self.stderr = iter([])
            self.stdout = self._lines()
            procs.append(self)

        def _lines(self):
            yield json.dumps({"ok": True, "type": "progress",
                              "label": "SEQ1M Q32T4", "pct": 10}) + "\n"
            w.request_abort()
            yield json.dumps({"ok": True, "type": "done"}) + "\n"

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise bm.subprocess.TimeoutExpired("pkexec", timeout)

        def terminate(self):
            raise PermissionError(1, "Operation not permitted")

        kill = terminate

    monkeypatch.setattr(bm.subprocess, "Popen", RootPopen)
    monkeypatch.setattr(bm.shutil, "which", lambda _n: "/usr/bin/fio")
    got = []
    w.benchmark_aborted.connect(got.append)
    w.run()

    assert procs[0].stdin.closed
    assert len(procs) == 1  # после «Остановить» запись не запускается
    assert got and got[0]["aborted"]


def test_helper_random_read_covers_whole_disk(monkeypatch, capsys):
    cmds = []

    class FioPopen:
        returncode = 0

        def __init__(self, cmd, **kw):
            cmds.append(cmd)
            self.stdout = iter(["{}\n"])
            self.stderr = iter([])

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(helper.subprocess, "Popen", FioPopen)
    monkeypatch.setattr(helper.shutil, "which", lambda _n: "/usr/bin/fio")
    monkeypatch.setattr(helper, "_validate_device", lambda _d: True)
    monkeypatch.setattr(helper.stat, "S_ISBLK", lambda _m: True)
    specs = [{"label": rw, "rw": rw, "bs": "1M", "iodepth": 1, "numjobs": 1, "runtime": 5}
             for rw in ("read", "randread")]
    rc = helper._cmd_benchmark_raw("/dev/null", json.dumps(specs), "1G",
                                   logging.getLogger("t"))
    assert rc == 0
    assert "--size" in cmds[0]
    assert "--size" not in cmds[1]
    assert all("--readonly" in c for c in cmds)


def _fio_doc(section: str, bw: int) -> str:
    empty = {"bw": 0, "iops": 0}
    doc = {"read": dict(empty), "write": dict(empty)}
    doc[section] = {"bw": bw, "iops": 100, "clat_ns": {"mean": 1000}}
    return json.dumps({"jobs": [doc]})


class _Fio:
    """Подменный fio: отвечает разбираемым JSON и запоминает команды."""

    cmds: list = []
    returncode = 0

    def __init__(self, cmd, **kw):
        _Fio.cmds.append(cmd)
        rw = cmd[cmd.index("--rw") + 1]
        self.pid = 1
        self.stdout = iter([_fio_doc("write" if "write" in rw else "read", 102400)])
        self.stderr = iter([])

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def test_write_speed_measured_on_temp_file(monkeypatch, tmp_path):
    _Fio.cmds = []
    monkeypatch.setattr(bm.subprocess, "Popen", _Fio)
    monkeypatch.setattr(bm.shutil, "which", lambda _n: "/usr/bin/fio")
    monkeypatch.setattr(bm, "validate_target_path", lambda _d: (True, ""))
    w = bm.BenchmarkWorker(
        device="/dev/sda", health_status="Good", target_dir=str(tmp_path),
        gatekeeper_decision=evaluate("Good"))
    got = []
    w.benchmark_finished.connect(got.append)
    w.run()

    rows = got[0]["results"]
    assert len(rows) == 4
    assert all(r["read_mbps"] == 100.0 and r["write_mbps"] == 100.0 for r in rows)
    writes = [c for c in _Fio.cmds if "write" in c[c.index("--rw") + 1]]
    assert len(writes) == 4
    for cmd in writes:
        # без сброса на диск и с time_based меряется скорость памяти
        assert "--end_fsync=1" in cmd and "--time_based" not in cmd
        assert cmd[cmd.index("--filename") + 1].startswith(str(tmp_path))


@pytest.mark.parametrize("backing, expected", [(["/dev/sda"], True), (["/dev/sdb"], False), ([], False)])
def test_raw_mode_writes_only_to_folder_on_the_measured_disk(monkeypatch, tmp_path, backing, expected):
    monkeypatch.setattr(bm, "resolve_target_devices", lambda _d: backing)
    monkeypatch.setattr(bm, "validate_target_path", lambda _d: (True, ""))
    assert _raw_worker(target_dir=str(tmp_path)).write_enabled is expected
    assert _raw_worker(target_dir="").write_enabled is False


def test_failed_read_keeps_successful_write_in_history(monkeypatch):
    from ui.views.benchmark_view import BenchmarkView
    saved = []
    monkeypatch.setattr("core.check_recorder.record_check", lambda *a: saved.append(a))
    BenchmarkView._record_report({"device": "/dev/sda", "partial_failures": 1, "results": [
        {"label": "SEQ1M Q32T4", "error": "read failed", "read_mbps": 0, "write_mbps": 75.0,
         "read_iops": 0, "write_iops": 75, "latency_us": 0}]})
    assert saved[0][3] == {"SEQ1M Q32T4": {"write_mbps": 75.0, "write_iops": 75}}
