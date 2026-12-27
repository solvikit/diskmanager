"""W5.4: scheduled SMART self-tests via smartd — helper commands.

The helper owns a marked block ("# BEGIN diskmanager" ... "# END
diskmanager") in /etc/smartd.conf; everything outside the markers is the
user's and must survive byte-identical.  smartd-schedule-set writes the
block and runs `systemctl reload smartd`; -disable removes it; -status
reports the block plus the unit state.  A non-blocking flock serializes
set/disable like the drivedb timer toggle.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import logging
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import core.privileged_helper as ph

ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = ROOT / "scripts" / "diskmanager-helper.py"
SPEC = importlib.util.spec_from_file_location("diskmanager_helper_smartd", HELPER_PATH)
HELPER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(HELPER)

SCHEDULE = "(S/../../7/02|L/../01/./03)"
BEGIN = "# BEGIN diskmanager"
END = "# END diskmanager"
UNIT = "smartd"

DEBIAN_STOCK = (
    "# Debian stock smartd.conf (comment header trimmed)\n"
    "DEVICESCAN -d removable -n standby -m root "
    "-M exec /usr/share/smartmontools/smartd-runner\n"
)

USER_CONF = (
    "# my disks\n"
    "/dev/sda -a -m root\n"
    "/dev/sdb -d ignore\n"
)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_smartd_schedule")


def _ok(stdout: str = "", stderr: str = "") -> MagicMock:
    return MagicMock(returncode=0, stdout=stdout, stderr=stderr)


def _run_cmd(func, side_effect):
    """Run a zero-arg helper command with patched subprocess.run.

    Returns (rc, payload, argv_list) — argv_list records every command
    vector the helper tried to execute, so tests pin the exact allowlist.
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


def _patch_paths(tmp_path: Path):
    """Point SMARTD_CONF and the toggle lock at tmp paths."""
    return patch.multiple(
        HELPER,
        SMARTD_CONF=tmp_path / "smartd.conf",
        SMARTD_SCHEDULE_LOCK=tmp_path / "run" / "smartd-schedule.lock",
    )


# --------------------------------------------------------------- constants

def test_marker_constants_match_core():
    """Core reads the same file and markers without the helper — pin them."""
    assert str(HELPER.SMARTD_CONF) == "/etc/smartd.conf" == str(ph.SMARTD_CONF_PATH)
    assert HELPER.SMARTD_BLOCK_BEGIN == ph.SMARTD_BLOCK_BEGIN == BEGIN
    assert HELPER.SMARTD_BLOCK_END == ph.SMARTD_BLOCK_END == END
    assert HELPER.SMARTD_SCHEDULE == SCHEDULE
    assert HELPER.SMARTD_UNIT == ph.SMARTD_UNIT == UNIT
    # lock lives on /run like the drivedb toggle — NOT in the purgeable
    # /var/lib/diskmanager and NOT in the 0700 recovery dir
    assert str(HELPER.SMARTD_SCHEDULE_LOCK) == \
        "/run/diskmanager-timer/smartd-schedule.lock"


def test_schedule_regexp_matches_intended_slots():
    """Pin the schedule semantics from smartd.conf(5): S=short, L=long,
    T/MM/DD/d/HH — Sunday 02:00 weekly + the 1st of a month at 03:00."""
    import re as _re
    pat = _re.compile(SCHEDULE)
    assert pat.fullmatch("S/01/15/7/02")      # short, a Sunday 02:00
    assert pat.fullmatch("L/02/01/3/03")      # long, 1st of Feb 03:00
    assert not pat.fullmatch("S/01/15/1/02")  # Monday — not the weekly slot
    assert not pat.fullmatch("L/02/02/3/03")  # the 2nd — not monthly slot
    assert not pat.fullmatch("S/01/15/7/03")  # wrong hour
    assert not pat.fullmatch("O/01/15/7/02")  # not an offline-immediate test


# ------------------------------------------------------ pure block surgery

def test_install_block_missing_file_creates_devicescan():
    new = HELPER._smartd_install_block("", created=True)
    assert new == (f"{BEGIN}\n{HELPER.SMARTD_CREATED_MARK}\n"
                   f"DEVICESCAN -a -s {SCHEDULE}\n{END}\n")


def test_install_block_comments_only_file_appends_devicescan():
    """No active entries: our own DEVICESCAN is safe (nothing follows it)."""
    text = "# just a comment\n# DEVICESCAN -a\n\n"
    new = HELPER._smartd_install_block(text, created=False)
    assert new.startswith(text)
    assert f"DEVICESCAN -a -s {SCHEDULE}" in new
    assert HELPER.SMARTD_CREATED_MARK not in new


def test_install_block_existing_devicescan_inserts_default_before():
    """A second DEVICESCAN would be ignored (smartd eats all lines after
    the first); DEFAULT -s before the user's DEVICESCAN adds the schedule
    to the existing scan — man page's own `DEFAULT -m ...` + DEVICESCAN
    precedent."""
    new = HELPER._smartd_install_block(DEBIAN_STOCK, created=False)
    block = f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n{END}\n"
    assert block in new
    # the block sits immediately before the user's DEVICESCAN line
    assert new.index(block) < new.index("DEVICESCAN")
    # user content preserved byte-identical
    rest, _ = HELPER._smartd_remove_block(new)
    assert rest == DEBIAN_STOCK
    assert new.count("DEVICESCAN") == 1  # user's, untouched


def test_install_block_device_lines_inserts_default():
    new = HELPER._smartd_install_block(USER_CONF, created=False)
    block = f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n{END}\n"
    assert block in new
    assert new.index(block) < new.index("/dev/sda")
    rest, _ = HELPER._smartd_remove_block(new)
    assert rest == USER_CONF
    assert "DEVICESCAN" not in new  # monitored set unchanged


def test_install_block_merges_leading_default():
    """P2 fix: a user's leading `DEFAULT -m root` REPLACES the whole
    default set — a plain `DEFAULT -s` above it would be dead config.
    The block must re-state the user's options: merged line placed after
    their DEFAULT, before the first device entry."""
    text = "# conf\nDEFAULT -m root -M daily\nDEVICESCAN -a\n"
    new = HELPER._smartd_install_block(text, created=False)
    block = (f"{BEGIN}\nDEFAULT -m root -M daily -s {SCHEDULE}\n"
             f"{END}\n")
    assert block in new
    # merged DEFAULT precedes DEVICESCAN; their DEFAULT kept verbatim
    assert new.index(block) > new.index("DEFAULT -m root -M daily\n")
    assert new.index(block) < new.index("DEVICESCAN -a")
    assert text.count("DEFAULT") == 1  # theirs only — ours is in the block


def test_install_block_strips_existing_s_from_default_tail():
    """P2 fix: `DEFAULT -a -s S/../.././01` merged verbatim would carry TWO
    -s directives — smartd applies the LAST (ours) while status readers
    reported the first (the stale user one).  The user's -s must be
    dropped from the copied tail before ours is appended."""
    for old_s in ("-s S/../.././01", "-sS/../.././01"):  # sep + attached
        text = f"DEFAULT -a {old_s} -m root\n/dev/sda\n"
        new = HELPER._smartd_install_block(text, created=False)
        _, removed = HELPER._smartd_remove_block(new)
        block_text = "".join(removed)
        assert block_text.count("-s") == 1  # only ours inside the block
        assert f"DEFAULT -a -m root -s {SCHEDULE}" in block_text
        assert "S/../.././01" not in block_text


def test_strip_s_preserves_dash_arguments_of_other_options():
    """P2 fix: arity-aware strip — an OPTION'S ARGUMENT that starts with
    '-s' (e.g. the -m recipient `-storage@example.com`) is NOT a directive
    and must survive untouched; a real stale -s is still removed."""
    # -m recipient looks like an -s directive but is an argument
    tail = "-a -m -storage@example.com -s S/../.././01"
    assert HELPER._smartd_strip_s_option(tail) == \
        "-a -m -storage@example.com"
    # same argument shape, no -s at all — nothing may change
    tail = "-a -m -storage@example.com"
    assert HELPER._smartd_strip_s_option(tail) == \
        "-a -m -storage@example.com"
    # -M exec with a dash-path argument is likewise preserved
    tail = "-m root -M exec -sendmail"
    assert HELPER._smartd_strip_s_option(tail) == "-m root -M exec -sendmail"


def test_strip_s_unrecognized_arg_shape_kept(tmp_path):
    """A -s whose argument does not look like a schedule regexp is kept —
    the appended -s wins anyway (last wins, status reports last)."""
    tail = "-a -s weird-thing"
    assert HELPER._smartd_strip_s_option(tail) == "-a -s weird-thing"
    tail = "-a -s"  # no arg at all
    assert HELPER._smartd_strip_s_option(tail) == "-a -s"


def test_strip_s_flag_options_do_not_eat_next_token():
    """Flag-only directives own no next token: `-t -s X` still strips -s."""
    assert HELPER._smartd_strip_s_option("-t -p -s S/../.././01") == "-t -p"


def test_conf_schedule_reports_last_s_effective():
    """smartd applies the last -s — status must report that one."""
    text = (f"{BEGIN}\nDEFAULT -a -s S/../.././01 -s {SCHEDULE}\n"
            f"{END}\n")
    for func in (HELPER._smartd_conf_schedule, ph._smartd_conf_schedule):
        configured, schedule = func(text)
        assert configured is True
        assert schedule == SCHEDULE


def test_install_block_default_after_devicescan_is_dead_not_conflict():
    """Lines below DEVICESCAN are ignored by smartd entirely — a DEFAULT
    there changes nothing and must NOT block the schedule."""
    text = "DEVICESCAN -a\nDEFAULT -m root\n"
    new = HELPER._smartd_install_block(text, created=False)
    assert f"DEFAULT -s {SCHEDULE}" in new
    assert new.index(BEGIN) < new.index("DEVICESCAN")


def test_install_block_defaults_only_file_appends_devicescan():
    """Only DEFAULT directives, no device entries: our DEVICESCAN at the
    end inherits their defaults."""
    text = "DEFAULT -m root\n"
    new = HELPER._smartd_install_block(text, created=False)
    assert new.endswith(f"DEVICESCAN -a -s {SCHEDULE}\n{END}\n")
    assert new.startswith(text)


@pytest.mark.parametrize("text", [
    # DEFAULT interleaved with device entries — each DEFAULT replaces the
    # whole default set; merging per-position needs edits of user lines
    "/dev/sda -a\nDEFAULT -m root\n/dev/sdb -a\n",
    # DEFAULT carrying a line continuation cannot be merged safely
    "DEFAULT -m root \\\n  -M daily\nDEVICESCAN -a\n",
])
def test_install_block_unsupported_config_raises(text):
    with pytest.raises(HELPER._SmartdUnsupportedConfig):
        HELPER._smartd_install_block(text, created=False)


def test_remove_block_preserves_user_content():
    text = HELPER._smartd_install_block(USER_CONF, created=False)
    rest, removed = HELPER._smartd_remove_block(text)
    assert rest == USER_CONF  # byte-identical
    assert removed and removed[0].strip() == BEGIN
    assert removed[-1].strip() == END


def test_remove_block_no_block_is_noop():
    rest, removed = HELPER._smartd_remove_block(USER_CONF)
    assert rest == USER_CONF
    assert removed == []


@pytest.mark.parametrize("text", [
    f"{BEGIN}\n/dev/sda -a\n",            # unterminated
    f"{END}\n{USER_CONF}",                # END without BEGIN
    f"{BEGIN}\n{BEGIN}\n{END}\n",         # nested
])
def test_remove_block_corrupt_raises(text):
    with pytest.raises(ValueError):
        HELPER._smartd_remove_block(text)


# ---------------------------------------------------------- set command

def test_set_creates_conf_and_reloads(tmp_path):
    conf = tmp_path / "smartd.conf"
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert payload["installed"] is True
    assert calls == [["systemctl", "reload", UNIT]]
    text = conf.read_text()
    assert f"DEVICESCAN -a -s {SCHEDULE}" in text
    assert HELPER.SMARTD_CREATED_MARK in text


def test_set_keeps_user_config(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(DEBIAN_STOCK)
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    text = conf.read_text()
    block = f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n{END}\n"
    assert block in text
    assert text.index(block) < text.index("DEVICESCAN")
    rest, _ = HELPER._smartd_remove_block(text)
    assert rest == DEBIAN_STOCK


def test_set_is_idempotent(tmp_path):
    conf = tmp_path / "smartd.conf"
    with _patch_paths(tmp_path):
        for _ in range(2):
            rc, payload, _ = _run_cmd(
                HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
            assert rc == 0
    text = conf.read_text()
    assert text.count(BEGIN) == 1
    # re-set on a helper-created file keeps the created-mark
    assert HELPER.SMARTD_CREATED_MARK in text


def test_set_preserves_mode(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(USER_CONF)
    conf.chmod(0o600)
    with _patch_paths(tmp_path):
        rc, _, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 0
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600


def test_set_reload_failure_is_an_error(tmp_path):
    conf = tmp_path / "smartd.conf"
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set,
            lambda *a, **k: MagicMock(returncode=1, stdout="",
                                      stderr="cannot reload"))
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error"] == "reload_failed"
    assert payload["installed"] is True  # file WAS written — say so
    assert conf.is_file()


def test_set_busy_when_lock_held(tmp_path):
    lock_path = tmp_path / "run" / "smartd-schedule.lock"
    lock_path.parent.mkdir(parents=True)
    held_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with _patch_paths(tmp_path):
            rc, payload, calls = _run_cmd(
                HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
        assert rc == 1
        assert payload == {"ok": False, "error": "busy"}
        assert calls == []
        assert not (tmp_path / "smartd.conf").exists()
    finally:
        fcntl.flock(held_fd, fcntl.LOCK_UN)
        os.close(held_fd)
    # free lock — works again
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 0 and calls == [["systemctl", "reload", UNIT]]


def test_set_read_failure(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.mkdir()  # read_text on a dir -> OSError(IsADirectoryError)
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 3
    assert payload["error"] == "read_failed"


def test_set_merges_leading_default_and_reports_schedule(tmp_path):
    """The common real-world conflict: `DEFAULT -m root` + DEVICESCAN —
    the merged block must keep the user's options AND the schedule."""
    conf = tmp_path / "smartd.conf"
    conf.write_text("DEFAULT -m root\nDEVICESCAN -a\n")
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert calls == [["systemctl", "reload", UNIT]]
    text = conf.read_text()
    assert f"DEFAULT -m root -s {SCHEDULE}" in text
    assert "DEFAULT -m root\n" in text  # user's line untouched


def test_set_merges_default_with_dash_arg_and_stale_s(tmp_path):
    """P2 regression: `-m -storage@example.com -s …` — the recipient is an
    argument, not a directive; merged line keeps it AND drops the stale -s
    so the result parses: smartd sees `-m`'s arg, then our -s."""
    conf = tmp_path / "smartd.conf"
    conf.write_text("DEFAULT -a -m -storage@example.com -s S/../.././01\n"
                    "DEVICESCAN -a\n")
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
        assert rc == 0 and payload["ok"] is True
        text = conf.read_text()
        _, removed = HELPER._smartd_remove_block(text)
        block_text = "".join(removed)
        assert ("DEFAULT -a -m -storage@example.com -s " + SCHEDULE) \
            in block_text


def test_set_replaces_existing_s_and_status_reports_ours(tmp_path):
    """P2 regression: `DEFAULT -a -s …` -> set -> both status readers must
    report OUR schedule — the one smartd actually runs."""
    conf = tmp_path / "smartd.conf"
    conf.write_text("DEFAULT -a -s S/../.././01\nDEVICESCAN -a\n")
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
        assert rc == 0 and payload["ok"] is True
        text = conf.read_text()
        _, removed = HELPER._smartd_remove_block(text)
        block_text = "".join(removed)
        assert block_text.count("-s") == 1  # stale -s stripped from block
        assert f"DEFAULT -a -s {SCHEDULE}" in block_text
        configured, schedule = HELPER._smartd_conf_schedule(text)
        assert configured is True and schedule == SCHEDULE
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_status,
            lambda *a, **k: _ok(stdout=SHOW_OUT))
        assert payload["schedule"] == SCHEDULE
        assert ph._smartd_conf_schedule(text) == (True, SCHEDULE)


def test_set_unsupported_config_is_an_honest_error(tmp_path):
    """P2 fix: interleaved DEFAULT entries cannot be scheduled without
    editing user lines — fail loudly, write nothing, run no systemctl."""
    user = "/dev/sda -a\nDEFAULT -m root\n/dev/sdb -a\n"
    conf = tmp_path / "smartd.conf"
    conf.write_text(user)
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
    assert rc == 3
    assert payload["ok"] is False
    assert payload["error"] == "unsupported_config"
    assert calls == []            # no reload on a rejected config
    assert conf.read_text() == user  # untouched


# ------------------------------------------------------- disable command

def test_disable_removes_block_keeps_user_content(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(HELPER._smartd_install_block(USER_CONF, created=False))
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert payload["installed"] is False
    assert calls == [["systemctl", "reload", UNIT]]
    assert conf.read_text() == USER_CONF


def test_disable_deletes_helper_created_file(tmp_path):
    """A file the helper created carries the created-mark — removing the
    block must remove the FILE: an empty smartd.conf means 'monitor
    nothing', an absent one means 'scan all'."""
    conf = tmp_path / "smartd.conf"
    with _patch_paths(tmp_path):
        rc, _, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
        assert rc == 0 and conf.is_file()
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert calls == [["systemctl", "reload", UNIT]]
    assert not conf.exists()


def test_disable_keeps_preexisting_empty_file(tmp_path):
    """The reverse edge: the file existed (empty) before us — disable must
    leave an empty file, not delete it."""
    conf = tmp_path / "smartd.conf"
    conf.write_text("")
    with _patch_paths(tmp_path):
        rc, _, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
        assert rc == 0
        assert HELPER.SMARTD_CREATED_MARK not in conf.read_text()
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert conf.is_file() and conf.read_text() == ""


def test_disable_after_double_enable_restores_empty_file(tmp_path):
    """P2 regression: pre-existing EMPTY file -> set -> set -> disable.
    The second set must NOT infer 'file is ours' from an empty remainder
    and add the created-mark — provenance comes only from the mark inside
    the removed block.  disable must restore the empty file, not unlink
    it (empty = 'monitor nothing', absent = 'scan all')."""
    conf = tmp_path / "smartd.conf"
    conf.write_text("")
    with _patch_paths(tmp_path):
        for _ in range(2):
            rc, payload, _ = _run_cmd(
                HELPER._cmd_smartd_schedule_set, lambda *a, **k: _ok())
            assert rc == 0
        assert HELPER.SMARTD_CREATED_MARK not in conf.read_text()
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
    assert rc == 0 and payload["ok"] is True
    assert conf.is_file() and conf.read_text() == ""


def test_disable_without_block_is_noop(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(USER_CONF)
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
    assert rc == 0
    assert payload == {"ok": True, "installed": False, "changed": False}
    assert calls == []  # no pointless reload
    assert conf.read_text() == USER_CONF


def test_disable_busy_when_lock_held(tmp_path):
    lock_path = tmp_path / "run" / "smartd-schedule.lock"
    lock_path.parent.mkdir(parents=True)
    held_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with _patch_paths(tmp_path):
            rc, payload, calls = _run_cmd(
                HELPER._cmd_smartd_schedule_disable, lambda *a, **k: _ok())
        assert rc == 1 and payload["error"] == "busy"
        assert calls == []
    finally:
        fcntl.flock(held_fd, fcntl.LOCK_UN)
        os.close(held_fd)


# -------------------------------------------------------- status command

SHOW_OUT = ("LoadState=loaded\nActiveState=active\n"
            "UnitFileState=enabled\n")


def test_status_reports_block_and_unit(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(HELPER._smartd_install_block(DEBIAN_STOCK, created=False))
    with _patch_paths(tmp_path):
        rc, payload, calls = _run_cmd(
            HELPER._cmd_smartd_schedule_status,
            lambda *a, **k: _ok(stdout=SHOW_OUT))
    assert rc == 0 and payload["ok"] is True
    assert payload["configured"] is True
    assert payload["schedule"] == SCHEDULE
    assert payload["unit_installed"] is True
    assert payload["active"] is True
    assert payload["load_state"] == "loaded"
    assert calls == [["systemctl", "show", "-p",
                      "LoadState,ActiveState,UnitFileState", UNIT]]


def test_status_no_conf_reports_not_configured(tmp_path):
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_status,
            lambda *a, **k: _ok(stdout=SHOW_OUT))
    assert rc == 0 and payload["ok"] is True
    assert payload["configured"] is False
    assert payload["schedule"] == ""


def test_status_unit_not_installed(tmp_path):
    out = "LoadState=not-found\nActiveState=inactive\nUnitFileState=\n"
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_status, lambda *a, **k: _ok(stdout=out))
    assert rc == 0 and payload["ok"] is True
    assert payload["unit_installed"] is False
    assert payload["active"] is False


def test_status_failed_query_is_unknown_not_absent(tmp_path):
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_status,
            lambda *a, **k: MagicMock(returncode=1, stdout="", stderr="x"))
    assert rc == 1 and payload["ok"] is False
    assert payload["unit_installed"] is None  # unknown, not a confident False


def test_status_corrupt_block_is_an_error(tmp_path):
    conf = tmp_path / "smartd.conf"
    conf.write_text(f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n")  # no END
    with _patch_paths(tmp_path):
        rc, payload, _ = _run_cmd(
            HELPER._cmd_smartd_schedule_status, lambda *a, **k: _ok(stdout=SHOW_OUT))
    assert rc == 3
    assert payload["error"] == "block_unterminated"
    assert payload["configured"] is None


# ------------------------------------------------------------------- CLI

def test_commands_are_argumentless():
    """All three subcommands take no arguments — fixed behaviour only."""
    parser_source = HELPER_PATH.read_text(encoding="utf-8")
    for name in ("smartd-schedule-set", "smartd-schedule-disable",
                 "smartd-schedule-status"):
        assert f'add_parser("{name}"' in parser_source
    argv = [str(HELPER_PATH), "smartd-schedule-status", "--bogus"]
    r = subprocess.run([sys.executable, *argv], capture_output=True, text=True)
    assert r.returncode != 0  # argparse rejects the stray argument


# -------------------------------------------------------------- core side

def _run_via_helper(func, *args, **kwargs):
    """Call a ph.*_via_helper function with pkexec+subprocess stubbed.

    Returns (payload, argv_list).
    """
    calls: list = []

    def run(*a, **k):
        calls.append(list(a[0]))
        return MagicMock(returncode=0, stdout='{"ok": true}', stderr="")

    with patch.object(ph.shutil, "which", return_value="/usr/bin/pkexec"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        return func(*args, **kwargs), calls


def test_set_via_helper_builds_pkexec_argv():
    helper = ROOT / "scripts" / "diskmanager-helper.py"
    res, calls = _run_via_helper(ph.smartd_schedule_set_via_helper,
                                 helper_path=str(helper))
    assert calls == [["pkexec", str(helper), "smartd-schedule-set"]]
    assert res == {"ok": True}


def test_disable_via_helper_builds_pkexec_argv():
    helper = ROOT / "scripts" / "diskmanager-helper.py"
    res, calls = _run_via_helper(ph.smartd_schedule_disable_via_helper,
                                 helper_path=str(helper))
    assert calls == [["pkexec", str(helper), "smartd-schedule-disable"]]
    assert res == {"ok": True}


def test_core_status_reads_conf_and_systemctl_directly(tmp_path):
    """Status is unprivileged: no pkexec — reads smartd.conf + systemctl."""
    conf = tmp_path / "smartd.conf"
    conf.write_text(f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n{END}\n{USER_CONF}")
    calls: list = []

    def run(*a, **k):
        calls.append(list(a[0]))
        return _ok(stdout=SHOW_OUT)

    with patch.object(ph, "SMARTD_CONF_PATH", conf), \
            patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run", side_effect=run):
        res = ph.smartd_schedule_status_via_helper()
    assert calls == [["systemctl", "show", "-p",
                      "LoadState,ActiveState,UnitFileState", UNIT]]
    assert res["ok"] is True
    assert res["configured"] is True
    assert res["schedule"] == SCHEDULE
    assert res["unit_installed"] is True


def test_core_status_missing_conf_not_configured(tmp_path):
    with patch.object(ph, "SMARTD_CONF_PATH", tmp_path / "nope.conf"), \
            patch.object(ph.shutil, "which", return_value="/usr/bin/systemctl"), \
            patch.object(ph.subprocess, "run",
                         return_value=_ok(stdout=SHOW_OUT)):
        res = ph.smartd_schedule_status_via_helper()
    assert res["ok"] is True
    assert res["configured"] is False


@pytest.mark.parametrize("text", [
    f"{BEGIN}\nDEFAULT -s {SCHEDULE}\n{END}\n{USER_CONF}",
    f"{BEGIN}\nDEVICESCAN -a -s {SCHEDULE}\n{END}\n",
    USER_CONF,
    "",
])
def test_helper_and_core_conf_parse_identically(text):
    """Parity: helper's _smartd_conf_schedule == core's _smartd_conf_schedule."""
    assert HELPER._smartd_conf_schedule(text) == ph._smartd_conf_schedule(text)


@pytest.mark.parametrize("stdout,ok", [
    (SHOW_OUT, True),
    ("LoadState=not-found\nActiveState=inactive\n", True),
    ("", False),
    ("LoadState=loaded\nActiveState=failed\n", True),
])
def test_helper_and_core_unit_parse_identically(stdout, ok):
    """Parity: helper's _smartd_unit_props == core's _parse_smartd_show."""
    assert HELPER._smartd_unit_props(stdout, ok) == ph._parse_smartd_show(stdout, ok)
