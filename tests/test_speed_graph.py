"""Быстрый график скорости: helper, расшифровка, окно."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from core.check_explain import compare, explain

_app = QApplication.instance() or QApplication([])
_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_loader(
    "dm_helper_speed", SourceFileLoader("dm_helper_speed", str(_PATH)))
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)

MIB = 1024 * 1024


def _run(monkeypatch, capsys, size, read):
    clock = {"t": 0.0}
    monkeypatch.setattr(H, "_validate_device", lambda d: True)
    monkeypatch.setattr(H, "_validate_partition", lambda d: False)
    monkeypatch.setattr(H, "_sysfs_int", lambda d, rel, default: size // 512)
    monkeypatch.setattr(H.os, "open", lambda *a, **k: 7)
    monkeypatch.setattr(H.os, "close", lambda fd: None)
    monkeypatch.setattr(H.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(H.os, "preadv",
                        lambda fd, bufs, off: read(clock, off) or MIB)
    rc = H._cmd_speed_graph("/dev/sdb", logging.getLogger("t"))
    return rc, json.loads(capsys.readouterr().out)


def test_covers_whole_disk_and_stays_inside(monkeypatch, capsys):
    size, seen = 500 * 10**9, []

    def read(clock, off):
        seen.append(off)
        clock["t"] += 0.01
    rc, out = _run(monkeypatch, capsys, size, read)
    assert rc == 0 and len(out["points"]) == 188 and out["dips"] == []
    assert min(seen) == 0 and size - 12 * MIB < max(seen) <= size - MIB
    assert all(off % MIB == 0 for off in seen)
    assert 100 < out["avg_mbps"] < 110      # 1 МиБ за 10 мс


def test_dip_is_remeasured_and_noise_dropped(monkeypatch, capsys):
    """Разовая помеха исчезает при повторе, настоящий провал остаётся."""
    size, visits = 500 * 10**9, {}
    span = 9 * MIB
    offs = [(size - span) * i // 187 // MIB * MIB for i in range(188)]

    def read(clock, off):
        visits[off] = visits.get(off, 0) + 1
        noisy = offs[50] < off < offs[50] + span and visits[off] == 1
        broken = offs[120] < off < offs[120] + span
        clock["t"] += 0.1 if noisy or broken else 0.01
    rc, out = _run(monkeypatch, capsys, size, read)
    assert rc == 0 and out["dips"] == [120]


def test_read_error_is_counted(monkeypatch, capsys):
    def read(clock, off):
        clock["t"] += 0.01
        if off == 0:
            raise OSError(5, "EIO")
    rc, out = _run(monkeypatch, capsys, 500 * 10**9, read)
    assert rc == 0 and out["errors"] == 1 and out["points"][0][1] == 0


def test_dying_disk_stops_by_time(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, 500 * 10**9,
                   lambda clock, off: clock.update(t=clock["t"] + 5))
    assert rc == 0 and out["truncated"] and len(out["points"]) < 188


def test_smooth_hdd_slope_is_not_a_dip():
    assert H._speed_dips([200 - i * 0.55 for i in range(188)]) == []


def test_real_file_read(monkeypatch, capsys, tmp_path):
    """Настоящие чтения O_DIRECT (файл вместо диска)."""
    f = tmp_path / "disk.img"
    f.write_bytes(os.urandom(MIB) * 40)
    monkeypatch.setattr(H, "_validate_device", lambda d: True)
    monkeypatch.setattr(H, "_validate_partition", lambda d: False)
    monkeypatch.setattr(H, "_sysfs_int",
                        lambda d, rel, default: 40 * MIB // 512)
    real_open = os.open
    monkeypatch.setattr(H.os, "open", lambda p, fl: real_open(p, os.O_RDONLY))
    assert H._cmd_speed_graph(str(f), logging.getLogger("t")) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["errors"] == 0 and len(out["points"]) == 4


def _res(**kw):
    return {"ok": True, "points": [[i * 10**9, 100.0] for i in range(10)],
            "dips": [], "errors": 0, "min_mbps": 90.0, "avg_mbps": 100.0,
            "max_mbps": 110.0, "access_ms": 12.0, "truncated": False, **kw}


def test_dialog_records_and_shows(monkeypatch):
    import ui.widgets.speed_graph_dialog as mod
    saved = []
    monkeypatch.setattr(mod.check_recorder, "record_check",
                        lambda *a: saved.append(a))
    dlg = mod.SpeedGraphDialog("/dev/sdb")
    dlg._previous = [[0, 50.0], [10**9, 60.0]]
    for res in (_res(), _res(dips=[3]), _res(truncated=True),
                {"error": "auth_cancelled"}):
        mod._record("/dev/sdb", res)
    dlg._on_done(_res())
    dlg._on_done(_res(dips=[3]))
    assert dlg._status.level() == "warn"
    dlg._on_done(_res(truncated=True))
    dlg._on_done({"error": "auth_cancelled"})
    assert dlg._status.level() == "error"
    assert [(a[1], a[2]) for a in saved] == [
        ("speed_graph", "passed"), ("speed_graph", "warning")]
    dlg.deleteLater()


def test_compare_says_slower_is_worse():
    now = {"kind": "speed_graph", "metrics": {
        "avg_mbps": 80.0, "errors": 0, "dips_count": 0}}
    prev = {"metrics": {"avg_mbps": 120.0, "errors": 0, "dips_count": 0}}
    rows = {ln.key: verdict for ln, _a, _b, verdict in compare(explain(now), prev)}
    assert rows["avg_mbps"] == "worse"


def test_slow_remeasuring_keeps_the_deadline(monkeypatch, capsys):
    """Перепроверка провалов не выходит за общий срок и не теряет точки."""
    clock_seen = {}
    size, visits = 500 * 10**9, {}
    offs = [(size - 9 * MIB) * i // 187 // MIB * MIB for i in range(188)]
    slow = {offs[i] + n * MIB for i in range(0, 188, 4) for n in range(1, 9)}

    def read(clock, off):
        visits[off] = visits.get(off, 0) + 1
        clock["t"] += (0.3 if visits[off] == 1 else 2.0) if off in slow else 0.01
        clock_seen["t"] = clock["t"]
    rc, out = _run(monkeypatch, capsys, size, read)
    assert rc == 0 and len(out["points"]) == 188 and out["dips"]
    assert clock_seen["t"] < H._SPEED_GRAPH_SECONDS + 5


def test_result_is_saved_after_window_closed(monkeypatch):
    import threading
    import time

    from PyQt6.QtCore import QCoreApplication, QEvent

    from ui.widgets import speed_graph_dialog as G
    release, saved = threading.Event(), []
    res = {"ok": True, "points": [[0, 100]], "dips": [], "errors": 0,
           "min_mbps": 100, "avg_mbps": 100, "max_mbps": 100, "access_ms": 1}
    monkeypatch.setattr(G.privileged_helper, "speed_graph_via_helper",
                        lambda *a, **k: release.wait(5) and res)
    monkeypatch.setattr(G, "_previous_points", lambda d: [])
    monkeypatch.setattr(G.check_recorder, "record_check",
                        lambda *a, **k: saved.append(a))
    dlg = G.SpeedGraphDialog("/dev/sda")
    dlg.show()
    dlg.start()
    worker = dlg._worker
    dlg.reject()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    release.set()
    deadline = time.monotonic() + 5
    while not saved and time.monotonic() < deadline:
        _app.processEvents()
        time.sleep(0.01)
    worker.wait(2000)
    _app.processEvents()
    assert [s[:3] for s in saved] == [("/dev/sda", "speed_graph", "passed")]


def test_points_arrive_before_the_final_answer(monkeypatch, tmp_path):
    """Точки приходят по ходу замера, а не вместе с итогом."""
    from core import privileged_helper as P
    seen = tmp_path / "seen"
    fake = tmp_path / "pkexec"
    # Итог печатается, только когда первая точка уже дошла до программы.
    fake.write_text(
        "#!/bin/sh\n"
        "echo '{\"point\": [0, 100.5], \"count\": 2, \"size\": 2000}' >&2\n"
        f"i=0; while [ ! -e '{seen}' ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done\n"
        f"[ -e '{seen}' ] || exit 9\n"
        "echo 'Gtk warning' >&2\n"
        "echo '{\"ok\": true}'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    points = []

    def on_point(data):
        points.append(data["point"])
        seen.touch()
    res = P.speed_graph_via_helper("/dev/sdb", helper_path=str(fake),
                                   on_point=on_point)
    assert res == {"ok": True} and points == [[0, 100.5]]


def test_helper_reports_every_point(monkeypatch, capsys):
    err = []
    monkeypatch.setattr(H, "print", lambda s, **k: err.append((s, k)),
                        raising=False)

    def read(clock, off):
        clock["t"] += 0.01
        if off == 0:
            raise OSError(5, "EIO")
    rc, out = _run(monkeypatch, capsys, 500 * 10**9, read)
    rows = [json.loads(s) for s, _k in err]
    assert rc == 0 and [r["point"] for r in rows] == out["points"]
    assert rows[0]["point"] == [0, 0] and rows[0]["count"] == 188
    assert all(k == {"file": H.sys.stderr, "flush": True} for _s, k in err)


def test_curve_grows_while_measuring():
    import ui.widgets.speed_graph_dialog as mod
    dlg = mod.SpeedGraphDialog("/dev/sdb")
    dlg._previous = [[0, 50.0], [10**9, 60.0]]
    for n in range(3):
        dlg._on_point({"point": [n * 10**9, 100.0 + n], "count": 188,
                       "size": 500 * 10**9})
        assert len(dlg._curve.getData()[0]) == n + 1
    assert (dlg._progress.value(), dlg._progress.maximum()) == (3, 188)
    dlg._on_done(_res())
    assert len(dlg._curve.getData()[0]) == 10
    dlg.deleteLater()
    assert dlg._plot.getPlotItem().buttonsHidden  # без «A» pyqtgraph в углу


def test_timeout_leaves_nothing_behind(monkeypatch):
    import subprocess
    import sys

    import pytest

    from core import privileged_helper as P
    procs, real = [], subprocess.Popen
    monkeypatch.setattr(P.subprocess, "Popen",
                        lambda *a, **k: procs.append(real(*a, **k)) or procs[-1])
    with pytest.raises(subprocess.TimeoutExpired):
        P._run_streaming([sys.executable, "-c", "import time; time.sleep(30)"],
                         0.2, lambda line: True)
    assert procs[0].returncode is not None and procs[0].stdout.closed
