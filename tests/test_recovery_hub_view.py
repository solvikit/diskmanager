"""W3.4: RecoveryHubView tiles + «Незаконченные копии» and
SafeCopyView destination guards (source / system disk / too small)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QObject, pyqtSignal, QEvent, QThread
from PyQt6.QtWidgets import QApplication, QPushButton

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeManager(QObject):
    """Stand-in for RecoveryManager: records start(), exposes the signals."""

    session_finished = pyqtSignal(object)
    progress_updated = pyqtSignal(object)
    state_changed = pyqtSignal(object)
    error_occurred = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.started = []

    def start(self, req, *, is_manual_mode):
        self.started.append((req, is_manual_mode))


def _store(*snaps):
    from core.device_state_store import DeviceStateStore

    store = DeviceStateStore()
    for snap in snaps:
        store.publish_snapshot(snap)
    return store


def _snap(path, model="", serial="", capacity=0, health="Good"):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path, model=model, serial=serial,
        capacity_bytes=capacity, health_status=health,
    )


def _hub(store, **kwargs):
    from ui.views.recovery_hub_view import RecoveryHubView

    return RecoveryHubView(store, **kwargs)


def _pump_until(cond, timeout=5.0):
    """Process Qt events until cond() is True (for async precheck worker)."""
    import time

    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)
    return cond()


def _resumeable_hub(tmp_path, records=None, store=None, **over):
    """Hub ready for resume: manual mode on, confirmation/precheck pass."""
    from types import SimpleNamespace

    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, records if records is not None else [rec])
    kw = dict(
        status_fn=lambda: {"ok": True, "running": False},
        confirm_fn=lambda s, w: True,
        alert_fn=lambda *a, **k: None,
        precheck_fn=lambda s, d, t=None: {"ok": True},
        sessions_log=log,
        app_cfg=SimpleNamespace(manual_mode_only=False),
    )
    kw.update(over)
    if store is None:
        store = _store(_snap("/dev/sda"), _snap("/dev/sdb"))
    v = _hub(store, **kw)
    # Статус опрашивается в фоне — ждём его прихода, иначе resume-кнопка
    # ещё disabled (recovery_running=None) и клик ни во что не уйдёт.
    _pump_until(lambda: v._recovery_running is not None)
    return v, rec


# ---------------------------------------------------------------------------
# Tiles
# ---------------------------------------------------------------------------

def test_four_tiles_present():
    v = _hub(_store(_snap("/dev/sda", "Disk A", "SNA")))
    titles = {key: btn.text() for key, btn in v._tiles.items()}
    assert set(titles) == {"safe_copy", "photorec", "testdisk", "fsck"}
    assert "Скопировать весь диск" in titles["safe_copy"]
    assert "Найти удалённые файлы" in titles["photorec"]
    assert "Восстановить разделы" in titles["testdisk"]
    assert "Проверить файловую систему" in titles["fsck"]
    v.deleteLater()


def test_tile_click_emits_action_requested():
    store = _store(_snap("/dev/sda", "Disk A", "SNA"))
    v = _hub(store)
    v.set_device("/dev/sda")
    seen = []
    v.action_requested.connect(lambda path, key: seen.append((path, key)))
    for key in ("safe_copy", "photorec", "testdisk", "fsck"):
        v._tiles[key].click()
    QApplication.processEvents()
    assert seen == [
        ("/dev/sda", "safe_copy"),
        ("/dev/sda", "photorec"),
        ("/dev/sda", "testdisk"),
        ("/dev/sda", "fsck"),
    ]
    v.deleteLater()


@pytest.mark.parametrize("health", ["Bad", "Failed", "Good"])
def test_no_tile_marked_on_entry(health):
    """Ни одна плитка не подсвечена при входе в раздел — выбор за пользователем."""
    store = _store(_snap("/dev/sda", "Disk A", "SNA", health=health))
    v = _hub(store)
    v.set_device("/dev/sda")
    for tile in v._tiles.values():
        assert "рекомендуется" not in tile.text()
    v.deleteLater()


def test_set_device_updates_device_row():
    store = _store(
        _snap("/dev/sda", "Disk A", "SNA"),
        _snap("/dev/sdb", "Disk B", "SNB"),
    )
    v = _hub(store)
    v.set_device("/dev/sdb")
    assert v._current_path == "/dev/sdb"
    assert "/dev/sdb" in v._device_name.text()
    seen = []
    v.action_requested.connect(lambda path, key: seen.append((path, key)))
    v._tiles["photorec"].click()
    QApplication.processEvents()
    assert seen == [("/dev/sdb", "photorec")]
    v.deleteLater()


# ---------------------------------------------------------------------------
# Незаконченные копии
# ---------------------------------------------------------------------------

def _sessions_file(tmp_path, records):
    log = tmp_path / "recovery_sessions.jsonl"
    log.write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
    )
    return log


def _unfinished_record(tmp_path, source="/dev/sda", destination="/dev/sdb"):
    mapfile = tmp_path / "dev_sda_1.map"
    mapfile.write_text("# map", encoding="utf-8")
    return {
        "timestamp": "2026-01-01T00:00:00",
        "source": source,
        "destination": destination,
        "profile": "balanced",
        "result": "failed",
        "rescued_bytes": 123,
        "mapfile": str(mapfile),
        "duration_seconds": 10,
        "read_errors": 1,
        "bad_sector_bytes": 512,
        "recommendation": "retry",
    }


def test_unfinished_section_lists_session(tmp_path):
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"ok": True, "running": False},
        sessions_log=log,
    )
    texts = [lbl.text() for lbl in v._unfinished_labels()]
    assert any("/dev/sda" in t and "/dev/sdb" in t for t in texts)
    v.deleteLater()


def test_unfinished_section_empty_without_sessions(tmp_path):
    log = _sessions_file(tmp_path, [])
    v = _hub(
        _store(_snap("/dev/sda")),
        status_fn=lambda: {"ok": True, "running": False},
        sessions_log=log,
    )
    assert v._unfinished_labels() == []
    v.deleteLater()


def test_finished_session_not_listed(tmp_path):
    rec = _unfinished_record(tmp_path)
    rec["result"] = "success"
    log = _sessions_file(tmp_path, [rec])
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"ok": True, "running": False},
        sessions_log=log,
    )
    assert v._unfinished_labels() == []
    v.deleteLater()


def test_resume_starts_manager_with_saved_mapfile(tmp_path):
    from unittest.mock import patch

    v, rec = _resumeable_hub(tmp_path)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, manual = managers[0].started[0]
    assert req.source_device == "/dev/sda"
    assert req.destination_target == "/dev/sdb"
    assert str(req.mapfile_path) == rec["mapfile"]
    assert manual is True
    v.deleteLater()


def test_resume_preserves_max_retries_zero(tmp_path):
    """max_retries=0 в сессии — валидное значение (ddrescue -r0), не должно
    превращаться в -1 через `or -1`."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["max_retries"] = 0
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.max_retries == 0
    v.deleteLater()


def test_resume_old_opensuperclone_session_uses_ddrescue(tmp_path):
    """OpenSuperClone больше не запускаем: старая запись с ним продолжается
    через ddrescue, в том числе проверка перед стартом."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryTool

    rec = _unfinished_record(tmp_path)
    rec["tool"] = "opensuperclone"
    seen = {}
    v, _ = _resumeable_hub(
        tmp_path, records=[rec],
        precheck_fn=lambda s, d, t=None: (
            seen.update(tool=t), {"ok": True})[1])
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.tool == RecoveryTool.DDRESCUE
    assert seen["tool"] == "ddrescue"  # precheck проверял тот же tool
    v.deleteLater()


def test_resume_falls_back_to_ddrescue_for_old_records(tmp_path):
    """Записи без поля tool (старые прогоны) → ddrescue, как раньше."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryTool

    v, _ = _resumeable_hub(tmp_path)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.tool == RecoveryTool.DDRESCUE
    v.deleteLater()


def test_resume_finish_updates_sessions_log(tmp_path):
    """After manager reports completion the jsonl gets a new record and the
    session leaves the unfinished list."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState, RecoverySummary

    v, rec = _resumeable_hub(tmp_path)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    fake = managers[0]
    # While resuming — no other resume may start
    v.refresh_unfinished()
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()

    summary = RecoverySummary(
        result="success", state=RecoveryState.COMPLETED,
        source_device="/dev/sda", destination_target="/dev/sdb",
        tool="ddrescue", mapfile_path=rec["mapfile"],
        log_path=str(rec["mapfile"]).replace(".map", ".log"),
        rescued_bytes=200, bad_sector_bytes=0, bad_areas=0,
        read_errors=0, started_at="2026-01-01T00:00:00",
        finished_at="2026-01-01T01:00:00", recommendation="ok",
        profile="balanced",
    )
    fake.session_finished.emit(summary)
    QApplication.processEvents()
    lines = [json.loads(l) for l in v._sessions_log.read_text().splitlines() if l.strip()]
    assert lines[-1]["result"] == "success"
    assert lines[-1]["mapfile"] == rec["mapfile"]
    assert v._unfinished_sessions() == []
    v.deleteLater()


def test_resume_requires_confirmation(tmp_path):
    from unittest.mock import patch

    calls = []
    managers = []
    v, rec = _resumeable_hub(
        tmp_path,
        confirm_fn=lambda s, w: calls.append((s, w)) or False,
    )
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert len(calls) == 1
    assert managers == []
    v.deleteLater()


def test_resume_warns_when_serial_not_recorded(tmp_path):
    from unittest.mock import patch

    seen = []
    v, rec = _resumeable_hub(
        tmp_path, confirm_fn=lambda s, w: seen.append(w) or True
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    assert any("серийн" in x.lower() for x in seen[0])
    assert len(managers) == 1
    v.deleteLater()


def test_resume_blocked_without_manual_mode(tmp_path):
    from unittest.mock import patch
    from types import SimpleNamespace
    from core.op_mode import OpMode

    v, rec = _resumeable_hub(
        tmp_path,
        app_cfg=SimpleNamespace(manual_mode_only=True),
        op_mode_mgr=SimpleNamespace(mode=OpMode.AUTO),
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_resume_blocked_when_dst_mounted(tmp_path):
    from unittest.mock import patch
    from core.mount_guard import MountEntry

    v, rec = _resumeable_hub(tmp_path)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch(
        "ui.views.recovery_hub_view.get_mount_points",
        return_value=[MountEntry(device="/dev/sdb1", mountpoint="/media/d")],
    ):
        v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_resume_blocked_when_dst_is_system_disk(tmp_path):
    from unittest.mock import patch
    from core.mount_guard import MountEntry

    v, rec = _resumeable_hub(tmp_path)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch(
        "ui.views.recovery_hub_view.get_mount_points",
        return_value=[MountEntry(device="/dev/sdb1", mountpoint="/")],
    ):
        v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_resume_blocked_when_source_detached(tmp_path):
    rec = _unfinished_record(tmp_path, source="/dev/sdz", destination="/dev/sdb")
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_resume_blocked_on_precheck_failure(tmp_path):
    from unittest.mock import patch

    v, rec = _resumeable_hub(
        tmp_path,
        precheck_fn=lambda s, d, t=None: {"ok": False, "blockers": ["dst mounted"]},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    v.deleteLater()


def test_resume_blocked_on_serial_mismatch(tmp_path):
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["source_serial"] = "DIFFERENT"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(tmp_path, records=[rec], store=store)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_usb_bridge_serial_does_not_hide_media_change(tmp_path, monkeypatch):
    """Номер ридера один на все карты: сверяем SMART, подключение, метку, объём."""
    import dataclasses

    import ui.views.recovery_hub_view as rhv
    mark, conn = ["FS-1"], ["boot:7-100"]
    monkeypatch.setattr(rhv, "media_mark", lambda _d: mark[0])
    monkeypatch.setattr(rhv, "connection_id", lambda _d: conn[0])
    card = dataclasses.replace(_snap("/dev/sda", serial="AU8461"), transport="USB")
    v, _ = _resumeable_hub(tmp_path, records=[], store=_store(card))
    rec = {"source": "/dev/sda", "source_serial": "058F00000001",
           "source_smart_serial": "AU8461", "source_mark": "FS-1",
           "source_connection": "boot:7-100"}
    dst = {"source": "", "destination": "/dev/sda", "destination_serial": "058F00000001",
           "destination_smart_serial": "AU8461", "destination_connection": "boot:7-100"}
    assert not v._is_other_disk(rec, "source") and not v._unproven_media(rec)
    assert not v._unproven_media(dst)
    assert v._is_other_disk({**rec, "source_smart_serial": "OTHER"}, "source")

    conn[0] = "boot:8-100"              # карту вынимали, та же метка
    assert not v._is_other_disk(rec, "source") and not v._unproven_media(rec)
    # Карту назначения вынимали: метка при копировании меняется — предупреждаем.
    assert v._unproven_media(dst) == ["/dev/sda"]
    assert any("/dev/sda" in w for w in v._resume_warnings(dst))
    mark[0] = "FS-2"
    assert v._is_other_disk(rec, "source")
    mark[0] = ""                        # больная карта не отдала разметку
    assert not v._is_other_disk(rec, "source")
    assert v._unproven_media(rec) == ["/dev/sda"]
    conn[0] = "boot:9-200"
    assert v._is_other_disk(rec, "source") and v._is_other_disk(dst, "destination")

    # В запись идёт проверенное подключение; сменили после проверок — пусто.
    v._manager_factory = _FakeManager
    for state, want in (("9-200", "boot:9-200"), ("8-200", "")):
        run = {**_unfinished_record(tmp_path), "source": "/dev/sda"}
        v._resume_states = {"source": state, "destination": ""}
        v._launch_resume(run)
        assert run["source_connection"] == want
    v.deleteLater()


# --- review round 2: findings 1-5 ----------------------------------------

def test_precheck_serial_mismatch_blocks(tmp_path):
    """Fresh S/N from precheck must match the session's recorded S/N (P1)."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["source_serial"] = "SNA"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        precheck_fn=lambda s, d, t=None: {"ok": True, "source_serial": "OTHER"},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    v.deleteLater()


def test_precheck_empty_serial_blocks(tmp_path):
    """Session has serial, device reports none now → cannot verify → block."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["source_serial"] = "SNA"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        precheck_fn=lambda s, d, t=None: {"ok": True, "source_serial": ""},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    v.deleteLater()


def test_disk_substituted_during_confirm_blocks(tmp_path):
    """Confirm → device swapped → fresh precheck serial differs → block."""
    from unittest.mock import patch
    from core.device_state_store import DeviceSnapshot

    rec = _unfinished_record(tmp_path)
    rec["source_serial"] = "SNA"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )

    def swap_and_confirm(session, warnings):
        store.publish_snapshot(
            DeviceSnapshot(path="/dev/sda", serial="OTHER")
        )
        return True

    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        confirm_fn=swap_and_confirm,
        precheck_fn=lambda s, d, t=None: {"ok": True, "source_serial": "OTHER"},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    v.deleteLater()


def test_fresh_serial_propagates_to_session(tmp_path):
    """Old record without serial + precheck serial → carried into next record."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState, RecoverySummary

    v, rec = _resumeable_hub(
        tmp_path,
        precheck_fn=lambda s, d, t=None: {"ok": True, "source_serial": "SNA"},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    summary = RecoverySummary(
        result="success", state=RecoveryState.COMPLETED,
        source_device="/dev/sda", destination_target="/dev/sdb",
        tool="ddrescue", mapfile_path=rec["mapfile"], log_path="x.log",
        rescued_bytes=1, bad_sector_bytes=0, bad_areas=0, read_errors=0,
        started_at="2026-01-01T00:00:00", finished_at="2026-01-01T01:00:00",
        recommendation="ok", profile="balanced",
    )
    managers[0].session_finished.emit(summary)
    QApplication.processEvents()
    lines = [json.loads(l) for l in v._sessions_log.read_text().splitlines() if l.strip()]
    assert lines[-1]["source_serial"] == "SNA"
    v.deleteLater()


def test_refresh_skips_status_while_resuming(tmp_path):
    """While local resume runs, hub must NOT call recovery-status — the
    one-shot exit_code belongs to the worker (P2)."""
    from unittest.mock import patch

    calls = []
    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, rec = _resumeable_hub(tmp_path, status_fn=counting_status)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    n = len(calls)
    v.refresh_unfinished()
    assert len(calls) == n  # no extra status call while _resuming
    v.deleteLater()


def test_precheck_runs_off_ui_thread(tmp_path):
    """pkexec precheck must not run synchronously on the GUI thread (P2)."""
    import threading
    from unittest.mock import patch

    main_tid = threading.current_thread().ident
    seen = []

    def slow_precheck(s, d, t=None):
        seen.append(threading.current_thread().ident)
        import time
        time.sleep(0.3)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=slow_precheck)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        # immediately after click: precheck still running, no manager yet
        assert managers == []
        assert not v._unfinished_resume_buttons()[0].isEnabled()
        assert _pump_until(lambda: managers)
    assert seen and seen[0] != main_tid
    v.deleteLater()


def test_partial_resume_carries_serial_forward(tmp_path):
    """resume → partial → resume again keeps working and keeps the serial."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState, RecoverySummary

    rec = _unfinished_record(tmp_path)
    rec["source_serial"] = "SNA"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        precheck_fn=lambda s, d, t=None: {"ok": True, "source_serial": "SNA"},
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)

        summary = RecoverySummary(
            result="partial", state=RecoveryState.COMPLETED,
            source_device="/dev/sda", destination_target="/dev/sdb",
            tool="ddrescue", mapfile_path=rec["mapfile"], log_path="x.log",
            rescued_bytes=1, bad_sector_bytes=10, bad_areas=1, read_errors=2,
            started_at="2026-01-01T00:00:00", finished_at="2026-01-01T01:00:00",
            recommendation="retry", profile="balanced",
        )
        managers[0].session_finished.emit(summary)
        QApplication.processEvents()

        # Still unfinished (partial) — and the new record kept the serial
        sessions = v._unfinished_sessions()
        assert len(sessions) == 1
        assert sessions[0].get("source_serial") == "SNA"

        # Second resume works
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: len(managers) == 2)
    v.deleteLater()


# --- review round 3 --------------------------------------------------------

def test_mode_switch_during_precheck_blocks(tmp_path):
    """Manual verified pre-check, user flips to Auto during pkexec auth —
    _on_precheck_done must re-check the mode and refuse to launch (P1)."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from core.op_mode import OpMode

    op = SimpleNamespace(mode=OpMode.MANUAL)

    def flip_mode_precheck(s, d, t=None):
        op.mode = OpMode.AUTO  # user switched while pkexec waited
        return {"ok": True}

    v, rec = _resumeable_hub(
        tmp_path,
        app_cfg=SimpleNamespace(manual_mode_only=True),
        op_mode_mgr=op,
        precheck_fn=flip_mode_precheck,
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    v.deleteLater()


def test_hub_deletelater_during_precheck_no_crash(tmp_path):
    """deleteLater() (NOT close()) while the precheck thread runs: the widget
    is destroyed for real and the live worker is detached, not killed (P1)."""
    import threading
    from unittest.mock import patch

    gate = threading.Event()

    def gated_precheck(s, d, t=None):
        gate.wait(10)  # safety release so the thread never outlives the test
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated_precheck)
    destroyed = []
    v.destroyed.connect(lambda *_: destroyed.append(1))
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        assert v._precheck_in_progress
        worker = v._precheck_worker
        v.deleteLater()  # pure DeferredDelete path — no closeEvent
        QApplication.sendPostedEvents(v, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        assert destroyed, "widget must actually be destroyed"
        assert worker.isRunning()  # worker detached, not killed with the view
        assert worker.parent() is None
        gate.set()
        assert worker.wait(10_000)  # run() exits once the gate opens


def test_delete_after_result_ready_but_run_still_active(tmp_path):
    """result_ready is handled while run() is STILL inside → _precheck_worker
    is already None; destroying the view must still stop/detach the live
    thread instead of leaving it as a doomed child (P1)."""
    import threading
    from unittest.mock import patch

    gate = threading.Event()

    from ui.views.recovery_hub_view import _ResumePrecheckWorker

    class SlowWorker(_ResumePrecheckWorker):
        def run(self):
            try:
                result = self._fn(self._source, self._destination)
            except Exception as exc:  # noqa: BLE001
                result = {"error": str(exc)}
            self.result_ready.emit(result)  # handler clears _precheck_worker…
            gate.wait(10)                   # …but run() is still inside

    v, rec = _resumeable_hub(
        tmp_path, manager_factory=lambda: _FakeManager()
    )
    destroyed = []
    v.destroyed.connect(lambda *_: destroyed.append(1))
    with patch("ui.views.recovery_hub_view._ResumePrecheckWorker", SlowWorker), \
         patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        # wait until the result is processed while run() is still sleeping
        assert _pump_until(lambda: not v._precheck_in_progress)
        assert v._precheck_worker is None
        # own worker via the registry-backed helper — never findChildren()
        # (a stray running QThread from another test would be picked up)
        worker = v._my_precheck_workers()[0]
        v.deleteLater()
        QApplication.sendPostedEvents(v, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        assert destroyed
        assert worker.parent() is None  # detached — survives the view
        gate.set()
        assert worker.wait(10_000)


# --- review round 5 --------------------------------------------------------

def test_close_detaches_precheck_and_restores_ui(tmp_path):
    """close() hides but does NOT delete the view: the live worker is
    detached instantly (no wait) AND the UI is unstuck — status label
    hidden, resume buttons re-enabled (P1)."""
    import threading
    from unittest.mock import patch

    gate = threading.Event()

    def gated_precheck(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated_precheck)
    destroyed = []
    v.destroyed.connect(lambda *_: destroyed.append(1))
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        assert v._precheck_in_progress
        # parent never shown → use isHidden(), not isVisible()
        assert not v._precheck_status.isHidden()
        worker = v._precheck_worker

        v.close()  # closeEvent — widget stays alive, just hidden

        assert not destroyed, "close() must not destroy the widget"
        assert not v._precheck_in_progress
        assert v._precheck_status.isHidden()
        # refresh_unfinished() ran → buttons rebuilt and enabled again
        btns = v._unfinished_resume_buttons()
        assert btns and all(b.isEnabled() for b in btns)
        # worker detached instantly, still running — no wait on the GUI
        assert worker.isRunning()
        assert worker.parent() is None
        gate.set()
        assert worker.wait(10_000)
    v.deleteLater()


def test_parent_deleted_with_live_precheck_worker(tmp_path):
    """Parent container deleted with a live worker: the child view's
    destroyed-handler fires while the worker's C++ side may already be on
    its way out — accesses are guarded and a still-running thread is
    detached (setParent(None)) so it survives the teardown (P2)."""
    import threading
    from unittest.mock import patch
    from PyQt6.QtWidgets import QWidget

    gate = threading.Event()

    def gated_precheck(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    container = QWidget()
    v, rec = _resumeable_hub(
        tmp_path, precheck_fn=gated_precheck, parent=container
    )
    destroyed = []
    v.destroyed.connect(lambda *_: destroyed.append(1))
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        assert v._precheck_in_progress
        worker = v._precheck_worker
        container.deleteLater()  # parent goes → child view destroyed
        QApplication.sendPostedEvents(container, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        assert destroyed, "child view must be destroyed with its parent"
        assert worker.isRunning()  # detached before the parent teardown
        assert worker.parent() is None
        gate.set()
        assert worker.wait(10_000)


def test_stop_detaches_all_live_workers(tmp_path):
    """Two REAL workers registered through _start_precheck (the only way
    they should ever enter _precheck_workers): stopping the view detaches
    every one of them, and each is dropped from _DETACHED_PRECHECK_WORKERS
    on finished (P2)."""
    import threading
    from ui.views.recovery_hub_view import _LIVE_PRECHECK_WORKERS

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated)
    # real registration path — _on_resume's in-progress gate is what a
    # second click would hit, so _start_precheck is invoked directly
    v._start_precheck(rec)
    w1 = v._precheck_worker
    v._start_precheck(rec)
    w2 = v._precheck_worker
    assert w1 is not w2
    assert set(v._my_precheck_workers()) == {w1, w2}
    QApplication.processEvents()

    v.deleteLater()
    QApplication.sendPostedEvents(v, QEvent.Type.DeferredDelete)
    QApplication.processEvents()

    for w in (w1, w2):
        assert w.isRunning()
        assert w.parent() is None
    gate.set()
    assert w1.wait(10_000)
    assert w2.wait(10_000)
    # detached workers remove themselves from the module registry
    assert _pump_until(lambda: not _LIVE_PRECHECK_WORKERS)


def test_about_to_quit_drains_detached_workers(tmp_path):
    """aboutToQuit with a live detached worker must run a BOUNDED wait() on
    it — otherwise teardown deletes the C++ QThread on a live thread →
    'QThread: Destroyed while still running' crash (P1)."""
    import threading
    from unittest.mock import patch
    from ui.views.recovery_hub_view import (
        _LIVE_PRECHECK_WORKERS, _DRAIN_PER_THREAD_MS,
    )

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated)
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        worker = v._precheck_worker
        v.deleteLater()
        QApplication.sendPostedEvents(v, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        assert worker in _LIVE_PRECHECK_WORKERS

        calls = []
        orig_wait = worker.wait
        worker.wait = lambda *a, **k: calls.append(a) or orig_wait(*a, **k)
        QApplication.instance().aboutToQuit.emit()
        assert calls, "drain must wait() on the live worker"
        # the wait is bounded — per-thread cap applied
        assert all(a and a[0] <= _DRAIN_PER_THREAD_MS for a in calls)
        gate.set()
        assert orig_wait(10_000)


def test_close_does_not_call_status_fn(tmp_path):
    """closeEvent must NOT run the synchronous pkexec status_fn on the GUI
    thread (P1): it only hides the label and re-enables buttons — the list
    rebuild happens on the next showEvent."""
    import threading
    from unittest.mock import patch

    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(
        tmp_path, status_fn=counting_status, precheck_fn=gated
    )
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        assert v._precheck_in_progress
        worker = v._precheck_worker
        assert _pump_until(lambda: not v._status_pending)
        n = len(calls)
        v.close()
        assert len(calls) == n, "status_fn must not run during closeEvent"
        btns = v._unfinished_resume_buttons()
        assert btns and all(b.isEnabled() for b in btns)
        gate.set()
        assert worker.wait(10_000)
        # but the status call DOES happen when the view is shown again
        v.show()
        QApplication.processEvents()
        assert _pump_until(lambda: not v._status_pending)
        assert len(calls) > n
    v.deleteLater()


def test_about_to_quit_drains_attached_worker(tmp_path):
    """Hub STILL ALIVE with a precheck in flight (polkit dialog open):
    aboutToQuit must wait on ATTACHED workers too — not only detached
    ones — or teardown deletes the QThread on a live thread (P1)."""
    import threading
    from unittest.mock import patch
    from ui.views.recovery_hub_view import (
        _LIVE_PRECHECK_WORKERS, _DRAIN_PER_THREAD_MS,
    )

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated)
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        worker = v._precheck_worker
        # attached: still parented to the live view
        assert worker in _LIVE_PRECHECK_WORKERS
        assert worker.parent() is v
        calls = []
        orig_wait = worker.wait
        worker.wait = lambda *a, **k: calls.append(a) or orig_wait(*a, **k)
        QApplication.instance().aboutToQuit.emit()
        assert calls, "drain must wait() on the attached live worker"
        assert all(a and a[0] <= _DRAIN_PER_THREAD_MS for a in calls)
        gate.set()
        assert orig_wait(10_000)
    v.deleteLater()


def test_about_to_quit_terminates_surviving_worker(tmp_path):
    """A worker still inside pkexec when the bounded drain expires:
    terminate() + wait() is the accepted last resort at app exit — a live
    QThread must not outlive teardown (Medium)."""
    import threading
    from unittest.mock import patch

    gate = threading.Event()  # never released — the wait slice always expires

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated)
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        worker = v._precheck_worker
        term_calls = []
        orig_term = worker.terminate
        worker.terminate = (
            lambda *a, **k: term_calls.append(1) or orig_term(*a, **k)
        )
        orig_wait = worker.wait
        QApplication.instance().aboutToQuit.emit()
        assert term_calls, "surviving worker must be terminate()d at exit"
        assert orig_wait(10_000)  # killed thread finishes promptly
        assert not worker.isRunning()
    v.deleteLater()


def test_sender_identifies_emitting_worker(tmp_path):
    """The stale-guard relies on sender(): result_ready must be connected
    DIRECTLY to the bound slot so sender() IS the emitting worker — a
    relay/lambda wrapper would break worker identification (nit)."""
    v, rec = _resumeable_hub(
        tmp_path, manager_factory=lambda: _FakeManager()
    )
    senders = []
    orig = v._on_precheck_done

    def spy(pre):
        senders.append(v.sender())
        return orig(pre)

    v._on_precheck_done = spy  # instance attr — picked up at connect time
    v._start_precheck(rec)
    worker = v._precheck_worker
    assert _pump_until(lambda: senders)
    assert senders == [worker]
    v.deleteLater()


def test_resume_finished_on_hidden_view_rebuilds_without_status(tmp_path):
    """session_finished while the hub is hidden: state resets and the
    unfinished list rebuilds — but NO pkexec status_fn runs (P2)."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState, RecoverySummary

    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, rec = _resumeable_hub(tmp_path, status_fn=counting_status)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
        v.close()  # hidden, not destroyed
        assert _pump_until(lambda: not v._status_pending)
        n = len(calls)
        summary = RecoverySummary(
            result="success", state=RecoveryState.COMPLETED,
            source_device="/dev/sda", destination_target="/dev/sdb",
            tool="ddrescue", mapfile_path=rec["mapfile"], log_path="x.log",
            rescued_bytes=1, bad_sector_bytes=0, bad_areas=0, read_errors=0,
            started_at="2026-01-01T00:00:00", finished_at="2026-01-01T01:00:00",
            recommendation="ok", profile="balanced",
        )
        managers[0].session_finished.emit(summary)
        QApplication.processEvents()
        assert not v._resuming
        assert len(calls) == n  # no pkexec status on a hidden widget
        assert v._unfinished_sessions() == []  # success record → list empty
        assert v._unfinished_resume_buttons() == []  # rows WERE rebuilt
    v.deleteLater()


def test_resume_error_on_hidden_view_rebuilds_without_status(tmp_path):
    """error_occurred while the hub is hidden: same guarantee — state
    resets, list rebuilds, status_fn is not called (P2)."""
    from unittest.mock import patch

    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, rec = _resumeable_hub(tmp_path, status_fn=counting_status)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
        v.close()
        assert _pump_until(lambda: not v._status_pending)
        n = len(calls)
        managers[0].error_occurred.emit("disk gone")
        QApplication.processEvents()
        assert not v._resuming
        assert len(calls) == n
        # session still unfinished → rebuilt row, button re-enabled
        btns = v._unfinished_resume_buttons()
        assert btns and all(b.isEnabled() for b in btns)
    v.deleteLater()


def test_stale_view_refreshes_on_late_show(tmp_path):
    """View created long ago and only now shown: data older than
    _REFRESH_STALE_S is stale → showEvent DOES refresh status (P2)."""
    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, rec = _resumeable_hub(tmp_path, status_fn=counting_status)
    assert _pump_until(lambda: calls and not v._status_pending)
    n = len(calls)
    v._last_refresh_mono = float("-inf")  # pretend the init refresh was long ago
    v.show()
    assert _pump_until(lambda: len(calls) > n)
    v.deleteLater()


def test_stale_result_ready_does_not_apply_to_new_session(tmp_path):
    """An old worker's late result_ready must be fully ignored — it must
    not clear flags, hide the status, or consume _pending_session which
    now belongs to a NEWER worker (P1)."""
    import threading

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec_a = _resumeable_hub(tmp_path, precheck_fn=gated)
    rec_b = dict(rec_a)  # a different pending session (new object)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    v._start_precheck(rec_a)
    w1 = v._precheck_worker
    v._start_precheck(rec_b)  # supersedes: tracked worker + pending = w2/b
    w2 = v._precheck_worker
    assert w1 is not w2

    w1.result_ready.emit({"ok": False, "blockers": ["stale"]})
    QApplication.processEvents()
    assert v._pending_session is rec_b  # NOT consumed by the stale emit
    assert v._precheck_in_progress
    assert v._precheck_worker is w2
    assert managers == []

    w2.result_ready.emit({"ok": True})
    QApplication.processEvents()
    assert v._pending_session is None
    assert len(managers) == 1  # the CURRENT worker's result applied
    gate.set()
    assert w1.wait(10_000)
    assert w2.wait(10_000)
    v.deleteLater()


def test_no_double_status_on_first_show(tmp_path):
    """__init__ already refreshes the unfinished list → the FIRST showEvent
    must not re-run the synchronous pkexec status_fn; a later hide→show
    DOES refresh (P2 — no double status call)."""
    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, rec = _resumeable_hub(tmp_path, status_fn=counting_status)
    assert _pump_until(lambda: not v._status_pending)
    n = len(calls)
    v.show()
    QApplication.processEvents()
    assert _pump_until(lambda: not v._status_pending)
    assert len(calls) == n, "first showEvent must not re-query status"
    v.hide()
    v.show()
    QApplication.processEvents()
    assert _pump_until(lambda: not v._status_pending)
    assert len(calls) == n + 1, "hide→show must refresh exactly once"
    v.deleteLater()


def test_close_show_new_precheck_while_old_alive(tmp_path):
    """close() → show() → resume again: a NEW precheck starts while the
    detached old worker is still running — no shared-state corruption (P2)."""
    import threading
    from unittest.mock import patch

    gate = threading.Event()

    def gated(s, d, t=None):
        gate.wait(10)
        return {"ok": True}

    v, rec = _resumeable_hub(tmp_path, precheck_fn=gated)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        QApplication.processEvents()
        w1 = v._precheck_worker
        v.close()
        assert w1.isRunning()
        assert w1.parent() is None
        v.show()  # showEvent → refresh_unfinished rebuild
        QApplication.processEvents()
        btns = v._unfinished_resume_buttons()
        assert btns and all(b.isEnabled() for b in btns)
        btns[0].click()
        QApplication.processEvents()
        w2 = v._precheck_worker
        assert w2 is not None and w2 is not w1
        assert w1.isRunning() and w2.isRunning()
        gate.set()
        assert w1.wait(10_000)
        assert w2.wait(10_000)
    v.deleteLater()


def test_direct_precheck_done_call_clears_worker_ref(tmp_path):
    """_on_precheck_done invoked directly (sender()==None, no signal) must
    still drop the _precheck_worker ref — a leftover would wrongly survive
    as if a worker were alive (P2)."""
    v, rec = _resumeable_hub(tmp_path)
    v._precheck_worker = object()  # stale non-None ref
    v._precheck_in_progress = True
    v._pending_session = None
    v._on_precheck_done({"ok": False, "blockers": ["b"]})
    assert v._precheck_worker is None
    v.deleteLater()


def test_lsblk_meta_handles_spaced_model():
    """lsblk MODEL with spaces must not leak into SERIAL (P2):
    'Samsung SSD 870 EVO 1TB' + 'SNA' → serial 'SNA'."""
    import importlib.util
    import json as _json
    from pathlib import Path
    from unittest.mock import patch, MagicMock

    helper_path = (
        Path(__file__).resolve().parent.parent
        / "scripts" / "diskmanager-helper.py"
    )
    spec = importlib.util.spec_from_file_location("dm_helper_meta", helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    fake = MagicMock()
    fake.returncode = 0
    fake.stdout = _json.dumps({
        "blockdevices": [
            {"model": "Samsung SSD 870 EVO 1TB", "serial": "SNA"}
        ]
    })
    with patch.object(helper.subprocess, "run", return_value=fake):
        meta = helper._get_lsblk_meta("/dev/sda")
    assert meta["serial"] == "SNA"
    assert meta["model"] == "Samsung SSD 870 EVO 1TB"


def test_core_device_meta_handles_spaced_model():
    """Same fix in core.recovery_manager._get_device_meta (P2)."""
    import json as _json
    from unittest.mock import patch, MagicMock

    fake = MagicMock()
    fake.returncode = 0
    fake.stdout = _json.dumps({
        "blockdevices": [
            {"model": "Samsung SSD 870 EVO 1TB", "serial": "SNA"}
        ]
    })
    with patch("subprocess.run", return_value=fake):
        from core.recovery_manager import _get_device_meta
        meta = _get_device_meta("/dev/sda")
    assert meta["serial"] == "SNA"
    assert meta["model"] == "Samsung SSD 870 EVO 1TB"


def test_retry_button_restores_resume_after_status_fix(tmp_path):
    """Transient status error → 'Повторить проверку' → healthy helper →
    resume buttons enabled again (P2)."""
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])
    state = {"fail": True}

    def flaky_status():
        if state["fail"]:
            return {"error": "helper_not_found"}
        return {"ok": True, "running": False}

    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=flaky_status,
        sessions_log=log,
    )
    # Опрос статуса фоновый — ждём ответ (error → строка «Повторить»).
    assert _pump_until(lambda: bool(v._unfinished_retry_buttons()))
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()
    retry = v._unfinished_retry_buttons()
    assert retry, "expected a 'Повторить проверку' button on status error"
    state["fail"] = False
    retry[0].click()
    # Retry запускает новый фоновый опрос — ждём healthy-ответ.
    assert _pump_until(lambda: v._recovery_running is False)
    for btn in v._unfinished_resume_buttons():
        assert btn.isEnabled()
    v.deleteLater()


def test_resume_disabled_while_running(tmp_path):
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"ok": True, "running": True, "pid": 7},
        sessions_log=log,
    )
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()
    v.deleteLater()


def test_status_error_does_not_crash(tmp_path):
    log = _sessions_file(tmp_path, [])
    v = _hub(
        _store(_snap("/dev/sda")),
        status_fn=lambda: {"error": "pkexec_not_found"},
        sessions_log=log,
    )
    v.refresh_unfinished()
    v.deleteLater()


def test_resume_disabled_when_status_error(tmp_path):
    """status 'unknown' must not permit a concurrent copy (review P1)."""
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"error": "helper_not_found"},
        sessions_log=log,
    )
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()
    v.deleteLater()


def test_resume_disabled_when_status_raises(tmp_path):
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])

    def boom():
        raise RuntimeError("pkexec gone")

    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=boom,
        sessions_log=log,
    )
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()
    v.deleteLater()


# ---------------------------------------------------------------------------
# SafeCopyView destination guards
# ---------------------------------------------------------------------------

def _copy_view():
    from ui.views.safe_copy_view import SafeCopyView

    store = _store(
        _snap("/dev/sda", "Disk A", "SNA", capacity=4_000_000_000_000),
        _snap("/dev/sdb", "Disk B", "SNB", capacity=1_000_000_000_000),
        _snap("/dev/sdc", "Disk C", "SNC", capacity=4_000_000_000_000),
    )
    return SafeCopyView(store)


def test_dst_reason_source():
    v = _copy_view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    QApplication.processEvents()
    assert "источник" in v._dst_unavailable_reason("/dev/sda")
    v.deleteLater()


def test_dst_reason_system_disk():
    from unittest.mock import patch
    from core.mount_guard import MountEntry

    v = _copy_view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)

    def fake_mounts(path):
        if path == "/dev/sdc":
            return [MountEntry(device="/dev/sdc1", mountpoint="/")]
        return []

    with patch("ui.views.safe_copy_view.get_mount_points", side_effect=fake_mounts):
        v._sysdisk_cache.clear()
        assert "системн" in v._dst_unavailable_reason("/dev/sdc")
        v._sysdisk_cache.clear()
        assert "мало места" in v._dst_unavailable_reason("/dev/sdb")
    v.deleteLater()


def test_dst_reason_smaller_disk():
    v = _copy_view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    QApplication.processEvents()
    reason = v._dst_unavailable_reason("/dev/sdb")
    assert "мало места" in reason
    # Equal-size disk is fine
    assert v._dst_unavailable_reason("/dev/sdc") == ""
    v.deleteLater()


def test_dst_combo_disables_smaller_disk_item():
    from unittest.mock import patch

    v = _copy_view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    with patch("ui.views.safe_copy_view.get_mount_points", return_value=[]):
        v._sysdisk_cache.clear()
        v._repopulate_dst_combo()
    model = v._dst_combo.model()
    states = {}
    for i in range(v._dst_combo.count()):
        path = v._dst_combo.itemData(i)
        item = model.item(i)
        states[path] = (v._dst_combo.itemText(i), item.isEnabled())
    assert states["/dev/sdb"][1] is False
    assert "мало места" in states["/dev/sdb"][0]
    assert states["/dev/sdc"][1] is True
    v.deleteLater()


def test_start_blocked_when_dst_unavailable():
    """Typed/selected unavailable destination blocks start even with confirmations."""
    from unittest.mock import patch

    v = _copy_view()
    v._chk_risk.setChecked(True)
    v._recover_input.setText("RECOVER")
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    v._serial_input.setText("SNA")
    with patch("ui.views.safe_copy_view.get_mount_points", return_value=[]):
        v._sysdisk_cache.clear()
        v._repopulate_dst_combo()
        v._dst_combo.setEditText("/dev/sdb")
    QApplication.processEvents()
    assert "⛔" in v._dst_info.text()
    assert not v._btn_start.isEnabled()
    v.deleteLater()


def test_sysdisk_cache_has_ttl_not_cleared_per_rebuild():
    """get_mount_points must not run on every dst-list rebuild (review P2)."""
    from unittest.mock import patch

    v = _copy_view()
    calls = []

    def counting(path):
        calls.append(path)
        return []

    with patch("ui.views.safe_copy_view.get_mount_points", side_effect=counting):
        v._sysdisk_cache.clear()
        v._repopulate_dst_combo()
        n1 = len(calls)
        assert n1 > 0
        v._repopulate_dst_combo()
        v._repopulate_dst_combo()
        assert len(calls) == n1  # cached — no new subprocess calls
    v.deleteLater()


# ---------------------------------------------------------------------------
# P1: идентичность назначения при resume (подмена dst-диска)
# ---------------------------------------------------------------------------

def test_resume_blocked_on_dst_serial_mismatch(tmp_path):
    """Record expects dst S/N SNB, /dev/sdb is now another disk → block."""
    rec = _unfinished_record(tmp_path)
    rec["destination_serial"] = "SNB"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="OTHER")
    )
    v, _ = _resumeable_hub(tmp_path, records=[rec], store=store)
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    v._unfinished_resume_buttons()[0].click()
    QApplication.processEvents()
    assert managers == []
    v.deleteLater()


def test_precheck_dst_serial_mismatch_blocks(tmp_path):
    """Snapshot S/N matched, but fresh precheck reports a different dst →
    block (disk swapped while pkexec waited)."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["destination_serial"] = "SNB"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    alerts = []
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        alert_fn=lambda *a, **k: alerts.append(a[0] if a else ""),
        precheck_fn=lambda s, d, t=None: {
            "ok": True, "source_serial": "SNA",
            "destination_serial": "OTHER",
        },
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []
    assert any("другой" in a.lower() for a in alerts)
    v.deleteLater()


def test_precheck_dst_serial_falls_back_to_snapshot(tmp_path):
    """Old helper may not return dst serial — fall back to the monitor
    snapshot instead of declaring the disk unidentified."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["destination_serial"] = "SNB"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        precheck_fn=lambda s, d, t=None: {
            "ok": True, "source_serial": "SNA",
            # no destination_serial — helper не вернул
        },
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.expected_dst_serial == "SNB"
    v.deleteLater()


def test_fresh_dst_serial_propagates_to_request_and_record(tmp_path):
    """Old record without dst serial: fresh precheck serial is captured
    into the session → passed to RecoveryRequest and written to jsonl."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState, RecoverySummary

    v, rec = _resumeable_hub(
        tmp_path,
        precheck_fn=lambda s, d, t=None: {
            "ok": True, "source_serial": "SNA",
            "destination_serial": "SNB",
        },
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.expected_dst_serial == "SNB"
    summary = RecoverySummary(
        result="success", state=RecoveryState.COMPLETED,
        source_device="/dev/sda", destination_target="/dev/sdb",
        tool="ddrescue", mapfile_path=rec["mapfile"], log_path="x.log",
        rescued_bytes=1, bad_sector_bytes=0, bad_areas=0, read_errors=0,
        started_at="2026-01-01T00:00:00", finished_at="2026-01-01T01:00:00",
        recommendation="ok", profile="balanced",
    )
    managers[0].session_finished.emit(summary)
    QApplication.processEvents()
    lines = [json.loads(l) for l in v._sessions_log.read_text().splitlines()
             if l.strip()]
    assert lines[-1]["destination_serial"] == "SNB"
    v.deleteLater()


def test_expected_dst_serial_reaches_recovery_request(tmp_path):
    """Recorded dst serial → RecoveryRequest.expected_dst_serial (helper
    проверит её непосредственно перед открытием диска на запись)."""
    from unittest.mock import patch

    rec = _unfinished_record(tmp_path)
    rec["destination_serial"] = "SNB"
    store = _store(
        _snap("/dev/sda", serial="SNA"), _snap("/dev/sdb", serial="SNB")
    )
    v, _ = _resumeable_hub(
        tmp_path, records=[rec], store=store,
        precheck_fn=lambda s, d, t=None: {
            "ok": True, "source_serial": "SNA",
            "destination_serial": "SNB",
        },
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._unfinished_resume_buttons()[0].click()
        assert _pump_until(lambda: managers)
    req, _ = managers[0].started[0]
    assert req.expected_dst_serial == "SNB"
    v.deleteLater()


# ---------------------------------------------------------------------------
# P2: хаб не вызывает recovery-status, пока сессия копируется в другом окне
# ---------------------------------------------------------------------------

def test_refresh_skips_status_when_recovery_active_elsewhere(tmp_path):
    """Foreign SafeCopyView session is running → hub must NOT call
    recovery-status (one-shot exit_code belongs to that session's worker)."""
    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, _rec = _resumeable_hub(
        tmp_path, status_fn=counting_status,
        recovery_active=lambda: (True, 7),
    )
    v.refresh_unfinished()
    assert calls == []
    v.deleteLater()


def test_refresh_queries_status_after_foreign_session_ends(tmp_path):
    calls = []
    state = {"active": True}

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    v, _rec = _resumeable_hub(
        tmp_path, status_fn=counting_status,
        recovery_active=lambda: (state["active"], 7),
    )
    v.refresh_unfinished()
    assert calls == []
    state["active"] = False
    v.refresh_unfinished()
    assert _pump_until(lambda: not v._status_pending)
    assert len(calls) == 1
    v.deleteLater()


def test_recovery_active_bool_form_accepted(tmp_path):
    """callable may return a plain bool, not only the (bool, epoch) tuple."""
    calls = []
    v, _rec = _resumeable_hub(
        tmp_path, status_fn=lambda: calls.append(1) or {"ok": True},
        recovery_active=lambda: True,
    )
    v.refresh_unfinished()
    assert calls == []
    v.deleteLater()


def test_recovery_active_error_does_not_block_status(tmp_path):
    """Unknown state (callable raised) must not silence the status query."""
    calls = []

    def counting_status():
        calls.append(1)
        return {"ok": True, "running": False}

    def broken():
        raise RuntimeError("boom")

    v, _rec = _resumeable_hub(
        tmp_path, status_fn=counting_status, recovery_active=broken)
    assert _pump_until(lambda: not v._status_pending)
    baseline = len(calls)  # конструктор мог уже опросить статус
    v.refresh_unfinished()
    assert _pump_until(lambda: not v._status_pending)
    assert len(calls) == baseline + 1
    v.deleteLater()


# ---------------------------------------------------------------------------
# P1: busy-гейт resume при активной чужой сессии (SafeCopyView)
# ---------------------------------------------------------------------------

def test_resume_blocked_when_foreign_session_active(tmp_path):
    """Idle-хаб → чужая копия стала активной: кнопки «Продолжить»
    блокируются, а прямой _on_resume отклоняется с понятным текстом —
    supervisor'ы делят синглтон session-файл helper'а (P1)."""
    state = {"active": False}
    alerts = []
    v, rec = _resumeable_hub(
        tmp_path,
        recovery_active=lambda: (state["active"], 7),
        alert_fn=lambda text: alerts.append(text),
    )
    for btn in v._unfinished_resume_buttons():
        assert btn.isEnabled()          # idle — resume доступен

    state["active"] = True
    v.refresh_unfinished()              # status пропускается (busy)
    for btn in v._unfinished_resume_buttons():
        assert not btn.isEnabled()

    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    v._on_resume(rec)                   # прямой вызов — тоже отклонён
    assert alerts
    assert not v._precheck_in_progress
    assert managers == []
    v.deleteLater()


def test_precheck_done_declines_when_foreign_session_started(tmp_path):
    """Чужая сессия открылась, пока висел pkexec precheck: ok-результат
    не запускает resume — финальный колбэк перепроверяет занятость (P1)."""
    from unittest.mock import patch

    state = {"active": False}
    alerts = []

    def precheck(s, d, t=None):
        state["active"] = True          # SafeCopyView открыл сессию за окно auth
        return {"ok": True}

    v, rec = _resumeable_hub(
        tmp_path,
        precheck_fn=precheck,
        recovery_active=lambda: (state["active"], 7),
        alert_fn=lambda text: alerts.append(text),
    )
    managers = []
    v._manager_factory = lambda: managers.append(_FakeManager()) or managers[-1]
    with patch("ui.views.recovery_hub_view.get_mount_points", return_value=[]):
        v._on_resume(rec)
        assert v._precheck_in_progress
        assert _pump_until(lambda: not v._precheck_in_progress)
    assert managers == []               # resume не запущен
    assert alerts
    v.deleteLater()


# ---------------------------------------------------------------------------
# P1: подмена диска назначения во время async precheck в SafeCopyView
# ---------------------------------------------------------------------------

def test_dst_swap_during_precheck_refuses_start(tmp_path, monkeypatch):
    """Свежий serial назначения из precheck не совпал с ожидаемым — ОТКАЗ:
    копия не стартует, expected_dst_serial молча не подменяется (P1)."""
    from pathlib import Path
    import ui.views.safe_copy_view as scv
    from core.recovery_manager import RecoveryRequest, RecoveryTool

    v = _copy_view()
    alerts = []
    monkeypatch.setattr(
        scv, "_crit_q",
        lambda *a, **k: alerts.append(a))
    started = []
    monkeypatch.setattr(
        scv, "RecoveryManager",
        lambda **kw: started.append(1) or _FakeManager())

    req = RecoveryRequest(
        source_device="/dev/sda", destination_target="/dev/sdb",
        tool=RecoveryTool.DDRESCUE,
        mapfile_path=Path("/tmp/m.map"), log_path=Path("/tmp/m.log"),
        profile="balanced", expected_dst_serial="SNB")
    v._pending_req = req
    v._pending_report_dir = Path("/tmp")
    v._session_serials = {"source_serial": "SNA", "destination_serial": "SNB"}

    v._on_precheck_done({
        "ok": True, "source_serial": "SNA", "destination_serial": "SNC"})

    assert started == []                # RecoveryManager не создан
    assert v._manager is None
    assert alerts                       # диалог «диск назначения изменился»
    v.deleteLater()


def test_dst_serial_filled_when_expected_empty(tmp_path, monkeypatch):
    """Пустое ожидание + свежий serial из precheck — фиксируем его в
    запрос (identity-гард усиливается, а не обходится)."""
    from pathlib import Path
    import ui.views.safe_copy_view as scv
    from core.recovery_manager import RecoveryRequest, RecoveryTool

    v = _copy_view()
    monkeypatch.setattr(
        scv.QMessageBox, "critical",
        staticmethod(lambda *a, **k: None))
    managers = []
    monkeypatch.setattr(
        scv, "RecoveryManager",
        lambda **kw: managers.append(_FakeManager()) or managers[-1])

    req = RecoveryRequest(
        source_device="/dev/sda", destination_target="/tmp/image.dd",
        tool=RecoveryTool.DDRESCUE,
        mapfile_path=Path("/tmp/m.map"), log_path=Path("/tmp/m.log"),
        profile="balanced", expected_dst_serial="")
    v._pending_req = req
    v._pending_report_dir = Path("/tmp")
    v._session_serials = {"source_serial": "SNA", "destination_serial": ""}

    v._on_precheck_done({
        "ok": True, "source_serial": "SNA", "destination_serial": "SNB"})

    assert len(managers) == 1
    req_started, _manual = managers[0].started[0]
    assert req_started.expected_dst_serial == "SNB"
    v.deleteLater()


def test_write_start_record_makes_session_resumable(tmp_path):
    """Стартовая запись (in_progress) даёт хабу «Продолжить» после аварийного
    завершения: терминальная запись пишется только из session_finished."""
    from types import SimpleNamespace
    from ui.views.safe_copy_view import SafeCopyView
    from core.recovery_manager import RecoveryRequest, RecoveryTool
    from pathlib import Path
    import json

    mapfile = tmp_path / "dev_sda_1.map"
    req = RecoveryRequest(
        source_device="/dev/sda", destination_target="/dev/sdb",
        tool=RecoveryTool.DDRESCUE,
        mapfile_path=mapfile, log_path=tmp_path / "x.log",
        profile="deep", max_retries=3,
    )
    stub = SimpleNamespace(
        _session_media={},
        _session_serials={"source_serial": "S1", "destination_serial": "S2"})
    # Пишем в sandbox-HOME: метод берёт Path.home()/.local/share/diskmanager.
    import ui.views.safe_copy_view as scv
    monkeypatch = None  # pytest fixture недоступен здесь — используем patch
    from unittest.mock import patch
    with patch.object(Path, "home", return_value=tmp_path):
        SafeCopyView._write_start_record(stub, req)

    log = tmp_path / ".local/share/diskmanager/recovery_sessions.jsonl"
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["result"] == "in_progress"
    assert rec["tool"] == "ddrescue"
    assert rec["mapfile"] == str(mapfile)
    assert rec["max_retries"] == 3

    # Mapfile появляется, когда движок стартует — тогда запись видна хабу.
    mapfile.write_text("# map")
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"ok": True, "running": False},
        sessions_log=log,
    )
    assert v._unfinished_sessions() != []
    v.deleteLater()


def test_safe_copy_set_device_ignored_while_session_open(tmp_path):
    """set_device при живой сессии не перенацеливает источник — воркер
    продолжает писать исходную пару, экран показывает её же."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from ui.views.safe_copy_view import SafeCopyView
    from core.recovery_manager import RecoveryState

    combo = MagicMock()
    combo.count.return_value = 0
    stub = SimpleNamespace(
        _pending_req=None,
        _current_state=RecoveryState.FAST_COPY,
        _src_combo=combo,
        _refresh_mode_banner=lambda: None,
        _current_source="/dev/sda",
    )
    stub._session_open = SafeCopyView._session_open.__get__(stub)
    SafeCopyView.set_device(stub, "/dev/sdz")
    assert stub._current_source == "/dev/sda"  # не перенацелилось
    # Завершённая сессия — перенацеливается как обычно.
    stub._current_state = RecoveryState.COMPLETED
    SafeCopyView.set_device(stub, "/dev/sdz")
    assert stub._current_source == "/dev/sdz"
    # Idle-вью с висящим precheck — тоже заблокировано.
    stub._current_state = RecoveryState.IDLE
    stub._pending_req = object()
    SafeCopyView.set_device(stub, "/dev/sdy")
    assert stub._current_source == "/dev/sdz"


def test_resume_blocked_when_image_file_missing(tmp_path):
    """Образ-назначение удалён, а mapfile жив — resume отклоняется."""
    rec = _unfinished_record(tmp_path, destination=str(tmp_path / "gone.img"))
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    assert v._resume_blocker(rec) != ""
    v.deleteLater()


def test_resume_blocked_when_image_truncated(tmp_path):
    """Образ меньше спасённых байт (урезан/подменён) — resume отклоняется."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 8)  # rescued_bytes=123 > 8
    rec = _unfinished_record(tmp_path, destination=str(img))
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    assert v._resume_blocker(rec) != ""
    v.deleteLater()


def test_resume_passes_when_image_intact(tmp_path):
    """Образ существует и не меньше спасённого объёма — блокера нет."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 200)
    rec = _unfinished_record(tmp_path, destination=str(img))
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    assert v._resume_blocker(rec) == ""
    v.deleteLater()


def test_resume_blocked_when_image_replaced_same_size(tmp_path):
    """Подмена образа файлом той же длины: ino не совпадает с записью —
    blocker отказывает, иначе ddrescue пропустит «спасённые» диапазоны."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 4096)
    rec = _unfinished_record(tmp_path, destination=str(img))
    rec["rescued_bytes"] = 0
    rec["dest_ino"] = img.stat().st_ino + 999999  # чужой файл
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    assert v._resume_blocker(rec) != ""


def test_resume_passes_when_image_identity_matches(tmp_path):
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 4096)
    st = img.stat()
    rec = _unfinished_record(tmp_path, destination=str(img))
    rec["rescued_bytes"] = 0
    rec["dest_dev"], rec["dest_ino"] = st.st_dev, st.st_ino
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    assert v._resume_blocker(rec) == ""


def test_destroyed_reparents_running_resume_manager(tmp_path):
    """Удаление хаба при живом resume: менеджер с QThread-воркером уходит
    под приложение — иначе поток умрёт вместе с хабом."""
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import QApplication

    v, _ = _resumeable_hub(tmp_path)

    class _Mgr(QObject):
        session_finished = pyqtSignal(object)
        error_occurred = pyqtSignal(str)

    mgr = _Mgr(v)
    v._resume_manager = mgr
    v._on_destroyed()

    assert mgr.parent() is QApplication.instance()
    assert v._resume_manager is None


def test_unconfirmed_termination_keeps_resume_disabled(tmp_path):
    """confirmed=False (супервизор умер без exit_code — осиротевший
    ddrescue может ещё писать) → неизвестное состояние, resume выключен."""
    rec = _unfinished_record(tmp_path)
    log = _sessions_file(tmp_path, [rec])
    v = _hub(
        _store(_snap("/dev/sda"), _snap("/dev/sdb")),
        status_fn=lambda: {"ok": True, "running": False,
                           "confirmed": False},
        sessions_log=log,
        app_cfg=None,
    )
    _pump_until(lambda: any(
        "подтвердить" in l.text()
        for l in v._unfinished_labels()))
    assert v._recovery_running is None
    resume_btn = next(
        (b for b in v.findChildren(QPushButton)
         if b.objectName() == "unfinishedResume"), None)
    assert resume_btn is not None
    assert resume_btn.isEnabled() is False
    v.deleteLater()


def test_resume_blocker_uses_identity_marker(tmp_path):
    """Первая запись без dest_ino (крэш до записи идентичности): метка
    <mapfile>.identity от helper'а даёт проверку — чужой файл блочится."""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 4096)
    st = img.stat()
    rec = _unfinished_record(tmp_path, destination=str(img))
    rec["rescued_bytes"] = 0
    v, _ = _resumeable_hub(tmp_path, records=[rec])

    marker = Path(rec["mapfile"] + ".identity")
    # чужой ino → блок
    marker.write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino + 5,
        "destination": str(img)}))
    assert v._resume_blocker(rec) != ""
    # реальный ino → пропуск
    marker.write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": str(img)}))
    assert v._resume_blocker(rec) == ""
    # метка от другого назначения → не считается идентичностью
    marker.write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": "/other/file.img"}))
    assert v._resume_blocker(rec) == ""  # нет identity → warn-only, не блок


def test_launch_resume_forwards_marker_identity(tmp_path):
    """ dest_dev/dest_ino（），_launch_resume 
    <mapfile>.identity  idempotentity  RecoveryRequest —— 
    helper  ino ， size 。"""
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 4096)
    st = img.stat()
    rec = _unfinished_record(tmp_path, destination=str(img))
    rec["rescued_bytes"] = 0
    Path(rec["mapfile"] + ".identity").write_text(json.dumps({
        "dest_dev": st.st_dev, "dest_ino": st.st_ino,
        "destination": str(img)}))
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    managers = []
    v._manager_factory = (
        lambda: managers.append(_FakeManager()) or managers[-1])
    v._launch_resume(rec)
    req = managers[-1].started[-1][0]
    assert req.expected_image_ino == st.st_ino
    assert req.expected_image_dev == st.st_dev
    v.deleteLater()


def test_resume_blocker_checks_mounts_for_block_destination(tmp_path):
    """Назначение-диск, который смонтирован — блок resume (ранее проверка
    жила только в ветке файла-образа и для /dev/ не срабатывала)."""
    from core.mount_guard import MountEntry
    import ui.views.recovery_hub_view as hub_mod

    rec = _unfinished_record(tmp_path, destination="/dev/sdb")
    v, _ = _resumeable_hub(
        tmp_path, records=[rec],
        store=_store(_snap("/dev/sda"), _snap("/dev/sdb")))
    orig = hub_mod.get_mount_points
    hub_mod.get_mount_points = lambda d: [
        MountEntry(device="/dev/sdb1", mountpoint="/media/DATA")]
    try:
        blocker = v._resume_blocker(rec)
    finally:
        hub_mod.get_mount_points = orig
    assert "смонтировано" in blocker
    v.deleteLater()


def test_resume_blocker_blocks_system_mount_destination(tmp_path):
    """Системная точка монтирования на назначении → отдельный отказ."""
    from core.mount_guard import MountEntry
    import ui.views.recovery_hub_view as hub_mod

    rec = _unfinished_record(tmp_path, destination="/dev/sdb")
    v, _ = _resumeable_hub(
        tmp_path, records=[rec],
        store=_store(_snap("/dev/sda"), _snap("/dev/sdb")))
    orig = hub_mod.get_mount_points
    hub_mod.get_mount_points = lambda d: [
        MountEntry(device="/dev/sdb2", mountpoint="/home")]
    try:
        blocker = v._resume_blocker(rec)
    finally:
        hub_mod.get_mount_points = orig
    assert "системный диск" in blocker
    v.deleteLater()


def test_orphaned_manager_outlives_until_worker_finished():
    """Хаб удалён во время resume: менеджер НЕ умирает по бизнес-сигналу
    (он приходит до конца run()) — только по worker.finished."""
    import threading
    from unittest.mock import MagicMock
    from core.recovery_manager import RecoveryManager
    from ui.views import recovery_hub_view as hv

    mgr = RecoveryManager(helper_path="/x")
    worker = MagicMock()
    worker.isRunning.return_value = True
    worker.finished = MagicMock()
    mgr._worker = worker

    # имитируем _on_destroyed без реального destroyed-сигнала
    hub = MagicMock(spec=[])
    hub._resume_manager = mgr
    hub._status_pending = False
    hub._status_workers = []
    hub._stop_precheck_worker = lambda: None
    hv.RecoveryHubView._on_destroyed(hub)

    # менеджер отцеплён, воркер жив → удаление подключено к finished,
    # а не к session_finished/error_occurred
    mgr.deleteLater = MagicMock()
    from PyQt6.QtWidgets import QApplication
    assert mgr.parent() is QApplication.instance()
    worker.finished.connect.assert_called()
    mgr.deleteLater.assert_not_called()


def test_orphaned_manager_deleted_immediately_when_no_worker():
    """Воркера нет/он завершён — deleteLater сразу (поток не живой)."""
    from unittest.mock import MagicMock
    from core.recovery_manager import RecoveryManager
    from ui.views import recovery_hub_view as hv

    mgr = RecoveryManager(helper_path="/x")
    worker = MagicMock()
    worker.isRunning.return_value = False
    mgr._worker = worker
    mgr.deleteLater = MagicMock()

    hub = MagicMock(spec=[])
    hub._resume_manager = mgr
    hub._status_pending = False
    hub._status_workers = []
    hub._stop_precheck_worker = lambda: None
    hv.RecoveryHubView._on_destroyed(hub)
    mgr.deleteLater.assert_called()


def test_resume_blocker_fsid_confirms_dev_drift(tmp_path, monkeypatch):
    """fsid-ветка resume-блокера: st_dev дрейфует после перемонтирования,
    но uuid ФС + inode + тот же путь в метке подтверждают файл — не блок.
    Регрессия: сравнение marker['destination'] == Path(...) всегда было
    ложным (str vs Path), ветка была мёртвой и валидный resume блокировался."""
    from ui.views import recovery_hub_view as rhv
    img = tmp_path / "out.img"
    img.write_bytes(b"\x00" * 4096)
    st = img.stat()
    rec = _unfinished_record(tmp_path, destination=str(img))
    rec["rescued_bytes"] = 0
    v, _ = _resumeable_hub(tmp_path, records=[rec])
    marker = Path(rec["mapfile"] + ".identity")
    marker.write_text(json.dumps({
        "dest_dev": st.st_dev + 99, "dest_ino": st.st_ino,
        "dest_fsid": "aa11bb22", "destination": str(img)}))
    monkeypatch.setattr(rhv, "fs_uuid_of_file", lambda p: "aa11bb22")
    assert v._resume_blocker(rec) == ""
    # чужой uuid ФС → другой раздел → подмена → блок
    monkeypatch.setattr(rhv, "fs_uuid_of_file", lambda p: "ffff0000")
    assert v._resume_blocker(rec) != ""
    v.deleteLater()


def test_card_tiles_image_title_and_no_fsck_for_fat(monkeypatch):
    """Карта с FAT: плитка образа названа прямо, починка ФС скрыта; у диска — как было."""
    import dataclasses

    from ui.views import recovery_hub_view as rhv

    parts = [1]
    monkeypatch.setattr(rhv, "_partition_count", lambda _d: parts[0])
    card = dataclasses.replace(
        _snap("/dev/sdc", "Compact Flash"), device_type="Flash",
        volumes=[{"name": "EOS", "fstype": "vfat"}])
    store = _store(_snap("/dev/sda", "Disk A"), card)
    v = _hub(store)
    v.set_device("/dev/sdc")
    assert "Снять образ" in v._tiles["safe_copy"].text()
    assert v._tiles["fsck"].isHidden()
    # Рядом с FAT есть неподключённый раздел — что на нём, неизвестно.
    parts[0] = 2
    store.publish_snapshot(card)
    assert not v._tiles["fsck"].isHidden()
    store.publish_snapshot(dataclasses.replace(
        card, volumes=[{"name": "data", "fstype": "ext4"}]))
    assert not v._tiles["fsck"].isHidden()
    v.set_device("/dev/sda")
    assert "Скопировать весь диск" in v._tiles["safe_copy"].text()
    assert not v._tiles["fsck"].isHidden()
    v.deleteLater()
