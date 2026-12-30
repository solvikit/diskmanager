"""Разрешение для ИИ в root-помощнике (docs/MCP_AGENT_ACCESS_PLAN.md).

Реальные диски и pkexec не трогаются: сведения о диске подменены, а вместо
команд помощника запускается маленькая заглушка."""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_mcp", _PATH)
H = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(H)

PID = "0123456789abcdef0123456789abcdef"
LOG = logging.getLogger("test_mcp_broker")


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Диск /dev/sdz с серийным номером SER и журнал вызванных команд."""
    state = {"serial": "SER", "mounts": [], "calls": tmp_path / "calls",
             "reply": {"ok": True}, "sleep": 0}
    state["calls"].write_text("")
    monkeypatch.setattr(H, "_get_lsblk_meta", lambda d: {"model": "M", "serial": state["serial"]})
    monkeypatch.setattr(H, "_get_mounts_for_device", lambda d: state["mounts"])
    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: "SMART-SER")
    monkeypatch.setattr(H, "_device_via_usb", lambda d: False)
    monkeypatch.setattr(H, "_scan_bad_sectors", lambda d, s: {1000, 1001})
    monkeypatch.setattr(H, "_mcp_scsi_host", lambda d: "host9")
    monkeypatch.setattr(H, "_host_block_devices", lambda h: ["/dev/sdz"])
    monkeypatch.setattr(H, "_MCP_POLL_S", 0.05)
    monkeypatch.setattr(H, "_mcp_hold_device", lambda d: os.open(os.devnull, os.O_RDONLY))

    def child(args):
        code = ("import json,sys,time;"
                f"open({str(state['calls'])!r},'a').write(json.dumps(sys.argv[1:])+'\\n');"
                f"time.sleep({state['sleep']});print({json.dumps(state['reply'])!r})")
        return [sys.executable, "-c", code, *args]
    monkeypatch.setattr(H, "_mcp_child_argv", child)
    return state


def _calls(env):
    return [json.loads(x) for x in env["calls"].read_text().splitlines()]


def _broker(**over):
    permit = {"id": PID, "uid": os.getuid(), "device": "/dev/sdz", "serial": "SER",
              "ops": sorted(H._MCP_OPS), "max_risk": "R3", "minutes": 30,
              "backup": "confirmed", **over}
    return H._McpBroker(permit, LOG)


def _run(broker, op, **kw):
    kw.setdefault("device", "/dev/sdz1" if op.startswith("fsck") else "/dev/sdz")
    return broker.handle({"action": "run", "op": op, **kw})


def _wait(broker, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        view = broker.handle({"action": "job", "job_id": job_id})
        if view["state"] != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def _grant_args(**over):
    base = dict(permit_id=PID, device="/dev/sdz", serial="SER", ops="selftest",
                max_risk="R1", minutes=30, backup="none")
    return argparse.Namespace(**{**base, **over})


# -- выдача ---------------------------------------------------------------

def test_grant_accepts_valid_frame(env):
    permit, err = H._mcp_validate_grant(_grant_args(), 1000)
    assert err is None
    assert permit["ops"] == ["selftest"] and permit["uid"] == 1000


@pytest.mark.parametrize("over,error", [
    ({"permit_id": "../../etc/x"}, "invalid_permit_id"),
    ({"permit_id": PID + "\n"}, "invalid_permit_id"),
    ({"device": "/dev/sdz1"}, "invalid_device"),
    ({"device": "/etc/passwd"}, "invalid_device"),
    ({"ops": "selftest,format"}, "invalid_ops"),
    ({"ops": ""}, "invalid_ops"),
    ({"ops": "fsck-ext"}, "risk_above_ceiling"),
    ({"minutes": 0}, "invalid_minutes"),
    ({"minutes": 241}, "invalid_minutes"),
    ({"ops": "sector-remap", "max_risk": "R3"}, "backup_decision_required"),
    ({"serial": "OTHER"}, "serial_mismatch"),
])
def test_grant_rejects(env, over, error):
    assert H._mcp_validate_grant(_grant_args(**over), 1000) == (None, error)


def test_grant_needs_known_serial_and_non_system_disk(env):
    env["mounts"] = [{"device": "/dev/sdz1", "mountpoint": "/"}]
    args = _grant_args(ops="surface-scan")
    assert H._mcp_validate_grant(args, 1000)[1] == "system_disk"
    assert H._mcp_validate_grant(_grant_args(), 1000)[1] is None  # самотест можно
    env["serial"] = ""
    assert H._mcp_validate_grant(_grant_args(serial=""), 1000)[1] == "serial_unknown"


def test_ai_cannot_grant_itself(env, monkeypatch, capsys):
    """Без pkexec (не root) выдача невозможна."""
    monkeypatch.setenv("PKEXEC_UID", "1000")
    monkeypatch.setattr(H.os, "geteuid", lambda: 1000)
    assert H._cmd_mcp_grant(_grant_args(), LOG) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "pkexec_required"


def test_no_secure_erase_or_recovery_among_ops():
    assert not any(w in op for op in H._MCP_OPS
                   for w in ("erase", "format", "ddrescue", "testdisk", "sanitize"))


# -- рамки ----------------------------------------------------------------

def test_expired_permit_refuses(env, monkeypatch):
    b = _broker()
    b.deadline = H._mcp_now() - 1
    assert _run(b, "selftest", test_type="short")["error"] == "permit_expired"
    assert b.handle({"action": "status"})["state"] == "expired"
    assert _calls(env) == []


def test_foreign_serial_refuses(env):
    b = _broker()
    env["serial"] = "SWAPPED"
    assert _run(b, "fsck-ext", dry_run=False)["error"] == "serial_mismatch"
    assert _calls(env) == []


def test_risk_and_op_limits(env):
    assert _run(_broker(max_risk="R1"), "badblocks")["error"] == "risk_above_ceiling"
    assert _run(_broker(ops=["selftest"]), "fsck-ext")["error"] == "op_not_permitted"
    assert _run(_broker(), "secure-erase")["error"] == "unknown_op"


def test_system_disk_refused_except_selftest(env):
    env["mounts"] = [{"device": "/dev/sdz2", "mountpoint": "/home"}]
    b = _broker()
    for op in ("surface-scan", "badblocks", "fsck-ext", "sector-remap", "sg-reset"):
        assert _run(b, op, lba=1000)["error"] == "system_disk", op


def test_mounted_disk_refused(env):
    env["mounts"] = [{"device": "/dev/sdz1", "mountpoint": "/mnt/x"}]
    b = _broker()
    for op in ("badblocks", "sector-remap", "sg-reset"):
        assert _run(b, op, lba=1000)["error"] == "device_mounted", op


def test_plan_uses_device_identity_not_smartctl(env, monkeypatch):
    """surface-scan/badblocks ждут --serial = номер носителя (media-… для
    съёмного): smartctl-серийник ридера их проверка не примет."""
    monkeypatch.setattr(H, "_device_identity", lambda d: "media-9-100-b1")
    b = _broker()
    for op in ("surface-scan", "badblocks"):
        plan = b.plan(op, {"op": op}, "/dev/sdz", True)
        assert plan["ok"], (op, plan)
        assert plan["cmd"][plan["cmd"].index("--serial") + 1] == "media-9-100-b1"


def test_plan_sector_remap_reads_scan_by_identity(env, monkeypatch):
    """Файл скана называется по media-identity — remap ищет его по тому
    же номеру, иначе найденные сканом сектора «не существуют»."""
    seen = {}

    def fake_scan(d, s):
        seen["serial"] = s
        return {1000, 1001}

    monkeypatch.setattr(H, "_device_identity", lambda d: "media-9-100-b1")
    monkeypatch.setattr(H, "_scan_bad_sectors", fake_scan)
    plan = _broker().plan(
        "sector-remap", {"op": "sector-remap", "lba": 1000}, "/dev/sdz", False)
    assert plan["ok"], plan
    assert plan["cmd"][plan["cmd"].index("--serial") + 1] == "media-9-100-b1"
    assert seen["serial"] == "media-9-100-b1"


@pytest.mark.parametrize("op,device,error", [
    ("fsck-ext", "/dev/sdz", "partition_required"),
    ("sector-remap", "/dev/sdz1", "whole_disk_required"),
    ("selftest", "/dev/sdz; rm -rf /", "invalid_device"),
    ("selftest", None, "invalid_device"),
])
def test_device_shape(env, op, device, error):
    assert _run(_broker(), op, device=device)["error"] == error


# -- пробный запуск -------------------------------------------------------

@pytest.mark.parametrize("op", ["badblocks", "sector-remap", "sg-reset"])
@pytest.mark.parametrize("flag", [{}, {"dry_run": True}, {"dry_run": 0}, {"dry_run": "false"}])
def test_dry_run_is_default_and_starts_nothing(env, op, flag):
    out = _run(_broker(), op, lba=1000, **flag)
    assert out["ok"] and out["dry_run"] and out["would_run"]
    assert _calls(env) == []


def test_fsck_dry_run_passes_readonly(env):
    b = _broker()
    job = _run(b, "fsck-ntfs")
    assert _wait(b, job["job_id"])["state"] == "done"
    assert _calls(env) == [["fsck-ntfs", "--partition", "/dev/sdz1", "--readonly"]]


def test_btrfs_write_refused(env):
    assert _run(_broker(), "fsck-btrfs", dry_run=False)["error"] == "btrfs_repair_unsupported"


# -- выполнение и пределы -------------------------------------------------

def test_remap_passes_waiver_and_counts(env, monkeypatch):
    monkeypatch.setattr(H, "_MCP_MAX_REMAPS", 1)
    b = _broker(backup="waived")
    job = _run(b, "sector-remap", lba=1000, dry_run=False)
    _wait(b, job["job_id"])
    assert _calls(env) == [["sector-remap", "--device", "/dev/sdz", "--serial",
                            "SMART-SER", "--lba", "1000", "--no-backup-ack"]]
    assert _run(b, "sector-remap", lba=1001, dry_run=False)["error"] == "remap_limit_reached"


@pytest.mark.parametrize("lba,error", [
    (5, "lba_not_in_scan"), (-1, "invalid_lba"), (True, "invalid_lba"), ("1000", "invalid_lba")])
def test_remap_lba_checks(env, lba, error):
    assert _run(_broker(), "sector-remap", lba=lba, dry_run=False)["error"] == error


def test_port_reset_needs_soft_reset_and_own_port(env, monkeypatch):
    b = _broker()
    assert _run(b, "ata-host-reset", dry_run=False)["error"] == "sg_reset_first"
    _wait(b, _run(b, "sg-reset", dry_run=False)["job_id"])
    monkeypatch.setattr(H, "_host_block_devices", lambda h: ["/dev/sdz", "/dev/sda"])
    assert _run(b, "ata-host-reset", dry_run=False)["error"] == "host_shared_with_other_disks"
    monkeypatch.setattr(H, "_host_block_devices", lambda h: ["/dev/sdz"])
    _wait(b, _run(b, "ata-host-reset", dry_run=False)["job_id"])
    assert _calls(env)[-1] == ["ata-host-reset", "--host", "host9"]


def test_one_job_at_a_time(env):
    env["sleep"] = 5
    b = _broker()
    first = _run(b, "fsck-ext", dry_run=False)
    assert _run(b, "fsck-ext", dry_run=False) == {
        "ok": False, "error": "job_running", "job_id": first["job_id"]}
    b.handle({"action": "cancel", "job_id": first["job_id"]})
    assert _wait(b, first["job_id"])["state"] == "cancelled"


def test_revoke_stops_running_repair_and_blocks_new(env):
    env["sleep"] = 30
    b = _broker()
    job = _run(b, "fsck-ext", dry_run=False)
    while not _calls(env):
        time.sleep(0.02)
    assert b.handle({"action": "revoke"})["state"] == "revoked"
    assert _wait(b, job["job_id"])["state"] == "cancelled"
    assert _run(b, "fsck-ext")["error"] == "permit_revoked"
    assert b.finished()


def test_expiry_lets_running_job_finish(env):
    env["sleep"] = 0.5
    b = _broker()
    job = _run(b, "fsck-ext", dry_run=False)
    b.deadline = H._mcp_now() - H._MCP_RESULT_TTL_S - 1
    assert not b.finished()
    assert _wait(b, job["job_id"])["state"] == "done"
    assert not b.finished()  # итог ещё можно забрать
    b.last_end -= H._MCP_RESULT_TTL_S + 1
    assert b.finished()


def test_background_job_polls_to_end_and_aborts(env, monkeypatch):
    seen = []
    replies = iter([{"ok": True, "pid": 7},
                    {"ok": True, "running": True, "percent_remaining": 40},
                    {"ok": True, "running": False, "passed": True}])
    monkeypatch.setattr(H, "_mcp_call", lambda a, timeout=60: (seen.append(a), next(replies))[1])
    b = _broker()
    view = _wait(b, _run(b, "selftest", test_type="short")["job_id"])
    assert (view["state"], view["percent"]) == ("done", 60)
    assert seen[0] == ["smartctl-selftest", "--device", "/dev/sdz", "--type", "short"]

    seen.clear()
    monkeypatch.setattr(H, "_mcp_call", lambda a, timeout=60: (
        seen.append(a), {"ok": True, "pid": 7, "percent": 3,
                         "running": not any(c[0] == "badblocks-stop" for c in seen)})[1])
    job = _run(b, "badblocks", dry_run=False)
    time.sleep(0.2)
    b.handle({"action": "revoke"})
    assert _wait(b, job["job_id"])["state"] == "cancelled"
    assert ["badblocks-stop", "--expect-pid", "7"] in seen


@pytest.mark.parametrize("op,status,state", [
    ("selftest", {"passed": False}, "failed"),
    ("surface-scan", {"last_status": {"state": "done"}}, "done"),
    ("surface-scan", {"last_status": {"state": "killed"}}, "failed"),
    ("badblocks", {"note": "finished", "exit_code": 0}, "done"),
    ("badblocks", {"note": "finished", "exit_code": 1}, "failed"),
    ("badblocks", {"note": "finished", "exit_code": 0, "stop_requested": True}, "failed"),
])
def test_background_result(op, status, state):
    assert H._McpBroker.background_result(op, status)[0] == state


# -- сокет ----------------------------------------------------------------

@pytest.fixture
def served(env, monkeypatch):
    # Не tmp_path: путь unix-сокета не длиннее 108 символов
    folder = tempfile.TemporaryDirectory(prefix="dm-")
    monkeypatch.setattr(H, "_MCP_DIR", Path(folder.name) / "s")
    b = _broker()
    server = H._mcp_open_server(b)
    server.timeout = 0.05
    th = threading.Thread(target=H._mcp_serve, args=(server,), daemon=True)
    th.start()
    yield b, H._MCP_DIR / f"{PID}.sock", th
    b.revoked.set()
    th.join(5)
    folder.cleanup()


def _ask(path, raw: bytes):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(str(path))
        s.sendall(raw + b"\n")
        return s.makefile("rb").readline()


def test_socket_roundtrip_and_cleanup(served):
    b, path, th = served
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(_ask(path, b'{"action":"status"}'))["state"] == "granted"
    assert json.loads(_ask(path, b"garbage"))["error"] == "bad_request"
    assert json.loads(_ask(path, b"[1]"))["error"] == "bad_request"
    assert json.loads(_ask(path, b'{"action":"grant"}'))["error"] == "unknown_action"
    _ask(path, b'{"action":"revoke"}')
    th.join(5)
    assert not th.is_alive() and not path.exists()


def test_socket_ignores_other_user(served):
    b, path, _th = served
    b.permit["uid"] = os.getuid() + 1
    try:
        assert _ask(path, b'{"action":"status"}') == b""
    except ConnectionResetError:
        pass  # соединение оборвано без ответа — тоже отказ


def test_open_server_rejects_unsafe_dir(env, monkeypatch, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(H, "_MCP_DIR", link)
    with pytest.raises(OSError, match="unsafe"):
        H._mcp_open_server(_broker())


def test_fsck_ntfs_readonly_uses_no_action(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(H, "_guard_partition_for_fs_ops", lambda p: (True, ""), raising=False)
    monkeypatch.setattr(H, "_run_fs_tool", lambda cmd, timeout: (
        seen.append(cmd), (True, {"exit_code": 0, "stdout": "", "stderr": ""}))[1])
    monkeypatch.setattr(H, "_run_fs_write_locked", lambda *a: pytest.fail("write"))
    H._cmd_fsck_ntfs("/dev/sdz1", LOG, True)
    assert seen == [["ntfsfix", "-n", "/dev/sdz1"]], capsys.readouterr().out


def test_grant_answers_at_once_and_permit_lives_on(monkeypatch):
    """`mcp-grant` отвечает окну сразу, а разрешение живёт отдельным процессом."""
    with tempfile.TemporaryDirectory(prefix="dm-") as folder:
        code = f"""
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("h", {str(_PATH)!r})
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
h._MCP_DIR = Path({folder!r}) / "s"
h._get_lsblk_meta = lambda d: {{"model": "M", "serial": "SER"}}
h._get_mounts_for_device = lambda d: []
h._invoker_uid_gid = lambda: (os.getuid(), os.getgid())
real = os.geteuid
os.geteuid = lambda: 0
h._mcp_open_server.__globals__["os"].lstat = lambda p, _l=os.lstat: _Root(_l(p))
class _Root:
    def __init__(self, st): self.st_mode, self.st_uid = st.st_mode, 0
import logging
sys.exit(h._cmd_mcp_grant(h.argparse.Namespace(permit_id={PID!r}, device="/dev/sdz",
    serial="SER", ops="selftest", max_risk="R1", minutes=1, backup="none"),
    logging.getLogger("x")))
"""
        import subprocess
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, timeout=10)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["state"] == "granted"
        sock = Path(folder) / "s" / f"{PID}.sock"
        assert json.loads(_ask(sock, b'{"action":"status"}'))["state"] == "granted"
        _ask(sock, b'{"action":"revoke"}')
        end = time.time() + 5
        while sock.exists() and time.time() < end:
            time.sleep(0.05)
        assert not sock.exists()


# -- находки ревью ----------------------------------------------------------

def _scripted(monkeypatch, handler):
    seen = []
    monkeypatch.setattr(H, "_MCP_POLL_S", 0.01)
    monkeypatch.setattr(H, "_mcp_call", lambda a, timeout=60: (seen.append(a[0]), handler(a[0], seen))[1])
    return seen


def test_lost_status_stops_the_job(env, monkeypatch):
    """Опрос не отвечает — задача останавливается, а не остаётся без присмотра."""
    seen = _scripted(monkeypatch, lambda cmd, s: {"ok": True, "pid": 7} if cmd == "badblocks-start"
                     else {"ok": True, "running": False} if "badblocks-stop" in s
                     else {"ok": False, "error": "timeout"})
    b = _broker()
    view = _wait(b, _run(b, "badblocks", dry_run=False)["job_id"])
    assert view["state"] == "failed" and view["result"]["error"] == "status_lost"
    assert "badblocks-stop" in seen


def test_other_session_is_not_our_result(env, monkeypatch):
    _scripted(monkeypatch, lambda cmd, s: {"ok": True, "pid": 7} if cmd == "badblocks-start"
              else {"ok": True, "running": False, "pid": 9, "note": "finished", "exit_code": 0})
    b = _broker()
    view = _wait(b, _run(b, "badblocks", dry_run=False)["job_id"])
    assert view["state"] == "failed" and view["result"]["error"] == "session_replaced"


def test_cancel_retries_and_waits_until_really_stopped(env, monkeypatch):
    def handler(cmd, seen):
        if cmd == "surface-scan-start":
            return {"ok": True, "pid": 7}
        if cmd == "surface-scan-stop":
            return ({"ok": False, "error": "session_busy"} if seen.count(cmd) == 1
                    else {"ok": True, "pid": 7})
        stopping = seen.count("surface-scan-stop") >= 2
        return {"ok": True, "running": not stopping, "pid": 7}
    seen = _scripted(monkeypatch, handler)
    b = _broker()
    job = _run(b, "surface-scan")
    time.sleep(0.05)
    b.handle({"action": "cancel", "job_id": job["job_id"]})
    assert _wait(b, job["job_id"])["state"] == "cancelled"
    assert seen.count("surface-scan-stop") == 2 and seen[-1] == "surface-scan-status"


def test_partly_failed_remap_is_failed(env):
    env["reply"] = {"ok": True, "all_ok": False, "results": []}
    b = _broker()
    job = _run(b, "sector-remap", lba=1000, dry_run=False)
    assert _wait(b, job["job_id"])["state"] == "failed"


def test_expiry_during_checks_starts_nothing(env, monkeypatch):
    b = _broker()

    def slow_plan(*_a):
        b.deadline = H._mcp_now() - 1
        return {"ok": True, "cmd": ["fsck-ext"]}
    monkeypatch.setattr(b, "plan", slow_plan)
    assert _run(b, "fsck-ext", dry_run=False)["error"] == "permit_expired"
    assert _calls(env) == []


def test_disk_swapped_after_checks_is_not_touched(env, monkeypatch):
    def hold(_d):
        env["serial"] = "SWAPPED"
        return os.open(os.devnull, os.O_RDONLY)
    monkeypatch.setattr(H, "_mcp_hold_device", hold)
    b = _broker()
    view = _wait(b, _run(b, "fsck-ext", dry_run=False)["job_id"])
    assert view["state"] == "failed" and view["result"]["error"] == "serial_mismatch"
    assert _calls(env) == []


def test_other_disk_with_same_serial_refused(env):
    """Разделы одного NVMe-контроллера и дисков в USB-доке делят серийный номер."""
    b = _broker(device="/dev/nvme0n1")
    for dev in ("/dev/nvme0n2p1", "/dev/nvme0n2"):
        assert _run(b, "fsck-ext", device=dev, dry_run=False)["error"] == "device_mismatch"
    assert _run(_broker(), "fsck-ext", device="/dev/sdy1")["error"] == "device_mismatch"
    assert b.frame_error({"device": "/dev/nvme0n1p1"}) is None
    assert _calls(env) == []


def test_nvme_reset_refused_when_controller_has_other_disks(env, monkeypatch):
    b = _broker(device="/dev/nvme0n1")
    monkeypatch.setattr(H, "_nvme_namespaces", lambda d: ["/dev/nvme0n1", "/dev/nvme0n2"])
    out = _run(b, "nvme-reset", device="/dev/nvme0n1", dry_run=False)
    assert out["error"] == "controller_shared_with_other_disks"
    monkeypatch.setattr(H, "_nvme_namespaces", lambda d: ["/dev/nvme0n1"])
    job = _run(b, "nvme-reset", device="/dev/nvme0n1", dry_run=False)
    _wait(b, job["job_id"])
    assert _calls(env) == [["nvme-reset", "--device", "/dev/nvme0n1"]]


@pytest.mark.parametrize("op,limit,error", [
    ("sg-reset", "_MCP_MAX_RESETS", "reset_limit_reached"),
    ("sector-remap", "_MCP_MAX_REMAPS", "remap_limit_reached")])
def test_limit_holds_for_requests_planned_together(env, monkeypatch, op, limit, error):
    """Два запроса прошли проверку до того, как первый был учтён."""
    monkeypatch.setattr(H, limit, 1)
    b = _broker()
    plan = {"ok": True, "cmd": [op]}
    _wait(b, b.start(op, "/dev/sdz", plan, False)["job_id"])
    assert b.start(op, "/dev/sdz", plan, False) == {"ok": False, "error": error}
    assert len(_calls(env)) == 1


def test_stop_unknown_status_not_confirmed(env, monkeypatch):
    """running=None («unknown» — state-файл badblocks потерян) не
    подтверждает остановку: брокер обязан считать запись живой."""
    monkeypatch.setattr(H, "_mcp_call", lambda a, timeout=60:
                        {"ok": True, "running": None, "note": "unknown"})
    monkeypatch.setattr(H.time, "sleep", lambda s: None)  # 3600 поллов без ожидания
    state, out = H._McpBroker.stop_background(
        {"op": "badblocks", "plan": {"poll": ["badblocks-status"]}}, 7)
    assert state == "failed"
    assert out["error"] == "still_running"


def test_stop_confirmed_on_running_false(env, monkeypatch):
    monkeypatch.setattr(H, "_mcp_call", lambda a, timeout=60:
                        {"ok": True, "running": False})
    state, out = H._McpBroker.stop_background(
        {"op": "badblocks", "plan": {"poll": ["badblocks-status"]}}, 7)
    assert state == "cancelled"
    assert out["ok"] is True
