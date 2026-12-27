"""Tests for FS-repair helper client wrappers in core.privileged_helper."""

from __future__ import annotations

from unittest.mock import patch

from core.privileged_helper import (
    fs_detect_via_helper,
    fsck_ext_via_helper,
    photorec_run_via_helper,
    surface_validate_via_helper,
)


def test_fs_detect_via_helper_builds_expected_argv(tmp_path):
    helper_file = tmp_path / "helper.py"
    helper_file.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return {"ok": True}

    with patch("shutil.which", return_value="/usr/bin/pkexec"), \
         patch("core.privileged_helper._run_helper_cmd", side_effect=_fake_run):
        res = fs_detect_via_helper("/dev/sda1", helper_path=str(helper_file))

    assert res["ok"] is True
    assert captured["cmd"] == [
        "pkexec",
        str(helper_file),
        "fs-detect",
        "--target",
        "/dev/sda1",
    ]


def test_fsck_ext_via_helper_adds_readonly_flag(tmp_path):
    helper_file = tmp_path / "helper.py"
    helper_file.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return {"ok": True}

    with patch("shutil.which", return_value="/usr/bin/pkexec"), \
         patch("core.privileged_helper._run_helper_cmd", side_effect=_fake_run):
        res = fsck_ext_via_helper("/dev/sda1", readonly=True, helper_path=str(helper_file))

    assert res["ok"] is True
    assert captured["cmd"] == [
        "pkexec",
        str(helper_file),
        "fsck-ext",
        "--partition",
        "/dev/sda1",
        "--readonly",
    ]


def test_photorec_run_via_helper_builds_expected_argv(tmp_path):
    helper_file = tmp_path / "helper.py"
    helper_file.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return {"ok": True}

    with patch("shutil.which", return_value="/usr/bin/pkexec"), \
         patch("core.privileged_helper._run_helper_cmd", side_effect=_fake_run):
        res = photorec_run_via_helper(
            "/dev/sda1",
            "/tmp/photorec-out",
            helper_path=str(helper_file),
        )

    assert res["ok"] is True
    assert captured["cmd"] == [
        "pkexec",
        str(helper_file),
        "photorec-run",
        "--device",
        "/dev/sda1",
        "--output-dir",
        "/tmp/photorec-out",
    ]


def test_surface_validate_via_helper_builds_expected_argv(tmp_path):
    helper_file = tmp_path / "helper.py"
    helper_file.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return {"ok": True}

    with patch("shutil.which", return_value="/usr/bin/pkexec"), \
         patch("core.privileged_helper._run_helper_cmd", side_effect=_fake_run):
        res = surface_validate_via_helper(
            "/dev/sda",
            "/tmp/diskmanager/surface/sda.map",
            helper_path=str(helper_file),
        )

    assert res["ok"] is True
    assert captured["cmd"] == [
        "pkexec",
        str(helper_file),
        "surface-validate",
        "--device",
        "/dev/sda",
        "--mapfile",
        "/tmp/diskmanager/surface/sda.map",
    ]
