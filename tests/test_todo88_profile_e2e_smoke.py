"""tests/test_todo88_profile_e2e_smoke.py

Smoke coverage for TODO 8.8 end-to-end profile flow:
UI/core-selected profile -> privileged helper command -> helper argv mapping.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_helper_module():
    spec = importlib.util.spec_from_file_location(
        "diskmanager_helper_smoke",
        Path(__file__).parent.parent / "scripts" / "diskmanager-helper.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_profile_flows_into_helper_cmd_and_effective_argv(monkeypatch):
    """Smoke test: selected profile is preserved up to helper argv generation.

    Verifies two links:
    1) core.privileged_helper adds `--profile <value>` to helper command.
    2) helper maps profile into distinct ddrescue flags.
    """
    from core import privileged_helper as ph

    helper_path = Path(__file__).parent.parent / "scripts" / "diskmanager-helper.py"
    captured = {}

    def fake_run_helper_cmd(cmd, **kwargs):
        captured["cmd"] = cmd
        return {"ok": True, "pid": 12345, "phase": "FAST_COPY", "profile": "deep"}

    monkeypatch.setattr(ph.shutil, "which", lambda _: "/usr/bin/pkexec")
    monkeypatch.setattr(ph, "_run_helper_cmd", fake_run_helper_cmd)

    result = ph.recovery_start_via_helper(
        "/dev/sda",
        "/dev/sdb",
        "/tmp/e2e.map",
        "/tmp/e2e.log",
        "FAST_COPY",
        profile="deep",
        max_retries=7,
        helper_path=str(helper_path),
    )

    assert result.get("ok") is True
    cmd = captured["cmd"]
    assert "--profile" in cmd
    assert cmd[cmd.index("--profile") + 1] == "deep"
    assert "--max-retries" in cmd
    assert cmd[cmd.index("--max-retries") + 1] == "7"

    helper = _load_helper_module()
    argv_deep = helper._build_ddrescue_argv(
        "deep", "FAST_COPY", "/dev/sda", "/dev/sdb", "/tmp/e2e.map", max_retries=7
    )
    argv_safe = helper._build_ddrescue_argv(
        "safe", "FAST_COPY", "/dev/sda", "/dev/sdb", "/tmp/e2e.map", max_retries=7
    )

    assert "-d" in argv_deep
    assert "-r" in argv_deep
    assert "-r" not in argv_safe

