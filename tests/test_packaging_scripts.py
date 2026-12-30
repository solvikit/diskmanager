"""Maintainer-script behavior tests (postinst/postrm) in a stubbed environment.

Real dpkg runs these as root against the live system; here we place stub
binaries earlier in PATH and assert the scripts are idempotent and
best-effort (exit 0 even when tools are missing).
"""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POSTINST = ROOT / "scripts" / "postinst.sh"
POSTRM = ROOT / "scripts" / "postrm.sh"


def _stub_dir(tmp_path: Path, calls_log: Path) -> Path:
    bindir = tmp_path / "stubbin"
    bindir.mkdir()
    for tool in ("udevadm", "systemctl", "groupadd", "getent", "python3", "setfacl",
                 "chown", "chmod"):
        stub = bindir / tool
        body = '#!/bin/sh\n' f'echo "{tool} $*" >> "{calls_log}"\nexit 0\n'
        stub.write_text(body)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return bindir


def _run(script: Path, arg: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(script), arg], env=env, capture_output=True, text=True
    )


@pytest.fixture()
def sandbox(tmp_path):
    log = tmp_path / "calls.log"
    bindir = _stub_dir(tmp_path, log)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env["DISKMANAGER_TEST"] = "1"
    env["DISKMANAGER_DEV_DIR"] = str(_fake_dev(tmp_path))
    env["UDEV_RULES_DIR"] = str(tmp_path / "udev")
    (tmp_path / "udev").mkdir()
    return env, log


def test_postinst_configure_is_idempotent(sandbox):
    env, log = sandbox
    for _ in range(2):
        r = _run(POSTINST, "configure", env)
        assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert "systemctl daemon-reload" in calls
    for tool in ("groupadd", "udevadm", "setfacl"):  # старого правила нет — диски не трогаем
        assert tool not in calls


def test_postinst_without_stubs_still_exits_zero():
    env = dict(os.environ)
    env["PATH"] = "/nonexistent"  # no udevadm/systemctl/groupadd/python3
    r = subprocess.run(
        ["/bin/sh", str(POSTINST), "configure"], env=env,
        capture_output=True, text=True,
    )
    assert r.returncode == 0


def test_postinst_does_not_modify_groups_for_users(sandbox):
    env, log = sandbox
    _run(POSTINST, "configure", env)
    assert "usermod" not in log.read_text()


def test_postrm_remove_and_purge(sandbox):
    env, log = sandbox
    assert _run(POSTRM, "remove", env).returncode == 0
    assert _run(POSTRM, "purge", env).returncode == 0
    assert "systemctl daemon-reload" in log.read_text()


def _fake_dev(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir(exist_ok=True)
    for name in ("sda", "sdaa", "nvme0", "nvme0n1", "nvme0n1p1"):
        (dev / name).touch()
    return dev


@pytest.mark.parametrize("rule", [
    'KERNEL=="sd*[!0-9]", RUN+="/usr/bin/setfacl -m g:smartmon:rw /dev/%k"\n',
    'KERNEL=="sd*[!0-9]", MODE="0640", GROUP="smartmon"\n',  # самая старая ручная настройка
])
def test_postinst_retires_raw_disk_access_rule(sandbox, rule):
    env, log = sandbox
    rules, dev = Path(env["UDEV_RULES_DIR"]), Path(env["DISKMANAGER_DEV_DIR"])
    (rules / "99-smartmon.rules").write_text(rule)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert [p.name for p in rules.iterdir()] == ["99-smartmon.rules.diskmanager-removed"]
    calls = log.read_text().splitlines()
    stripped = {c.split()[-1] for c in calls if c.startswith("setfacl -x g:smartmon")}
    assert stripped == {str(p) for p in dev.iterdir()}
    # Сначала udev забывает правило, потом снимается доступ — иначе он вернётся.
    assert calls.index("udevadm control --reload") < min(
        i for i, c in enumerate(calls) if c.startswith("setfacl"))
    assert _run(POSTRM, "purge", env).returncode == 0
    assert not list(rules.iterdir())


def _stub(env, tool, body):
    stub = Path(env["PATH"].split(":")[0]) / tool
    stub.write_text("#!/bin/sh\n" + body)
    stub.chmod(0o755)


def test_postinst_resets_smartmon_owner_group(sandbox):
    env, log = sandbox
    rules, dev = Path(env["UDEV_RULES_DIR"]), Path(env["DISKMANAGER_DEV_DIR"])
    (rules / "99-smartmon.rules").write_text('KERNEL=="sd*", GROUP="smartmon"\n')
    (dev / "nvme7").symlink_to("/dev/null")  # символьное устройство: у него другие права
    _stub(env, "stat", "echo smartmon\n")
    assert _run(POSTINST, "configure", env).returncode == 0
    calls = log.read_text().splitlines()
    assert {f"chown root:disk {dev}/sda", f"chmod 0660 {dev}/sda",
            f"chown root:root {dev}/nvme7", f"chmod 0600 {dev}/nvme7"} <= set(calls)


@pytest.mark.parametrize("tool", ["setfacl", "udevadm"])
def test_postinst_retries_failed_access_cleanup(sandbox, tool):
    env, log = sandbox
    (Path(env["UDEV_RULES_DIR"]) / "99-smartmon.rules").write_text("smartmon\n")
    _stub(env, tool, "exit 1\n")
    first = _run(POSTINST, "configure", env)
    assert first.returncode == 0 and "restart the computer" in first.stderr
    _stub(env, tool, f'echo "{tool} $*" >> "{log}"\n')
    second = _run(POSTINST, "configure", env)
    assert "restart the computer" not in second.stderr
    assert "setfacl -x g:smartmon" in log.read_text()


def test_postinst_leaves_foreign_udev_rule(sandbox):
    env, log = sandbox
    rule = Path(env["UDEV_RULES_DIR"]) / "99-smartmon.rules"
    rule.write_text('KERNEL=="sd*", GROUP="disk"\n')
    assert _run(POSTINST, "configure", env).returncode == 0
    assert rule.exists() and "setfacl" not in log.read_text()


def _legacy_rules_dir(tmp_path, content=None):
    d = tmp_path / "polkit_rules"
    d.mkdir()
    if content is not None:
        (d / "90-diskmanager-smart.rules").write_text(content)
    return d


_LEGACY_RULE = (ROOT / "packaging/legacy-90-diskmanager-smart.rules").read_text()


def _postinst_env(env, d):
    env["DISKMANAGER_TEST"] = "1"
    env["POLKIT_RULES_DIR"] = str(d)


def test_postinst_migrates_own_legacy_rule(sandbox, tmp_path):
    env, log = sandbox
    d = _legacy_rules_dir(tmp_path, _LEGACY_RULE)
    _postinst_env(env, d)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert not (d / "90-diskmanager-smart.rules").exists()
    assert (d / "90-diskmanager-smart.rules.diskmanager-removed").exists()


def test_postinst_remigrates_when_backup_exists(sandbox, tmp_path):
    env, log = sandbox
    d = _legacy_rules_dir(tmp_path, _LEGACY_RULE)
    (d / "90-diskmanager-smart.rules.diskmanager-removed").write_text("old")
    _postinst_env(env, d)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert not (d / "90-diskmanager-smart.rules").exists()
    assert (d / "90-diskmanager-smart.rules.diskmanager-removed.1").exists()
    assert (d / "90-diskmanager-smart.rules.diskmanager-removed").read_text() == "old"


def test_postinst_keeps_modified_rule(sandbox, tmp_path):
    """Any deviation from the canonical legacy file -> admin's, keep it."""
    env, log = sandbox
    d = _legacy_rules_dir(tmp_path, _LEGACY_RULE.replace("YES", "AUTH_ADMIN"))
    _postinst_env(env, d)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert (d / "90-diskmanager-smart.rules").exists()
    assert not (d / "90-diskmanager-smart.rules.diskmanager-removed").exists()


def test_postinst_keeps_foreign_rule(sandbox, tmp_path):
    env, log = sandbox
    d = _legacy_rules_dir(tmp_path, "polkit.addRule(function() {});\n")
    _postinst_env(env, d)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert (d / "90-diskmanager-smart.rules").exists()


def test_postinst_embedded_hash_matches_canonical_file():
    """Digest in postinst must equal sha256 of packaging/ legacy file."""
    postinst = POSTINST.read_text()
    m = re.search(r'_legacy_sha="([0-9a-f]{64})"', postinst)
    assert m, "postinst must embed the canonical rule sha256"
    digest = hashlib.sha256(
        (ROOT / "packaging/legacy-90-diskmanager-smart.rules").read_bytes()
    ).hexdigest()
    assert m.group(1) == digest


def test_postinst_without_legacy_rule_is_clean(sandbox, tmp_path):
    env, log = sandbox
    env["DISKMANAGER_TEST"] = "1"
    env["POLKIT_RULES_DIR"] = str(_legacy_rules_dir(tmp_path))
    assert _run(POSTINST, "configure", env).returncode == 0


def test_postrm_upgrade_does_not_reload_udev(sandbox):
    env, log = sandbox
    assert _run(POSTRM, "upgrade", env).returncode == 0
    if log.exists():
        assert "udevadm" not in log.read_text()


def test_check_deb_layout_rejects_bad_stage(tmp_path):
    bad = tmp_path / "stage"
    (bad / "usr/bin").mkdir(parents=True)
    (bad / "usr/bin/diskmanager").write_text("#!/bin/sh\n")
    r = subprocess.run(
        [sys.executable, "scripts/check_deb_layout.py", str(bad)],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "forbidden" in r.stderr or "outside allowed" in r.stderr


def test_check_deb_layout_accepts_real_stage():
    import shutil
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(
            ["bash", "scripts/build.sh", "--stage-only", "--out", d],
            cwd=ROOT, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr + r.stdout


def test_logrotate_declared_conffile():
    """/etc/logrotate.d/diskmanager объявлен в conffiles: обновление
    пакета не должно молча затирать локальные правки администратора."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(
            ["bash", "scripts/build.sh", "--stage-only", "--out", d],
            cwd=ROOT, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        conf = Path(d) / "staging" / "DEBIAN" / "conffiles"
        if not conf.exists():
            conf = Path(d) / "DEBIAN" / "conffiles"
        assert conf.exists(), "DEBIAN/conffiles не создан при сборке"
        assert "/etc/logrotate.d/diskmanager" in conf.read_text().split()


def test_check_deb_layout_parses_dpkg_listing(tmp_path, monkeypatch):
    """_check_deb handles `dpkg-deb -c` output shape (mode/owner/size/date/path)."""
    import scripts.check_deb_layout as cdl  # noqa: PLC0415

    listing = (
        "drwxr-xr-x root/root         0 2026-01-01 00:00 ./\n"
        "drwxr-xr-x root/root         0 2026-01-01 00:00 ./usr/libexec/\n"
        "-rwxr-xr-x root/root      1000 2026-01-01 00:00 ./usr/libexec/diskmanager-helper.py\n"
        "-rw-r--r-- root/root       100 2026-01-01 00:00 ./usr/libexec/recovery_profile_contract.py\n"
        "lrwxrwxrwx root/root         0 2026-01-01 00:00 ./usr/libexec/diskmanager-helper -> diskmanager-helper.py\n"
        "-rw-r--r-- root/root        10 2026-01-01 00:00 ./opt/diskmanager/locales/ru/LC_MESSAGES/diskmanager.mo\n"
    )

    class _CP:
        stdout = listing

    monkeypatch.setattr(cdl.subprocess, "run", lambda *a, **k: _CP())
    cdl._check_deb("fake.deb")  # must not raise/SystemExit


def test_check_deb_layout_rejects_wrong_helper_mode(tmp_path, monkeypatch):
    import pytest  # noqa: PLC0415
    import scripts.check_deb_layout as cdl  # noqa: PLC0415

    listing = (
        "drwxr-xr-x root/root         0 2026-01-01 00:00 ./usr/libexec/\n"
        "-rw-r--r-- root/root      1000 2026-01-01 00:00 ./usr/libexec/diskmanager-helper.py\n"
        "-rw-r--r-- root/root        10 2026-01-01 00:00 ./opt/diskmanager/locales/ru/LC_MESSAGES/diskmanager.mo\n"
    )

    class _CP:
        stdout = listing

    monkeypatch.setattr(cdl.subprocess, "run", lambda *a, **k: _CP())
    with pytest.raises(SystemExit):
        cdl._check_deb("fake.deb")


def test_no_raw_disk_access_rule_shipped():
    assert "udev/rules.d" not in (ROOT / "scripts/build.sh").read_text()
    for doc in ("README.md", "README.ru.md", "docs/TECHNICAL.ru.md"):
        assert "usermod" not in (ROOT / doc).read_text()


def test_no_passwordless_polkit_rule_shipped():
    assert not (ROOT / "packaging/90-diskmanager-smart.rules").exists()
    build = (ROOT / "scripts/build.sh").read_text()
    assert "polkit-1/rules.d" not in build
    # the legacy file may only ship as a doc reference for migration
    assert "etc/polkit-1" not in build


def test_postinst_keeps_no_rule_with_commented_yes(sandbox, tmp_path):
    """Rule returning NO, with YES only in a comment, must not be migrated."""
    env, log = sandbox
    rule = _LEGACY_RULE.replace(
        "        return polkit.Result.YES;",
        "        // Previously: return polkit.Result.YES;\n"
        "        return polkit.Result.NO;")
    d = _legacy_rules_dir(tmp_path, rule)
    _postinst_env(env, d)
    assert _run(POSTINST, "configure", env).returncode == 0
    assert (d / "90-diskmanager-smart.rules").exists()


METAINFO = ROOT / "packaging/io.github.solvikit.diskmanager.metainfo.xml"


def test_metainfo_matches_desktop_file_and_version():
    from core.version import APP_VERSION
    root = ET.parse(METAINFO).getroot()
    launchable = root.findtext("launchable")
    assert (ROOT / "packaging" / launchable).is_file()
    assert root.find("releases/release").get("version") == APP_VERSION


def test_metainfo_is_built_from_template():
    """Правка готового файла в обход .in пропадёт при обновлении переводов."""
    def untranslated(path):
        lang = "{http://www.w3.org/XML/1998/namespace}lang"
        return [(e.tag, (e.text or "").strip())
                for e in ET.parse(path).getroot().iter() if lang not in e.attrib]
    assert untranslated(METAINFO) == untranslated(f"{METAINFO}.in")


def test_metainfo_screenshots_exist():
    images = [e.text for e in ET.parse(METAINFO).getroot().iter("image")]
    assert images
    for url in images:
        assert (ROOT / "docs/screenshots" / url.rsplit("/", 1)[1]).is_file(), url


@pytest.mark.skipif(not shutil.which("appstreamcli"), reason="нет appstreamcli")
def test_metainfo_is_valid():
    r = subprocess.run(["appstreamcli", "validate", "--no-net", str(METAINFO)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
