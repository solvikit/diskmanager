"""Op-lock для аппаратных сбросов: reset не должен прерывать идущую
операцию на диске (badblocks -n / ремап / refresh / копирование держат
device-op flock; раньше reset-команды её не брали — могли оборвать
запись на полуслове).
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path
from unittest.mock import MagicMock, patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_rstlocks", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_reset_locks")


def _capture(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def test_sg_reset_refused_while_op_lock_held(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    fd, err = _HELPER._try_device_op_lock("/dev/sdb")
    assert fd is not None, err
    try:
        rc, payload = _capture(_HELPER._cmd_sg_reset, "/dev/sdb", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"


def test_nvme_reset_refused_while_op_lock_held(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    fd, err = _HELPER._try_device_op_lock("/dev/nvme0n1")
    assert fd is not None, err
    try:
        rc, payload = _capture(_HELPER._cmd_nvme_reset, "/dev/nvme0n1", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"


def test_sg_reset_releases_lock_after_run(monkeypatch, tmp_path):
    """Свободный диск: reset выполняется (sg_reset отсутствует →
    sg_reset_not_found) и лок отпускается — повторная попытка взять его
    успешна."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    rc, payload = _capture(_HELPER._cmd_sg_reset, "/dev/sdb", _log())
    assert payload.get("error") != "device_busy"
    fd, err = _HELPER._try_device_op_lock("/dev/sdb")
    assert fd is not None, f"lock left held after reset: {err}"
    _HELPER._release_device_op_lock(fd)


def test_host_reset_locks_devices_on_host(monkeypatch, tmp_path):
    """ata-host-reset лочит все блочные устройства хоста: занятое хоть
    одно — сброс отказан."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_host_block_devices", lambda host: ["/dev/sdb", "/dev/sdc"])
    fd, err = _HELPER._try_device_op_lock("/dev/sdc")
    assert fd is not None, err
    try:
        rc, payload = _capture(_HELPER._cmd_ata_host_reset, "host0", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"
    assert payload["device"] == "/dev/sdc"


def test_pcie_flr_locks_namespaces(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_bdf_block_devices", lambda bdf: ["/dev/nvme0n1"])
    monkeypatch.setattr(_HELPER.Path, "exists", lambda self: True)
    fd, err = _HELPER._try_device_op_lock("/dev/nvme0n1")
    assert fd is not None, err
    try:
        rc, payload = _capture(
            _HELPER._cmd_pcie_flr, "0000:01:00.0", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"


def test_badblocks_import_writes_meta_on_new_file(monkeypatch, tmp_path):
    """Импорт badblocks в пустой surface-файл обязан писать meta-запись —
    без неё summarize() не находит serial и maintenance отвергает файл."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    out = tmp_path / "bb.out"
    out.write_text("3\n7\n", encoding="utf-8")
    n = _HELPER._badblocks_import_results({
        "device": "/dev/sdb", "serial": "SN1",
        "out_file": str(out), "physical": 4096,
    })
    assert n == 16  # два блока × 8 LBA экстента
    surface = tmp_path / "sdb.SN1.ndjson"
    lines = [json.loads(l) for l in surface.read_text().splitlines()]
    assert lines[0]["kind"] == "meta"
    assert lines[0]["serial"] == "SN1"
    lbas = [r["lba"] for r in lines if r["kind"] == "sector"]
    assert lbas == list(range(24, 32)) + list(range(56, 64))

    # Сводка читает serial → maintenance принимает файл как «свой».
    from core.surface_scan import summarize
    s = summarize(surface.read_text().splitlines())
    assert s.serial == "SN1"
    assert s.bad_sectors == list(range(24, 32)) + list(range(56, 64))


def test_badblocks_import_appends_after_existing_meta(monkeypatch, tmp_path):
    """В файл скана meta уже есть — дублировать её нельзя."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    surface = tmp_path / "sdb.SN1.ndjson"
    surface.write_text(
        '{"kind": "meta", "serial": "SN1", "total_blocks": 100}\n'
        '{"kind": "sector", "lba": 5, "error": "EIO"}\n',
        encoding="utf-8")
    out = tmp_path / "bb.out"
    out.write_text("2\n", encoding="utf-8")
    n = _HELPER._badblocks_import_results({
        "device": "/dev/sdb", "serial": "SN1",
        "out_file": str(out), "physical": 512,
    })
    assert n == 1
    lines = [json.loads(l) for l in surface.read_text().splitlines()]
    metas = [r for r in lines if r["kind"] == "meta"]
    assert len(metas) == 1


def test_nvme_reset_locks_sibling_namespaces(monkeypatch, tmp_path):
    """nvme reset бьёт по контроллеру: занятый соседний namespace →
    отказ до выполнения команды."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(_HELPER, "_nvme_namespaces",
                        lambda d: ["/dev/nvme0n1", "/dev/nvme0n2"])
    fd, err = _HELPER._try_device_op_lock("/dev/nvme0n2")
    assert fd is not None, err
    try:
        rc, payload = _capture(_HELPER._cmd_nvme_reset, "/dev/nvme0n1", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"
    assert payload["device"] == "/dev/nvme0n2"


def test_nvme_reset_refuses_mounted_sibling(monkeypatch, tmp_path):
    """Смонтированный соседний namespace → отказ даже при свободных локах."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_nvme_namespaces",
                        lambda d: ["/dev/nvme0n1", "/dev/nvme0n2"])
    monkeypatch.setattr(
        _HELPER, "_get_mounts_for_device",
        lambda d: [{"device": d, "mountpoint": "/mnt/x"}]
        if d == "/dev/nvme0n2" else [])
    rc, payload = _capture(_HELPER._cmd_nvme_reset, "/dev/nvme0n1", _log())
    assert rc == 2
    assert payload["error"] == "device_mounted"
    assert payload["device"] == "/dev/nvme0n2"


def test_fsck_ext_write_refused_while_op_lock_held(monkeypatch, tmp_path):
    """Пишущий ремонт ФС обязан сталкиваться с device-op lock'ом:
    badblocks -n / ремап / refresh пишут те же сектора."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    # Лок взят на раздел → тот же файл, что и на диске (sdb1 → sdb).
    fd, err = _HELPER._try_device_op_lock("/dev/sdb1")
    assert fd is not None, err
    try:
        rc, payload = _capture(
            _HELPER._cmd_fsck_ext, "/dev/sdb1", False, _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"


def test_fsck_ext_write_holds_lock_during_repair(monkeypatch, tmp_path):
    """Во время прогона e2fsck лок ДЕРЖИТСЯ — второй писатель не стартует."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    seen = {}

    def fake_run(cmd, timeout, pass_fds=()):
        fd, err = _HELPER._try_device_op_lock("/dev/sdb")
        seen["second_writer"] = err
        if fd is not None:
            _HELPER._release_device_op_lock(fd)
        return True, {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(_HELPER, "_run_fs_tool", fake_run)
    rc, payload = _capture(_HELPER._cmd_fsck_ext, "/dev/sdb1", False, _log())
    assert seen["second_writer"] == "device_busy"
    assert payload["ok"] is True


def test_fs_repair_child_inherits_op_lock(monkeypatch, tmp_path):
    """Пишущий ремонт отдаёт fd op-lock'а ребёнку: смерть helper'а не
    отпускает защиту, пока e2fsck ещё пишет метаданные."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    seen = {}

    def fake_run(cmd, **kw):
        seen["pass_fds"] = kw.get("pass_fds", ())
        alive = 0
        for fd in kw["pass_fds"]:
            try:
                os.fstat(fd)
                alive += 1
            except OSError:
                pass
        seen["fds_alive"] = alive
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(_HELPER.subprocess, "run", fake_run)
    ok, res = _HELPER._run_fs_write_locked(
        "/dev/sdb1", ["e2fsck", "-y", "/dev/sdb1"], 60, _log())
    assert ok
    assert len(seen["pass_fds"]) == 1
    assert seen["fds_alive"] == 1


def test_fsck_ext_readonly_does_not_need_op_lock(monkeypatch, tmp_path):
    """Read-only проверка (-n) не пишет — лок не нужен даже при занятом."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(
        _HELPER, "_run_fs_tool",
        lambda cmd, timeout, pass_fds=(): (True, {"returncode": 0,
                                                  "stdout": "", "stderr": ""}))
    fd, err = _HELPER._try_device_op_lock("/dev/sdb")
    assert fd is not None, err
    try:
        rc, payload = _capture(
            _HELPER._cmd_fsck_ext, "/dev/sdb1", True, _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert payload["ok"] is True


def test_refresh_stop_without_session(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_refresh_session_path",
        lambda: tmp_path / "refresh.session.json")
    rc, payload = _capture(_HELPER._cmd_refresh_stop, _log())
    assert rc == 0
    assert payload["ok"] is True
    assert payload["note"] == "no_running_refresh"


def test_refresh_stop_clears_stale_session(monkeypatch, tmp_path):
    """Session с мёртвым pid → очищается, ok."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    sf = tmp_path / "refresh.session.json"
    sf.write_text(json.dumps({
        "pid": 99999999, "start_ticks": 1,
        "device": "/dev/sdb", "serial": "S1"}))
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sf)
    rc, payload = _capture(_HELPER._cmd_refresh_stop, _log())
    assert rc == 0
    assert payload["note"] == "stale_session_cleared"
    assert not sf.exists()


def test_refresh_stop_refuses_foreign_pid(monkeypatch, tmp_path):
    """expect_pid не совпал → чужой прогон не трогаем."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    sf = tmp_path / "refresh.session.json"
    sf.write_text(json.dumps({
        "pid": 4242, "start_ticks": 1,
        "device": "/dev/sdb", "serial": "S1"}))
    monkeypatch.setattr(_HELPER, "_refresh_session_path", lambda: sf)
    rc, payload = _capture(
        _HELPER._cmd_refresh_stop, _log(), expect_pid=777)
    assert rc == 2
    assert payload["error"] == "stale_session"
    assert sf.exists()  # чужую сессию не чистим


def test_refresh_refuses_while_another_run_active(monkeypatch, tmp_path):
    """Session-файл refresh один на всех → второй прогон (даже на другом
    диске) отклоняется глобальным run-lock'ом, а не пишет поверх чужого
    стоп-таргета."""
    import fcntl as _f
    import os as _o
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_device_op_lock_path",
                        lambda d: tmp_path / "op.lock")
    run_lock = tmp_path / "refresh.run.lock"
    monkeypatch.setattr(_HELPER, "_refresh_run_lock_path", lambda: run_lock)
    fd = _o.open(run_lock, _o.O_RDWR | _o.O_CREAT, 0o600)
    _f.flock(fd, _f.LOCK_EX | _f.LOCK_NB)
    try:
        rc, payload = _capture(
            _HELPER._cmd_refresh_run, "/dev/sdb", "S1", 150.0, 10, False,
            _log())
    finally:
        _f.flock(fd, _f.LOCK_UN)
        _o.close(fd)
    assert rc == 2
    assert payload["error"] == "refresh_busy"


def test_ata_host_reset_refuses_when_claim_fails(monkeypatch, tmp_path):
    """O_EXCL-claim на затронутом устройстве не удался (занято/смонтировано)
    — сброс не выполняется даже после захвата op-lock."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_host_block_devices", lambda host: ["/dev/nonexistent-x"])
    rc, payload = _capture(_HELPER._cmd_ata_host_reset, "host0", _log())
    assert rc == 2
    assert payload["error"] == "open_failed"
    assert payload["device"] == "/dev/nonexistent-x"


def test_ata_host_reset_rechecks_mounts_after_claim(monkeypatch, tmp_path):
    """Mount, появившийся за время авторизации, ловится перепроверкой
    ПОСЛЕ захвата O_EXCL — до записи в sysfs не доходит."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_host_block_devices", lambda host: ["/dev/sdb"])
    monkeypatch.setattr(
        _HELPER, "_excl_claim_devices", lambda devs: ([424242], None, None))
    monkeypatch.setattr(_HELPER, "_close_fds", lambda fds: None)
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/media/NEW"}]
    monkeypatch.setattr(
        _HELPER, "_get_mounts_for_device", lambda d: mounts)
    writes = []
    monkeypatch.setattr(
        _HELPER.Path, "write_text",
        lambda self, text, *a, **k: writes.append(str(self)))
    rc, payload = _capture(_HELPER._cmd_ata_host_reset, "host0", _log())
    assert rc == 2
    assert payload["error"] == "device_mounted"
    assert payload["device"] == "/dev/sdb"
    assert writes == []


def test_excl_claim_devices_claims_and_releases(tmp_path):
    """Claim успешен на реальных файлах; на несуществующем — open_failed,
    все взятые fd закрыты."""
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.touch()
    b.touch()
    fds, err, dev = _HELPER._excl_claim_devices([str(a), str(b)])
    assert err is None and len(fds) == 2
    assert all(os.fstat(fd) is not None for fd in fds)
    _HELPER._close_fds(fds)

    fds, err, dev = _HELPER._excl_claim_devices(
        [str(a), str(tmp_path / "gone"), str(b)])
    assert err == "open_failed"
    assert dev == str(tmp_path / "gone")
    assert fds == []
