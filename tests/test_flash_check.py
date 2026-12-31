"""tests/test_flash_check.py — core/flash_check.py: проверка флешки на подделку (W5.3).

Образцы вывода в tests/data/ сняты с реальных прогонов f3 7.x/8.x:
- f3read_ok.txt    — kb.offsec.nl/tools/other/f3 (f3 7.2)
- f3read_fake.txt  — unix.stackexchange.com/q/438449 (поддельная флешка)
- f3write_sample.txt — fight-flash-fraud.readthedocs.io/en/latest/usage.html
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core import flash_check

DATA = Path(__file__).resolve().parent / "data"


# ---------------------------------------------------------------------------
# Разбор вывода f3read
# ---------------------------------------------------------------------------

def test_parse_f3read_ok_sample():
    text = (DATA / "f3read_ok.txt").read_text(encoding="utf-8")
    s = flash_check.parse_f3read(text)
    assert s.ok_sectors == 1942960
    assert s.lost_sectors == 0
    assert s.ok_h == "948.71 MB"
    assert s.lost_h == "0.00 Byte"
    assert s.read_speed == "835.91 MB/s"
    assert s.files_seen == 1
    assert s.fake is False


def test_parse_f3read_fake_sample():
    text = (DATA / "f3read_fake.txt").read_text(encoding="utf-8")
    s = flash_check.parse_f3read(text)
    assert s.ok_sectors == 7604112
    assert s.lost_sectors == 244832
    assert s.lost_h == "119.55 MB"
    assert s.files_seen == 4
    assert s.fake is True


def test_parse_f3read_garbage_is_unparsed():
    s = flash_check.parse_f3read("random text\nnothing here\n")
    assert s.ok_sectors is None
    assert s.lost_sectors is None
    assert s.fake is None
    assert s.files_seen == 0


# ---------------------------------------------------------------------------
# Разбор вывода f3write / построчный прогресс
# ---------------------------------------------------------------------------

def test_parse_f3write_sample():
    text = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    s = flash_check.parse_f3write(text)
    assert s.files_created == 4
    assert s.write_speed == "2.22 MB/s"
    # «Free space: 3.74 GB» — первое значение до записи файлов.
    assert s.free_bytes > 3 * (1 << 30)


def test_progress_lines():
    assert flash_check.f3write_file_index("Creating file 12.h2w ... OK!") == 12
    assert flash_check.f3write_file_index("Free space: 3.74 GB") is None
    assert flash_check.f3read_file_index(
        "Validating file 7.h2w ...       0/  2097152/      0/      0") == 7
    assert flash_check.f3read_file_index("  Data OK: 3.00 GB (x)") is None


def test_free_space_line():
    line = "Free space: 3.74 GB"
    assert flash_check.f3write_free_bytes(line) == int(3.74 * (1 << 30))
    assert flash_check.f3write_free_bytes("Creating file 1.h2w") is None


# ---------------------------------------------------------------------------
# lsblk → точки монтирования
# ---------------------------------------------------------------------------

def test_mountpoints_from_lsblk():
    out = json.dumps({"blockdevices": [
        {"name": "sdb", "mountpoints": [None], "children": [
            {"name": "sdb1", "mountpoints": ["/media/user/USB"]},
        ]},
    ]})
    assert flash_check.mountpoints_from_lsblk(out) == ["/media/user/USB"]


def test_mountpoints_from_lsblk_multiple_and_bad_json():
    out = json.dumps({"blockdevices": [
        {"name": "sdb", "mountpoints": ["/a", "/b"]},
    ]})
    assert flash_check.mountpoints_from_lsblk(out) == ["/a", "/b"]
    assert flash_check.mountpoints_from_lsblk("not json") == []
    # Старый lsblk: ключ mountpoint (строка) вместо mountpoints.
    out2 = json.dumps({"blockdevices": [
        {"name": "sdb1", "mountpoint": "/mnt/x"},
    ]})
    assert flash_check.mountpoints_from_lsblk(out2) == ["/mnt/x"]


# ---------------------------------------------------------------------------
# Очистка *.h2w
# ---------------------------------------------------------------------------

def test_cleanup_h2w_removes_only_h2w(tmp_path):
    (tmp_path / "1.h2w").write_text("x")
    (tmp_path / "2.h2w").write_text("x")
    (tmp_path / "keep.txt").write_text("x")
    (tmp_path / "dir.h2w").mkdir()
    assert flash_check.cleanup_h2w(tmp_path) == 2
    assert (tmp_path / "keep.txt").exists()
    assert (tmp_path / "dir.h2w").exists()
    assert not (tmp_path / "1.h2w").exists()


# ---------------------------------------------------------------------------
# run_check — полный цикл write→read→cleanup (подставной runner)
# ---------------------------------------------------------------------------

def _fake_runner(write_out: str, read_out: str, write_rc: int = 0,
                 read_rc: int = 0, create_files: bool = True):
    """Runner-заглушка: «f3write» реально создаёт N.h2w в рабочем каталоге
    (argv[1]), чтобы очистка проверялась по-настоящему."""
    calls = []

    def _run(cmd, on_line):
        calls.append(list(cmd))
        text = write_out if "f3write" in cmd[0] else read_out
        rc = write_rc if "f3write" in cmd[0] else read_rc
        if "f3write" in cmd[0] and rc == 0 and create_files:
            (Path(cmd[1]) / "1.h2w").write_text("x")
        for line in text.splitlines(keepends=True):
            on_line(line)
        return rc, text

    _run.calls = calls
    return _run


def test_run_check_ok(tmp_path):
    # Чужой *.h2w в корне точки монтирования — не трогаем.
    foreign = tmp_path / "1.h2w"
    foreign.write_text("x")
    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    read_out = (DATA / "f3read_ok.txt").read_text(encoding="utf-8")
    progress = []
    res = flash_check.run_check(
        str(tmp_path), progress=progress.append,
        _runner=_fake_runner(write_out, read_out),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is True
    assert res["fake"] is False
    assert res["ok_sectors"] == 1942960
    assert res["lost_sectors"] == 0
    assert res["read_speed"] == "835.91 MB/s"
    # Файлы ЭТОГО запуска удалены вместе с рабочим каталогом…
    assert res["cleaned"] >= 1
    assert not list(tmp_path.glob(".f3-check-*"))
    # …а чужой *.h2w в корне остался нетронутым.
    assert foreign.exists()
    # Прогресс: есть события фаз write и read.
    phases = {p["phase"] for p in progress}
    assert {"write", "read", "cleanup"} <= phases


def test_run_check_fake_detected(tmp_path):
    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    read_out = (DATA / "f3read_fake.txt").read_text(encoding="utf-8")
    res = flash_check.run_check(
        str(tmp_path),
        _runner=_fake_runner(write_out, read_out),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is True
    assert res["fake"] is True
    assert res["lost_sectors"] == 244832
    assert res["lost_h"] == "119.55 MB"


def test_run_check_missing_f3(tmp_path):
    res = flash_check.run_check(
        str(tmp_path),
        _runner=_fake_runner("", ""),
        _which=lambda c: None)
    assert res["ok"] is False
    assert res["error"] == "f3_missing"


def test_run_check_write_failed_still_cleans(tmp_path):
    foreign = tmp_path / "9.h2w"
    foreign.write_text("x")
    res = flash_check.run_check(
        str(tmp_path),
        _runner=_fake_runner("boom\n", "", write_rc=1),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is False
    assert res["error"] == "write_failed"
    # Рабочий каталог этого запуска убран, чужой файл — на месте.
    assert not list(tmp_path.glob(".f3-check-*"))
    assert foreign.exists()


def test_parse_f3read_empty_summary_indeterminate():
    """f3read отработал, но проверено 0 секторов → вердикта «подлинная» нет."""
    s = flash_check.parse_f3read(
        "  Data OK: 0.00 Byte (0 sectors)\n"
        "Data LOST: 0.00 Byte (0 sectors)\n")
    assert s.parsed is True
    assert s.fake is None


def test_run_check_no_space(tmp_path):
    """ФС без свободного места: f3write не создал файлов → не «подлинная»."""
    foreign = tmp_path / "keep.h2w"
    foreign.write_text("x")
    write_out = "Free space: 0.00 Byte\nAverage writing speed: 0.00 Byte/s\n"
    res = flash_check.run_check(
        str(tmp_path),
        _runner=_fake_runner(write_out, "", create_files=False),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is False
    assert res["error"] == "no_space"
    assert res["fake"] is not False
    assert not list(tmp_path.glob(".f3-check-*"))
    assert foreign.exists()


def test_run_check_for_device_not_mounted(monkeypatch):
    monkeypatch.setattr(flash_check, "find_mount_source", lambda d: None)
    res = flash_check.run_check_for_device("/dev/sdb")
    assert res["ok"] is False
    assert res["error"] == "not_mounted"


def test_run_check_for_device_delegates(tmp_path, monkeypatch):
    monkeypatch.setattr(
        flash_check, "find_mount_source",
        lambda d: (str(tmp_path), "/dev/sdb1"))
    seen = {}

    def _rc(mp, **kw):
        seen["mp"] = mp
        seen["device"] = kw.get("device")
        return {"ok": True, "fake": False}

    monkeypatch.setattr(flash_check, "run_check", _rc)
    res = flash_check.run_check_for_device("/dev/sdb")
    assert res["ok"] is True
    assert seen["mp"] == str(tmp_path)
    # Проверка принадлежности — по источнику-разделу, не по всему диску.
    assert seen["device"] == "/dev/sdb1"


# ---------------------------------------------------------------------------
# Отмена проверки (cancel_event): terminate процесса + уборка *.h2w
# ---------------------------------------------------------------------------

def test_run_check_cancelled_during_write(tmp_path):
    """Отмена во время f3write → error='cancelled', f3read не запускается,
    рабочий каталог всё равно убран."""
    import threading

    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    cancel = threading.Event()

    def _run(cmd, on_line):
        _run.calls.append(list(cmd))
        if "f3write" in cmd[0]:
            for line in write_out.splitlines(keepends=True):
                on_line(line)
            cancel.set()  # отмена пришла «пока писали»
            return 0, write_out
        return 0, ""

    _run.calls = []
    res = flash_check.run_check(
        str(tmp_path), _runner=_run, cancel_event=cancel,
        _which=lambda c: f"/usr/bin/{c}")
    assert res["error"] == "cancelled"
    assert res["ok"] is False
    assert [c[0] for c in _run.calls] == ["f3write"]
    assert not list(tmp_path.glob(".f3-check-*"))


def test_run_check_cancelled_during_read(tmp_path):
    """Отмена во время f3read → 'cancelled', а не 'read_failed';
    файлы записи удалены."""
    import threading

    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    cancel = threading.Event()

    def _run(cmd, on_line):
        if "f3write" in cmd[0]:
            (Path(cmd[1]) / "1.h2w").write_text("x")
            for line in write_out.splitlines(keepends=True):
                on_line(line)
            return 0, write_out
        cancel.set()
        return 1, "interrupted"

    res = flash_check.run_check(
        str(tmp_path), _runner=_run, cancel_event=cancel,
        _which=lambda c: f"/usr/bin/{c}")
    assert res["error"] == "cancelled"
    assert res["cleaned"] >= 1
    assert not list(tmp_path.glob(".f3-check-*"))


def test_default_runner_terminates_process_on_cancel():
    """Встроенный runner: выставленный cancel_event гасит живой процесс
    (terminate → при затягивании kill) — тест не зависает надолго."""
    import threading
    import time

    cancel = threading.Event()
    lines = []

    def _watcher():
        time.sleep(0.3)
        cancel.set()

    threading.Thread(target=_watcher, daemon=True).start()
    t0 = time.monotonic()
    rc, _text = flash_check._default_runner(
        ["sleep", "60"], lines.append, cancel_event=cancel)
    elapsed = time.monotonic() - t0
    assert rc != 0
    assert elapsed < 10, f"runner не прервал процесс вовремя ({elapsed:.1f}s)"


def test_run_check_mount_mismatch(tmp_path):
    """Точка монтирования не принадлежит устройству → отказ ДО создания
    рабочего каталога и запуска f3write."""
    import os  # noqa: F401
    calls = []
    res = flash_check.run_check(
        str(tmp_path), device="/dev/nonexistent0",
        _runner=lambda cmd, on_line: calls.append(cmd) or (0, ""),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is False
    assert res["error"] == "mount_mismatch"
    assert calls == []


def test_run_check_pins_mountpoint_via_fd(tmp_path):
    """Рабочий каталог создаётся через /proc/<pid>/fd/<mp_fd> — при umount
    посреди запуска запись уходит в отсоединённую ФС, а не в чужой раздел."""
    import os
    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    read_out = (DATA / "f3read_ok.txt").read_text(encoding="utf-8")
    runner = _fake_runner(write_out, read_out)
    res = flash_check.run_check(
        str(tmp_path), _runner=runner, _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is True
    workdir = runner.calls[0][1]
    assert workdir.startswith(f"/proc/{os.getpid()}/fd/")
    assert not list(tmp_path.glob(".f3-check-*"))
    assert res["cleaned"] >= 1


def test_run_check_cancelled_before_workdir(tmp_path):
    """Отмена до старта — рабочий каталог вообще не создаётся."""
    import threading
    cancel = threading.Event()
    cancel.set()
    res = flash_check.run_check(
        str(tmp_path), cancel_event=cancel,
        _runner=lambda cmd, on_line: (0, ""),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["error"] == "cancelled"
    assert not list(tmp_path.glob(".f3-check-*"))


def test_mount_sources_from_lsblk_pairs_partition():
    """Источник монтирования — раздел, а не весь диск: st_dev точки
    сравнивается со st_rdev раздела."""
    text = json.dumps({"blockdevices": [
        {"name": "sdb", "mountpoints": [None], "children": [
            {"name": "sdb1", "mountpoints": ["/media/USB"]}]}]})
    pairs = flash_check.mount_sources_from_lsblk(text)
    assert pairs == [("/dev/sdb1", "/media/USB")]


def test_run_check_for_device_checks_partition_identity(tmp_path, monkeypatch):
    """Цепочка /dev/sdb → /dev/sdb1 → mountpoint: проверка идёт по st_rdev
    раздела — обычные флешки с разделами больше не отлетают."""
    monkeypatch.setattr(
        flash_check, "find_mount_source",
        lambda d: (str(tmp_path), "/dev/sdb1"))
    import os as _os
    mp_dev = _os.fstat(_os.open(str(tmp_path), _os.O_RDONLY)).st_dev

    class _St:
        st_rdev = mp_dev

    real_stat = _os.stat
    monkeypatch.setattr(
        flash_check.os, "stat",
        lambda p, *a, **k: _St() if p == "/dev/sdb1" else real_stat(p, *a, **k))
    write_out = (DATA / "f3write_sample.txt").read_text(encoding="utf-8")
    read_out = (DATA / "f3read_ok.txt").read_text(encoding="utf-8")
    res = flash_check.run_check_for_device(
        "/dev/sdb",
        _runner=_fake_runner(write_out, read_out),
        _which=lambda c: f"/usr/bin/{c}")
    assert res["ok"] is True and res["fake"] is False
    assert res["mountpoint"] == str(tmp_path)


def test_runner_splits_backspace_progress():
    """f3 переписывает проценты через \\b: каждое обновление — отдельный кусок."""
    seen = []
    code = r"import sys; sys.stdout.write('file 1 ... 0.00%\b\b  \b\b12.50%\b\b OK!\n')"
    rc, text = flash_check._default_runner([sys.executable, "-c", code], seen.append)
    assert rc == 0 and "OK!" in text
    assert [s for s in (flash_check.f3_percent(x) for x in seen) if s is not None] == [0.0, 12.5]


def test_run_check_reports_percent(tmp_path):
    write_out = "Creating file 1.h2w ... \n50.00% -- 1 MB/s\n"
    read_out = (DATA / "f3read_ok.txt").read_text(encoding="utf-8")
    progress = []
    flash_check.run_check(
        str(tmp_path), progress=progress.append,
        _runner=_fake_runner(write_out, read_out),
        _which=lambda c: f"/usr/bin/{c}")
    assert any(p["phase"] == "write" and p.get("percent") == 50.0 for p in progress)


def test_run_check_for_device_media_state_guard(tmp_path, monkeypatch):
    """media_state — ожидаемое <diskseq>-<size>: подменённый носитель
    не получает запись (круг 6)."""
    import core.flash_check as fc
    import core.media_identity as mi
    monkeypatch.setattr(mi, "media_state", lambda d: "9-OTHER")
    seen = []
    monkeypatch.setattr(fc, "run_check",
                        lambda *a, **k: seen.append(k) or {"ok": True})
    res = fc.run_check_for_device("/dev/sdr", media_state="1-100")
    assert res.get("error") == "media_changed" and not seen

    # Совпало — проверка идёт
    monkeypatch.setattr(mi, "media_state", lambda d: "1-100")
    monkeypatch.setattr(fc, "find_mount_source",
                        lambda d: (str(tmp_path), "/dev/sdr1"))
    monkeypatch.setattr(fc, "run_check",
                        lambda *a, **k: {"ok": True})
    assert fc.run_check_for_device("/dev/sdr", media_state="1-100")["ok"]


def test_media_state_validated_after_mount_pin(monkeypatch, tmp_path):
    """Подмена между сверкой и захватом точки: run_check перепроверяет
    media_state ПОСЛЕ открытия dir-fd — «media_changed» (круг 10, P1)."""
    import os
    from types import SimpleNamespace
    mp = tmp_path / "mnt"
    mp.mkdir()
    calls = []
    states = iter(["1-100", "1-100", "9-999"])   # до пина совпало, после — подмена
    monkeypatch.setattr(
        "core.media_identity.media_state",
        lambda d: calls.append(d) or next(states))
    monkeypatch.setattr(flash_check, "find_mount_source",
                        lambda d: (str(mp), "/dev/sdb1"))
    real_stat = os.stat
    monkeypatch.setattr(
        "os.stat",
        lambda p, *a, **k: SimpleNamespace(st_rdev=real_stat(mp).st_dev)
        if p == "/dev/sdb1" else real_stat(p, *a, **k))
    res = flash_check.run_check_for_device(
        "/dev/sdb", media_state="1-100",
        _runner=lambda *a, **k: None, _which=lambda n: True,
        )
    assert res["error"] == "media_changed"
    assert res["ok"] is False
