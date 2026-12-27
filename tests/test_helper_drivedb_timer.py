"""W4.2: weekly drivedb auto-update — unit files, deb layout, helper commands.

The .deb ships diskmanager-drivedb-update.{service,timer}; the helper exposes
fixed, argument-less commands drivedb-timer-enable/-disable/-status that wrap
`systemctl enable --now` / `disable --now` / `show -p` for that one unit only.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import core.privileged_helper as ph

ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = ROOT / "scripts" / "diskmanager-helper.py"
SPEC = importlib.util.spec_from_file_location("diskmanager_helper_drivedb", HELPER_PATH)
HELPER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(HELPER)

SERVICE = ROOT / "packaging" / "diskmanager-drivedb-update.service"
TIMER = ROOT / "packaging" / "diskmanager-drivedb-update.timer"
BUILD_SH = ROOT / "scripts" / "build.sh"
POSTINST = ROOT / "scripts" / "postinst.sh"
POSTRM = ROOT / "scripts" / "postrm.sh"
PRERM = ROOT / "scripts" / "prerm.sh"
UNIT = "diskmanager-drivedb-update.timer"
PROPS = "LoadState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_drivedb_timer")


def _ok(stdout: str = "", stderr: str = "") -> MagicMock:
    return MagicMock(returncode=0, stdout=stdout, stderr=stderr)


def _run_cmd(func, side_effect):
    """Run a zero-arg helper command with patched subprocess.run.

    Returns (rc, payload, argv_list) — argv_list records every command vector
    the helper tried to execute, so tests can pin the exact allowlist.
    """
    calls: list = []

    def run(*a, **kw):
        calls.append(list(a[0]) if a else kw.get("args"))
        if isinstance(side_effect, BaseException):
            raise side_effect
        if isinstance(side_effect, type) and issubclass(side_effect, BaseException):
            raise side_effect()
        return side_effect(*a, **kw)

    out: list = []
    with patch.object(HELPER.subprocess, "run", side_effect=run):
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = func(_log())
    return rc, json.loads("".join(out)), calls


# ---------------------------------------------------------------- unit files

def test_service_unit_verifies_signature():
    """update-smart-drivedb verifies the download itself — the unit must not
    weaken that with --no-verify/--insecure."""
    text = SERVICE.read_text(encoding="utf-8")
    assert "--no-verify" not in text
    assert "--insecure" not in text
    assert re.search(r"^ExecStart=/usr/sbin/update-smart-drivedb\s*$", text, re.M)
    assert "Type=oneshot" in text
    assert "After=network-online.target" in text
    # oneshot default timeout is infinity — bound it (helper path uses 120s)
    assert "TimeoutStartSec=300" in text
    # hardening that cannot break update-smart-drivedb (it writes
    # /var/lib/smartmontools and needs DNS — so NO ProtectSystem=strict)
    for line in ("PrivateTmp=yes", "ProtectHome=yes", "NoNewPrivileges=yes"):
        assert line in text
    assert "ProtectSystem" not in text


def test_timer_unit_weekly_persistent():
    text = TIMER.read_text(encoding="utf-8")
    assert "OnCalendar=weekly" in text
    assert "Persistent=true" in text
    assert "WantedBy=timers.target" in text


# ------------------------------------------------------------------ packaging

def test_build_stages_systemd_units(tmp_path):
    """build.sh --stage-only must place both units under usr/lib/systemd/system
    and the staged tree must still pass check_deb_layout (run inside build)."""
    out = tmp_path / "dist"
    r = subprocess.run(
        ["bash", str(BUILD_SH), "--stage-only", "--out", str(out)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr or r.stdout
    stage = out / "staging"
    svc = stage / "usr/lib/systemd/system/diskmanager-drivedb-update.service"
    tmr = stage / "usr/lib/systemd/system/diskmanager-drivedb-update.timer"
    assert svc.is_file(), r.stdout
    assert tmr.is_file(), r.stdout
    for f in (svc, tmr):
        assert stat.S_IMODE(f.stat().st_mode) == 0o644

    # prerm must ship so `apt remove` stops the timer before unit removal.
    prerm = stage / "DEBIAN/prerm"
    assert prerm.is_file()
    assert stat.S_IMODE(prerm.stat().st_mode) == 0o755


def test_control_depends_cover_signature_verification(tmp_path):
    """update-smart-drivedb verifies signatures: it needs gpg plus a
    downloader — smartmontools only Suggests those, so we must depend."""
    out = tmp_path / "dist"
    r = subprocess.run(
        ["bash", str(BUILD_SH), "--stage-only", "--out", str(out)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr or r.stdout
    control = (out / "staging" / "DEBIAN" / "control").read_text()
    depends = next(l for l in control.splitlines() if l.startswith("Depends:"))
    assert "gpg" in depends
    assert "curl | wget" in depends


def _maintainer_env(tmp_path: Path, marker: Path | None = None,
                    enabled_marker: Path | None = None):
    """Stub-bin environment: every external tool logs `tool $*` and exits 0;
    `systemctl is-enabled` prints $STUB_IS_ENABLED (default "enabled").

    marker/enabled_marker: paths the scripts treat as the admin's disable
    marker / the package's was-enabled marker via DISKMANAGER_TEST overrides.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    systemctl = bindir / "systemctl"
    systemctl.write_text(
        "#!/bin/sh\n"
        f'echo "systemctl $*" >> "{log}"\n'
        'if [ "$1" = "is-enabled" ]; then'
        ' printf "%s\\n" "${STUB_IS_ENABLED:-enabled}"; fi\n'
        "exit 0\n")
    systemctl.chmod(0o755)
    for tool in ("udevadm", "getent", "groupadd", "python3", "setfacl"):
        stub = bindir / tool
        stub.write_text("#!/bin/sh\n" f'echo "{tool} $*" >> "{log}"\nexit 0\n')
        stub.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env["DISKMANAGER_TEST"] = "1"
    env["DISKMANAGER_DEV_DIR"] = str(tmp_path / "dev")  # keep postrm off /dev
    (tmp_path / "dev").mkdir()
    env["DRIVEDB_DISABLED_MARKER"] = str(marker or (tmp_path / "disabled-marker"))
    env["DRIVEDB_ENABLED_MARKER"] = str(
        enabled_marker or (tmp_path / "was-enabled"))
    return env, log


def _run_maintainer(script: Path, args: tuple, env) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(script), *args],
                          env=env, capture_output=True, text=True)


def test_marker_paths_consistent_across_scripts_and_helper():
    """The marker paths exist in 3 places (helper, postinst, postrm) —
    pin them to a single value."""
    disabled = "/var/lib/diskmanager/timer-disabled-by-user"
    was_enabled = "/var/lib/diskmanager/timer-was-enabled"
    assert str(HELPER.DRIVEDB_DISABLED_MARKER) == disabled
    assert str(HELPER.DRIVEDB_ENABLED_MARKER) == was_enabled
    for script in (POSTINST, POSTRM):
        text = script.read_text()
        # scripts may build the path from a dir var — pin both the base
        # dir literal and the marker filenames
        assert "/var/lib/diskmanager" in text, script.name
        assert "timer-disabled-by-user" in text, script.name
        assert "timer-was-enabled" in text, script.name


def test_timer_lock_lives_outside_purgeable_state_dir():
    """The toggle lock MUST NOT live under /var/lib/diskmanager: postrm
    purge deletes files there — a lock path unlinked while a helper
    holds it leaves the process on a dead inode, and after reinstall a
    new helper would lock a NEW inode (two files, broken serialization).
    /run is recreated per boot and flock on tmpfs lives for the uptime —
    exactly the needed lifetime.  It also must have its OWN directory —
    /run/diskmanager belongs to the recovery code, which holds it 0700;
    our mkdir+chmod 0755 would weaken that and expose session files."""
    lock = HELPER.DRIVEDB_TIMER_LOCK
    assert str(lock) == "/run/diskmanager-timer/drivedb-timer.lock"
    assert not str(lock).startswith("/var/lib/diskmanager")
    assert lock.parent != HELPER._RECOVERY_DIR
    # The transitional second lock targets the path old builds used.
    assert str(HELPER.DRIVEDB_TIMER_LOCK_LEGACY) == \
        "/var/lib/diskmanager/drivedb-timer.lock"


def test_postinst_fresh_install_enables_timer(tmp_path):
    """Fresh install (configure, $2 empty/absent): enable+start the timer
    and stamp the was-enabled marker (is-enabled reports enabled)."""
    env, log = _maintainer_env(tmp_path)
    for args in (("configure",), ("configure", "")):
        log.write_text("")
        r = _run_maintainer(POSTINST, args, env)
        assert r.returncode == 0, r.stderr
        assert f"systemctl enable --now {UNIT}" in log.read_text()
        assert Path(env["DRIVEDB_ENABLED_MARKER"]).exists()
        Path(env["DRIVEDB_ENABLED_MARKER"]).unlink()


def test_postinst_empty_version_with_marker_is_not_fresh(tmp_path):
    """dpkg may pass an empty $2 on reinstall-after-remove: a surviving
    marker proves a previous package life, so this is NOT a fresh
    install — `enable` must NOT run and the admin's disable is honored."""
    marker = Path(tmp_path / "disabled-marker")
    marker.write_text("disabled via diskmanager settings toggle\n")
    env, log = _maintainer_env(tmp_path, marker=marker)
    env["STUB_IS_ENABLED"] = "disabled"
    r = _run_maintainer(POSTINST, ("configure", ""), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert f"systemctl enable --now {UNIT}" not in calls
    assert marker.exists()


def test_postinst_empty_version_with_was_enabled_marker(tmp_path):
    """The was-enabled marker likewise vetoes the fresh-install branch:
    empty $2 + was-enabled + disabled unit = manual `systemctl disable`
    by the admin -> do NOT re-enable."""
    was_enabled = Path(tmp_path / "was-enabled")
    was_enabled.write_text("1")
    env, log = _maintainer_env(tmp_path, enabled_marker=was_enabled)
    env["STUB_IS_ENABLED"] = "disabled"
    r = _run_maintainer(POSTINST, ("configure", ""), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl enable --now {UNIT}" not in log.read_text()


def test_postinst_upgrade_enabled_unit_restarted(tmp_path):
    """Upgrade, timer still enabled (is-enabled=enabled): just `start` —
    no need for enable --now — and the marker dir state is recorded."""
    env, log = _maintainer_env(tmp_path)
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert "systemctl daemon-reload" in calls  # daemon-reload on every upgrade
    assert f"systemctl start {UNIT}" in calls
    assert Path(env["DRIVEDB_ENABLED_MARKER"]).exists()


def test_postinst_enabled_unit_clears_stale_marker(tmp_path):
    """marker present BUT unit still enabled (remove->reinstall keeps the
    wants symlink): the marker is stale — delete it and start the timer;
    it must not keep the timer off until reboot.  Holds whether dpkg
    passes the old version or an empty $2."""
    marker = Path(tmp_path / "disabled-marker")
    env, log = _maintainer_env(tmp_path, marker=marker)
    env["STUB_IS_ENABLED"] = "enabled"
    for args in (("configure", "1.0.0"), ("configure", "")):
        marker.write_text("stale")
        log.write_text("")
        r = _run_maintainer(POSTINST, args, env)
        assert r.returncode == 0, r.stderr
        calls = log.read_text()
        assert f"systemctl start {UNIT}" in calls
        assert f"systemctl enable --now {UNIT}" not in calls
        assert not marker.exists()


def test_postinst_enabled_runtime_keeps_markers(tmp_path):
    """is-enabled=enabled-runtime is a `systemctl enable --runtime` that
    evaporates on reboot — neither marker may be touched: was-enabled
    records a PERSISTENT enable (not stamped), and the admin's
    disabled-marker must NOT be cleared (dropping it would become a
    permanent re-enable after the next reboot)."""
    marker = Path(tmp_path / "disabled-marker")
    marker.write_text("stale")
    env, log = _maintainer_env(tmp_path, marker=marker)
    env["STUB_IS_ENABLED"] = "enabled-runtime"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert f"systemctl start {UNIT}" in calls  # the timer still (re)starts
    assert marker.exists()  # opt-out survives a transient runtime enable
    assert not Path(env["DRIVEDB_ENABLED_MARKER"]).exists()


def test_postinst_runtime_enable_lifecycle_keeps_optout(tmp_path):
    """Full lifecycle: helper-disable (marker) -> admin `enable --runtime`
    -> configure -> reboot (runtime enable gone) -> configure: the timer
    must stay OFF — the marker outliving the reboot is what protects it."""
    marker = Path(tmp_path / "disabled-marker")
    marker.write_text("disabled via diskmanager settings toggle\n")
    env, log = _maintainer_env(tmp_path, marker=marker)

    env["STUB_IS_ENABLED"] = "enabled-runtime"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl start {UNIT}" in log.read_text()
    assert marker.exists()

    # reboot: --runtime enable evaporates, is-enabled reads "disabled"
    env["STUB_IS_ENABLED"] = "disabled"
    log.write_text("")
    r = _run_maintainer(POSTINST, ("configure", "1.0.1"), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl enable --now {UNIT}" not in log.read_text()
    assert marker.exists()


def test_postinst_upgrade_never_enabled_unit_enables(tmp_path):
    """Upgrade from a pre-timer release: unit exists but was never enabled
    (is-enabled=disabled, NO was-enabled marker) -> enable --now.
    The was-enabled marker is written only if is-enabled actually reports
    enabled afterwards — here the stub stays 'disabled', so no marker."""
    env, log = _maintainer_env(tmp_path)
    env["STUB_IS_ENABLED"] = "disabled"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl enable --now {UNIT}" in log.read_text()
    assert not Path(env["DRIVEDB_ENABLED_MARKER"]).exists()


def test_postinst_upgrade_manual_disable_respected(tmp_path):
    """Admin ran `systemctl disable` himself: is-enabled=disabled AND our
    was-enabled marker says the package had it on -> do NOT re-enable."""
    was_enabled = Path(tmp_path / "was-enabled")
    was_enabled.write_text("1")
    env, log = _maintainer_env(tmp_path, enabled_marker=was_enabled)
    env["STUB_IS_ENABLED"] = "disabled"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert f"systemctl enable --now {UNIT}" not in calls
    assert "systemctl daemon-reload" in calls


def test_postinst_upgrade_masked_unit_left_alone(tmp_path):
    env, log = _maintainer_env(tmp_path)
    env["STUB_IS_ENABLED"] = "masked"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl enable --now {UNIT}" not in log.read_text()


def test_postinst_marker_preserves_admin_disable(tmp_path):
    """Admin disabled the timer via Settings (helper wrote the marker) and
    the unit really is disabled: upgrade/reinstall must NOT re-enable."""
    marker = Path(tmp_path / "disabled-marker")
    marker.write_text("disabled via diskmanager settings toggle\n")
    env, log = _maintainer_env(tmp_path, marker=marker)
    env["STUB_IS_ENABLED"] = "disabled"
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert f"systemctl enable --now {UNIT}" not in calls
    assert "systemctl daemon-reload" in calls  # reload still happens


def test_postinst_reconfigure_never_enables(tmp_path):
    """dpkg-reconfigure must not flip timer state either way."""
    env, log = _maintainer_env(tmp_path)
    r = _run_maintainer(POSTINST, ("reconfigure",), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl enable --now {UNIT}" not in log.read_text()


def test_prerm_stops_timer_on_remove(tmp_path):
    """prerm remove: `stop` (not `disable`!) before dpkg deletes the units —
    disable would fake an admin choice; the symlink cleanup is postrm's."""
    env, log = _maintainer_env(tmp_path)
    r = _run_maintainer(PRERM, ("remove",), env)
    assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert f"systemctl stop {UNIT}" in calls
    assert "disable" not in calls


def test_prerm_upgrade_and_deconfigure_keep_timer(tmp_path):
    """prerm upgrade/deconfigure: unit files stay — nothing must happen."""
    env, log = _maintainer_env(tmp_path)
    for args in (("upgrade", "2.0.0"), ("deconfigure",)):
        log.write_text("")
        r = _run_maintainer(PRERM, args, env)
        assert r.returncode == 0, r.stderr
        calls = log.read_text()
        assert "disable" not in calls
        assert "stop" not in calls


def test_postrm_remove_keeps_wants_symlink(tmp_path):
    """The wants-symlink must survive `remove`: postinst needs is-enabled to
    read 'enabled' so a reinstall can re-enable the timer."""
    wants = tmp_path / "timers.target.wants" / UNIT
    wants.parent.mkdir(parents=True)
    wants.touch()
    env, log = _maintainer_env(tmp_path)
    env["DRIVEDB_WANTS_LINK"] = str(wants)
    r = _run_maintainer(POSTRM, ("remove",), env)
    assert r.returncode == 0, r.stderr
    assert wants.exists()
    assert "systemctl daemon-reload" in log.read_text()


def test_postrm_disappear_cleans_wants_symlink(tmp_path):
    """On `disappear` (replaced by another package) a purge may never
    follow — the dangling symlink must be removed there too, but only
    when the replacement does NOT ship the same unit file."""
    wants = tmp_path / "timers.target.wants" / UNIT
    wants.parent.mkdir(parents=True)
    wants.touch()
    env, log = _maintainer_env(tmp_path)
    env["DRIVEDB_WANTS_LINK"] = str(wants)
    # pin to a path that cannot exist even if the deb is installed locally
    env["DRIVEDB_UNIT_PATH"] = str(tmp_path / "no-such-unit" / UNIT)
    r = _run_maintainer(POSTRM, ("disappear",), env)
    assert r.returncode == 0, r.stderr
    assert not wants.exists()


def test_postrm_disappear_keeps_symlink_when_unit_shipped(tmp_path):
    """A replacement package may ship the same unit — then the wants
    symlink belongs to the successor and must survive `disappear`."""
    wants = tmp_path / "timers.target.wants" / UNIT
    wants.parent.mkdir(parents=True)
    wants.touch()
    unit = tmp_path / "systemd" / UNIT
    unit.parent.mkdir(parents=True)
    unit.touch()
    env, log = _maintainer_env(tmp_path)
    env["DRIVEDB_WANTS_LINK"] = str(wants)
    env["DRIVEDB_UNIT_PATH"] = str(unit)
    r = _run_maintainer(POSTRM, ("disappear",), env)
    assert r.returncode == 0, r.stderr
    assert wants.exists()


def test_postrm_purge_drops_markers_and_symlink(tmp_path):
    """Purge == clean slate: both markers, the LEGACY toggle lock path
    (the live lock moved to /run — helpers from earlier builds created
    it under the state dir) and the wants-symlink must go."""
    marker = Path(tmp_path / "disabled-marker")
    marker.write_text("disabled via diskmanager settings toggle\n")
    was_enabled = Path(tmp_path / "was-enabled")
    was_enabled.write_text("1")
    lock = Path(tmp_path / "drivedb-timer.lock")  # legacy in-state-dir path
    lock.touch()
    wants = tmp_path / "wants" / UNIT
    wants.parent.mkdir(parents=True)
    wants.touch()
    env, log = _maintainer_env(tmp_path, marker=marker,
                               enabled_marker=was_enabled)
    env["DRIVEDB_WANTS_LINK"] = str(wants)
    r = _run_maintainer(POSTRM, ("purge",), env)
    assert r.returncode == 0, r.stderr
    assert not marker.exists()
    assert not was_enabled.exists()
    assert not lock.exists()
    assert not wants.exists()


def test_remove_reinstall_chain_reenables_timer(tmp_path):
    """Full dpkg cycle: prerm stop -> postrm remove keeps symlink ->
    postinst configure <old-ver> restarts the timer (is-enabled=enabled)."""
    wants = tmp_path / "wants" / UNIT
    wants.parent.mkdir(parents=True)
    wants.touch()
    was_enabled = Path(tmp_path / "was-enabled")
    was_enabled.write_text("1")
    env, log = _maintainer_env(tmp_path, enabled_marker=was_enabled)
    env["DRIVEDB_WANTS_LINK"] = str(wants)
    env["STUB_IS_ENABLED"] = "enabled"

    assert _run_maintainer(PRERM, ("remove",), env).returncode == 0
    assert f"systemctl stop {UNIT}" in log.read_text()
    assert _run_maintainer(POSTRM, ("remove",), env).returncode == 0
    assert wants.exists()  # symlink survives remove -> is-enabled=enabled
    log.write_text("")
    r = _run_maintainer(POSTINST, ("configure", "1.0.0"), env)
    assert r.returncode == 0, r.stderr
    assert f"systemctl start {UNIT}" in log.read_text()


def test_units_pass_systemd_analyze_verify(tmp_path):
    """If systemd-analyze is available, the shipped units must verify."""
    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze not available")
    r = subprocess.run(
        ["systemd-analyze", "verify", str(SERVICE), str(TIMER)],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout


# --------------------------------------------------------------------- helper

def _patch_markers(tmp_path: Path):
    """Point both marker constants and both toggle locks at tmp paths."""
    return patch.multiple(
        HELPER,
        DRIVEDB_DISABLED_MARKER=tmp_path / "state" / "timer-disabled-by-user",
        DRIVEDB_ENABLED_MARKER=tmp_path / "state" / "timer-was-enabled",
        DRIVEDB_TIMER_LOCK=tmp_path / "state" / "drivedb-timer.lock",
        DRIVEDB_TIMER_LOCK_LEGACY=tmp_path / "state" / "drivedb-timer-legacy.lock",
    )


def test_enable_runs_fixed_systemctl(tmp_path):
    with _patch_markers(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload["ok"] is True
    assert calls == [["systemctl", "enable", "--now", UNIT]]


def test_disable_runs_fixed_systemctl(tmp_path):
    with _patch_markers(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_drivedb_timer_disable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload["ok"] is True
    assert calls == [["systemctl", "disable", "--now", UNIT]]


def test_disable_writes_admin_marker(tmp_path):
    """drivedb-timer-disable leaves a marker file — postinst consults it to
    avoid re-enabling the timer on upgrade/reinstall."""
    marker = tmp_path / "state" / "timer-disabled-by-user"
    with _patch_markers(tmp_path):
        old_umask = os.umask(0o022)  # pin umask: mode check must be umask-free
        try:
            rc, payload, _ = _run_cmd(
                HELPER._cmd_drivedb_timer_disable, lambda *a, **k: _ok())
        finally:
            os.umask(old_umask)
    assert rc == 0 and payload["ok"] is True
    assert payload["marker_ok"] is True
    assert marker.is_file()
    assert stat.S_IMODE(marker.parent.stat().st_mode) == 0o755


def test_enable_swaps_markers(tmp_path):
    """enable removes the disabled-marker AND stamps was-enabled — else a
    UI-enable followed by a manual `systemctl disable` would be
    re-enabled on upgrade (was-enabled absent -> treated as never on)."""
    disabled = tmp_path / "state" / "timer-disabled-by-user"
    was_enabled = tmp_path / "state" / "timer-was-enabled"
    disabled.parent.mkdir(parents=True)
    disabled.write_text("x")
    with _patch_markers(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert payload["marker_ok"] is True
    assert not disabled.exists()
    assert was_enabled.is_file()


def test_disable_marker_write_failure_reported_not_failed(tmp_path):
    """Marker is best-effort: an unwritable path must not fail the disable,
    but the payload must surface it as marker_ok=False + marker_error."""
    with patch.object(HELPER, "DRIVEDB_DISABLED_MARKER",
                      Path("/proc/1/no-such-dir/marker")), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                         tmp_path / "state" / "drivedb-timer.lock"):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_disable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload["ok"] is True
    assert payload["marker_ok"] is False
    assert payload["marker_error"]


def test_enable_marker_unlink_failure_reported(tmp_path):
    # /proc/version is a file -> unlink hits ENOTDIR (an OSError that
    # missing_ok=True does NOT swallow).  The enabled marker is patched
    # to tmp as well — enable writes it FIRST now, so without the patch
    # the test would scribble into the real /var/lib/diskmanager.
    with patch.object(HELPER, "DRIVEDB_DISABLED_MARKER",
                      Path("/proc/version/marker")), \
            patch.object(HELPER, "DRIVEDB_ENABLED_MARKER",
                         tmp_path / "state" / "timer-was-enabled"), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                         tmp_path / "state" / "drivedb-timer.lock"):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload["ok"] is True
    assert payload["marker_ok"] is False


def test_enable_was_enabled_write_failure_keeps_disabled_marker(tmp_path):
    """Ordering matters: was-enabled is written BEFORE the disabled-marker
    is unlinked.  If the write fails, the disabled-marker must SURVIVE —
    both markers -> postinst takes the disabled branch (safe error).
    Unlinking first could leave no markers = 'never enabled' = postinst
    re-enables the timer the admin just turned off."""
    disabled = tmp_path / "state" / "timer-disabled-by-user"
    disabled.parent.mkdir(parents=True)
    disabled.write_text("x")
    with patch.object(HELPER, "DRIVEDB_DISABLED_MARKER", disabled), \
            patch.object(HELPER, "DRIVEDB_ENABLED_MARKER",
                         Path("/proc/version/marker")), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                         tmp_path / "state" / "drivedb-timer.lock"):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload["ok"] is True
    assert payload["marker_ok"] is False
    assert payload["marker_error"]
    assert disabled.is_file()  # NOT unlinked after the failed write


def test_disable_swaps_markers(tmp_path):
    """disable writes the disabled-marker and then drops was-enabled, in
    THAT order — a failure mid-way leaves both markers, and postinst
    checks the disabled-marker first (safe error)."""
    disabled = tmp_path / "state" / "timer-disabled-by-user"
    was_enabled = tmp_path / "state" / "timer-was-enabled"
    was_enabled.parent.mkdir(parents=True)
    was_enabled.write_text("1")
    with _patch_markers(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_disable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert payload["marker_ok"] is True
    assert disabled.is_file()
    assert not was_enabled.exists()


def test_enable_does_not_chmod_existing_state_dir(tmp_path):
    """An existing state dir keeps its mode — enable must not reset an
    admin-tightened 0700 to 0755 (unlike `install -d`, which would)."""
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o700)
    with _patch_markers(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0 and payload["marker_ok"] is True
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert (state / "timer-was-enabled").is_file()


def test_enable_state_dir_0755_under_umask_077(tmp_path):
    """mkdir's mode is filtered by umask — under umask 077 the freshly
    created state dir must still end up 0755 (explicit chmod follows)."""
    with _patch_markers(tmp_path):
        old_umask = os.umask(0o077)
        try:
            rc, payload, _ = _run_cmd(
                HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
        finally:
            os.umask(old_umask)
    assert rc == 0 and payload["marker_ok"] is True
    state = tmp_path / "state"
    assert stat.S_IMODE(state.stat().st_mode) == 0o755


def test_enable_is_idempotent(tmp_path):
    """Re-running enable (user toggles twice) must keep succeeding: the
    second unlink of the absent disabled-marker is a no-op (missing_ok)
    and the markers converge to the same end state."""
    with _patch_markers(tmp_path):
        for _ in range(2):
            rc, payload, _ = _run_cmd(
                HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
            assert rc == 0 and payload["marker_ok"] is True
    assert (tmp_path / "state" / "timer-was-enabled").is_file()
    assert not (tmp_path / "state" / "timer-disabled-by-user").exists()


def test_toggle_flock_brackets_systemctl_and_markers(tmp_path):
    """Two racing toggles could interleave marker writes into 'no markers'
    (= postinst re-enables on upgrade).  The shared flock must therefore
    bracket the WHOLE op: LOCK_EX before systemctl, LOCK_UN only after
    the marker update — same file for enable and disable."""
    real_flock = fcntl.flock  # capture pre-patch — the spy would recurse
    for func in (HELPER._cmd_drivedb_timer_enable,
                 HELPER._cmd_drivedb_timer_disable):
        events: list = []

        def flock_spy(fd, op):
            if op & fcntl.LOCK_EX:      # acquired as LOCK_EX|LOCK_NB
                events.append("LOCK_EX")
            elif op == fcntl.LOCK_UN:
                events.append("LOCK_UN")
            return real_flock(fd, op)

        def run(*a, **k):
            events.append("systemctl")
            return _ok()

        with _patch_markers(tmp_path), \
                patch.object(HELPER.fcntl, "flock", side_effect=flock_spy), \
                patch.object(HELPER.subprocess, "run", side_effect=run):
            with patch("sys.stdout"):
                rc = func(_log())
        assert rc == 0
        assert events == ["LOCK_EX", "systemctl", "LOCK_UN"]
        assert (tmp_path / "state" / "drivedb-timer.lock").is_file()


def test_toggle_reports_busy_when_lock_held(tmp_path):
    """A racing toggle must NOT wait on the flock: the client kills the
    helper on a ~120s deadline and could leave it dead BETWEEN systemctl
    and the marker write.  LOCK_EX|LOCK_NB fails fast as error='busy'
    before any systemctl call; after release the retry works."""
    lock_path = tmp_path / "state" / "drivedb-timer.lock"
    lock_path.parent.mkdir(parents=True)
    held_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with _patch_markers(tmp_path):
            rc, payload, calls = _run_cmd(
                HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error"] == "busy"
        assert calls == []  # failed fast BEFORE systemctl — no half-toggle
        assert not (tmp_path / "state" / "timer-was-enabled").exists()
    finally:
        fcntl.flock(held_fd, fcntl.LOCK_UN)
        os.close(held_fd)

    with _patch_markers(tmp_path):  # free lock — works as before
        rc, payload, calls = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert calls == [["systemctl", "enable", "--now", UNIT]]
    assert (tmp_path / "state" / "timer-was-enabled").is_file()
    assert not (tmp_path / "state" / "timer-disabled-by-user").exists()


def test_lock_dir_creation_never_touches_recovery_dir(tmp_path):
    """The lock has its OWN dir (/run/diskmanager-timer), deliberately not
    _RECOVERY_DIR: _ensure_drivedb_state_dir chmods the parent 0755 and
    applying that to the 0700 recovery dir would expose session files."""
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    recovery.chmod(0o700)
    chmod_calls: list = []
    real_chmod = os.chmod

    def chmod_spy(path, mode):
        chmod_calls.append(Path(path))
        return real_chmod(path, mode)

    with patch.object(HELPER, "_RECOVERY_DIR", recovery), \
            _patch_markers(tmp_path), \
            patch.object(HELPER.os, "chmod", side_effect=chmod_spy):
        rc, _, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert recovery not in chmod_calls
    assert stat.S_IMODE(recovery.stat().st_mode) == 0o700


def test_toggle_reports_busy_when_legacy_lock_held(tmp_path):
    """A helper from an older build still locks the /var/lib path — while
    it is held, a new toggle must fail fast as 'busy' (same rule as the
    main lock) before any systemctl call."""
    legacy = tmp_path / "state" / "drivedb-timer-legacy.lock"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    held_fd = os.open(legacy, os.O_RDWR)
    fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with _patch_markers(tmp_path):
            rc, payload, calls = _run_cmd(
                HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    finally:
        fcntl.flock(held_fd, fcntl.LOCK_UN)
        os.close(held_fd)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error"] == "busy"
    assert calls == []


def test_toggle_works_without_legacy_lock_file(tmp_path):
    """No legacy file at all (the old lock path was never created) — the
    toggle proceeds on the /run lock alone."""
    with _patch_markers(tmp_path):
        assert not HELPER.DRIVEDB_TIMER_LOCK_LEGACY.exists()
        rc, payload, calls = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    assert calls == [["systemctl", "enable", "--now", UNIT]]
    assert (tmp_path / "state" / "timer-was-enabled").is_file()


def test_locks_acquired_legacy_first_fixed_order(tmp_path):
    """Both locks are taken in a FIXED order — legacy first, then the
    /run lock — so a still-running old-package helper is always seen and
    no cross-order interleave can exist between transition-era helpers."""
    legacy = tmp_path / "state" / "drivedb-timer-legacy.lock"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    opens: list = []
    real_open = os.open

    def open_spy(path, flags, mode=0o777):
        opens.append(str(path))
        return real_open(path, flags, mode)

    with _patch_markers(tmp_path), \
            patch.object(HELPER.os, "open", side_effect=open_spy):
        rc, _, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 0
    timer_opens = [p for p in opens if "drivedb-timer" in p]
    assert timer_opens == [
        str(legacy),                                   # legacy FIRST
        str(tmp_path / "state" / "drivedb-timer.lock"),
    ]


def test_lock_failure_releases_legacy_lock(tmp_path):
    """If the main lock fails AFTER the legacy one was taken, the legacy
    fd must be released — otherwise every later toggle would read a
    permanently busy legacy lock."""
    legacy = tmp_path / "state" / "drivedb-timer-legacy.lock"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    with _patch_markers(tmp_path), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                         Path("/proc/1/no-such-dir/drivedb-timer.lock")):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 1
    assert payload["error"] == "lock_failed"
    # Would raise BlockingIOError if the helper had leaked the flock.
    probe = os.open(legacy, os.O_RDWR)
    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.close(probe)


def test_toggle_lock_open_failure_reported(tmp_path):
    """An unopenable lock file (e.g. read-only state dir) fails clean with
    lock_failed — running unlocked would reintroduce the interleave."""
    with patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                      Path("/proc/1/no-such-dir/drivedb-timer.lock")), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK_LEGACY",
                         tmp_path / "state" / "drivedb-timer-legacy.lock"):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable, lambda *a, **k: _ok())
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error"] == "lock_failed"


def test_failed_disable_writes_no_marker(tmp_path):
    marker = tmp_path / "marker"
    with patch.object(HELPER, "DRIVEDB_DISABLED_MARKER", marker), \
            patch.object(HELPER, "DRIVEDB_TIMER_LOCK",
                         tmp_path / "state" / "drivedb-timer.lock"):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_disable,
            lambda *a, **k: MagicMock(returncode=1, stdout="", stderr="denied"))
    assert rc == 1 and payload["ok"] is False
    assert payload["marker_ok"] is None  # marker never attempted
    assert not marker.exists()


def test_status_runs_show_and_parses_properties():
    """Real `systemctl show` output for an enabled timer that already fired."""
    stdout = (
        "LoadState=loaded\n"
        "UnitFileState=enabled\n"
        "LastTriggerUSec=Mon 2025-01-13 10:15:00 UTC\n"
        "NextElapseUSecRealtime=Mon 2025-01-20 03:00:00 UTC\n"
    )
    rc, payload, calls = _run_cmd(
        HELPER._cmd_drivedb_timer_status, lambda *a, **k: _ok(stdout=stdout))
    assert rc == 0
    assert payload["ok"] is True
    # Таймеры экспонируют NextElapseUSecRealtime, не NextElapseUSec.
    assert calls == [["systemctl", "show", "-p", PROPS, UNIT]]
    assert payload["last_trigger"] == "Mon 2025-01-13 10:15:00 UTC"
    assert payload["next_elapse"] == "Mon 2025-01-20 03:00:00 UTC"
    assert payload["installed"] is True
    assert payload["enabled"] is True


def test_status_before_first_trigger():
    """Timer installed but never fired: systemd answers n/a → empty fields,
    and that is NOT an error."""
    stdout = (
        "LoadState=loaded\n"
        "UnitFileState=enabled\n"
        "LastTriggerUSec=n/a\n"
        "NextElapseUSecRealtime=Mon 2025-01-20 03:00:00 UTC\n"
    )
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status, lambda *a, **k: _ok(stdout=stdout))
    assert rc == 0
    assert payload["ok"] is True
    assert payload["last_trigger"] == ""
    assert payload["next_elapse"] == "Mon 2025-01-20 03:00:00 UTC"


def test_status_unit_not_installed():
    """`systemctl show` answers rc=0 with LoadState=not-found for a missing
    unit — without installed/enabled flags the caller could not tell."""
    stdout = (
        "LoadState=not-found\n"
        "UnitFileState=\n"
        "LastTriggerUSec=\n"
        "NextElapseUSecRealtime=\n"
    )
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status, lambda *a, **k: _ok(stdout=stdout))
    assert rc == 0
    assert payload["ok"] is True
    assert payload["installed"] is False
    assert payload["enabled"] is False
    assert payload["last_trigger"] == ""
    assert payload["next_elapse"] == ""


def test_status_timer_disabled():
    stdout = (
        "LoadState=loaded\n"
        "UnitFileState=disabled\n"
        "LastTriggerUSec=Mon 2025-01-13 10:15:00 UTC\n"
        "NextElapseUSecRealtime=n/a\n"
    )
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status, lambda *a, **k: _ok(stdout=stdout))
    assert rc == 0
    assert payload["installed"] is True
    assert payload["enabled"] is False
    assert payload["next_elapse"] == ""


def test_status_nonzero_rc_installed_is_none():
    """rc!=0 or empty LoadState = unknown state: installed/enabled must be
    None (not a confident False) and ok must be false."""
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status,
        lambda *a, **k: MagicMock(returncode=1, stdout="", stderr="dbus error"))
    assert rc == 1
    assert payload["ok"] is False
    assert payload["installed"] is None
    assert payload["enabled"] is None


def test_status_empty_loadstate_installed_is_none():
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status,
        lambda *a, **k: _ok(stdout="LoadState=\nUnitFileState=\n"))
    assert payload["ok"] is False
    assert payload["installed"] is None


def test_status_not_found_even_on_nonzero_rc():
    """rc!=0 BUT systemd still printed LoadState=not-found — the unit
    definitively does not exist: installed=False (not None)."""
    rc, payload, _ = _run_cmd(
        HELPER._cmd_drivedb_timer_status,
        lambda *a, **k: MagicMock(
            returncode=1, stdout="LoadState=not-found\nUnitFileState=\n",
            stderr="Failed to show"))
    assert payload["ok"] is False  # rc!=0 is still a failed query
    assert payload["installed"] is False
    assert payload["enabled"] is False


def test_status_nonzero_rc_with_loadstate_is_unknown_not_installed():
    """rc!=0 WITH a plausible LoadState=loaded is still a failed query —
    installed/enabled must be None (unknown), not a confident True,
    in both copies of the parser (helper + client)."""
    stdout = "LoadState=loaded\nUnitFileState=enabled\n"
    for parser in (HELPER._drivedb_timer_props, ph._parse_drivedb_show):
        out = parser(stdout, False)
        assert out["installed"] is None
        assert out["enabled"] is None


def test_status_error_branches_carry_status_keys():
    """Consumers index installed/enabled/last_trigger/next_elapse —
    error payloads must carry them (empty), no KeyError."""
    for side in (FileNotFoundError,
                 subprocess.TimeoutExpired(["systemctl"], 30)):
        rc, payload, _ = _run_cmd(HELPER._cmd_drivedb_timer_status, side)
        assert payload["ok"] is False
        for key in ("installed", "enabled", "last_trigger", "next_elapse",
                    "load_state", "unit_file_state"):
            assert key in payload, key


def test_enable_failure_propagates(tmp_path):
    with _patch_markers(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_drivedb_timer_enable,
            lambda *a, **k: MagicMock(returncode=1, stdout="", stderr="denied"))
    assert rc == 1
    assert payload["ok"] is False
    assert payload["stderr"] == "denied"


def test_systemctl_missing_reports_clean_error(tmp_path):
    with _patch_markers(tmp_path):
        for func in (HELPER._cmd_drivedb_timer_enable,
                     HELPER._cmd_drivedb_timer_disable,
                     HELPER._cmd_drivedb_timer_status):
            rc, payload, _ = _run_cmd(func, FileNotFoundError)
            assert rc == 2
            assert payload["error"] == "systemctl_not_found"


def test_commands_are_argumentless():
    """Subcommands take no arguments — argparse must reject any extras."""
    for cmd in ("drivedb-timer-enable", "drivedb-timer-disable",
                "drivedb-timer-status"):
        with patch.object(sys, "argv", ["diskmanager-helper", cmd, "bogus"]):
            try:
                HELPER.main()
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError(f"{cmd} accepted an extra argument")


def test_cli_dispatch():
    for cmd, func_name in (
        ("drivedb-timer-enable", "_cmd_drivedb_timer_enable"),
        ("drivedb-timer-disable", "_cmd_drivedb_timer_disable"),
        ("drivedb-timer-status", "_cmd_drivedb_timer_status"),
    ):
        with patch.object(sys, "argv", ["diskmanager-helper", cmd]), \
                patch.object(HELPER, func_name, return_value=0) as mocked:
            assert HELPER.main() == 0
            mocked.assert_called_once()


# ------------------------------------------------------- client-side wrappers


def _pkexec_env(helper_exists: bool = True):
    """Patch pkexec/systemctl presence + helper path resolution."""
    helper = str(HELPER_PATH) if helper_exists else "/nonexistent/helper"
    return (
        patch.object(ph.shutil, "which", return_value="/usr/bin/pkexec"),
        patch.object(ph, "_resolve_helper_path", return_value=Path(helper)),
    )


def test_enable_via_helper_builds_pkexec_argv():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout='{"ok": true}', stderr="")

    p_which, p_resolve = _pkexec_env()
    with p_which, p_resolve, \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_enable_via_helper()
    assert res["ok"] is True
    assert calls == [["pkexec", str(HELPER_PATH), "drivedb-timer-enable"]]


def test_disable_via_helper_builds_pkexec_argv():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout='{"ok": true}', stderr="")

    p_which, p_resolve = _pkexec_env()
    with p_which, p_resolve, \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_disable_via_helper()
    assert res["ok"] is True
    assert calls == [["pkexec", str(HELPER_PATH), "drivedb-timer-disable"]]


def test_status_via_helper_reads_systemctl_directly():
    """Status is a read-only query — must NOT go through pkexec: the polkit
    action is auth_admin and would pop a password dialog on every Settings
    open. Precedent: components._timer_active also runs systemctl directly."""
    calls = []
    stdout = (
        "LoadState=loaded\n"
        "UnitFileState=enabled\n"
        "LastTriggerUSec=Mon 2025-01-13 10:15:00 UTC\n"
        "NextElapseUSecRealtime=Mon 2025-01-20 03:00:00 UTC\n"
    )

    def run(cmd, **kw):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout=stdout, stderr="")

    with patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_status_via_helper()
    assert calls == [["systemctl", "show", "-p", ph.DRIVEDB_TIMER_PROPS, UNIT]]
    assert all("pkexec" not in c for c in calls[0])
    assert res["ok"] is True
    assert res["installed"] is True
    assert res["enabled"] is True
    assert res["last_trigger"] == "Mon 2025-01-13 10:15:00 UTC"
    assert res["next_elapse"] == "Mon 2025-01-20 03:00:00 UTC"


def test_status_via_helper_not_found_unit():
    def run(cmd, **kw):
        return MagicMock(
            returncode=0,
            stdout="LoadState=not-found\nUnitFileState=\n"
                   "LastTriggerUSec=\nNextElapseUSecRealtime=\n",
            stderr="")

    with patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_status_via_helper()
    assert res["installed"] is False
    assert res["enabled"] is False


def test_status_via_helper_not_found_on_nonzero_rc():
    """rc=1 but LoadState=not-found printed -> installed=False, ok=False."""
    def run(cmd, **kw):
        return MagicMock(
            returncode=1, stdout="LoadState=not-found\nUnitFileState=\n",
            stderr="Failed")

    with patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_status_via_helper()
    assert res["ok"] is False
    assert res["installed"] is False


def test_status_via_helper_failed_query_unknown_state():
    """rc!=0 → installed/enabled are None (unknown), ok False — not False."""
    def run(cmd, **kw):
        return MagicMock(returncode=1, stdout="", stderr="dbus error")

    with patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.drivedb_timer_status_via_helper()
    assert res["ok"] is False
    assert res["installed"] is None
    assert res["enabled"] is None


def test_status_via_helper_error_branches_carry_status_keys():
    with patch.object(ph.shutil, "which", return_value=None):
        res = ph.drivedb_timer_status_via_helper()
    assert res["ok"] is False
    assert res["error"] == "systemctl_not_found"
    for key in ("installed", "enabled", "last_trigger", "next_elapse"):
        assert key in res, key


# --------------------------------------- helper/client parser parity (dup'd)


@pytest.mark.parametrize("stdout,ok", [
    ("LoadState=loaded\nUnitFileState=enabled\n"
     "LastTriggerUSec=Mon 2025-01-13 10:15:00 UTC\n"
     "NextElapseUSecRealtime=Mon 2025-01-20 03:00:00 UTC\n", True),
    ("LoadState=not-found\nUnitFileState=\n"
     "LastTriggerUSec=\nNextElapseUSecRealtime=\n", True),
    ("LoadState=loaded\nUnitFileState=disabled\n"
     "LastTriggerUSec=n/a\nNextElapseUSecRealtime=n/a\n", True),
    # rc!=0 + not-found: definite "unit missing" -> installed False
    ("LoadState=not-found\nUnitFileState=\n"
     "LastTriggerUSec=\nNextElapseUSecRealtime=\n", False),
    # rc!=0 + plausible LoadState: query failed -> unknown (None)
    ("LoadState=loaded\nUnitFileState=enabled\n", False),
    ("", False),
])
def test_helper_and_client_parse_identically(stdout, ok):
    """The show-output parser exists twice (helper is deployed standalone).
    Both implementations must agree on every payload key."""
    helper_side = HELPER._drivedb_timer_props(stdout, ok)
    client_side = ph._parse_drivedb_show(stdout, ok)
    for key in ("installed", "enabled", "last_trigger", "next_elapse",
                "load_state", "unit_file_state"):
        assert helper_side[key] == client_side[key], key
