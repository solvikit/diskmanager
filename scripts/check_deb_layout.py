#!/usr/bin/env python3
"""Validate a DiskManager staging root or .deb against the packaging contract.

Usage:
    check_deb_layout.py <staging_dir | package.deb>

Checks (fail => exit 1):
  - every file lives under an allowed prefix
  - helper is 0755 and byte-identical expectations hold
  - no /usr/bin GUI payload, no tests/venv/__pycache__/config.ini,
    no docs/ (рабочие заметки)
  - polkit action exec.path matches the installed helper path
  - compiled locales (*.mo) and the copyright file are present
"""

import os
import stat
import subprocess
import sys

ALLOWED_PREFIXES = (
    "/opt/diskmanager/",
    "/usr/bin/diskmanager-cli",
    "/usr/libexec/diskmanager-helper",
    "/usr/libexec/recovery_profile_contract.py",
    "/usr/share/applications/diskmanager.desktop",
    "/usr/share/metainfo/io.github.solvikit.diskmanager.metainfo.xml",
    "/usr/share/polkit-1/actions/org.diskmanager.smartctl.policy",
    "/usr/share/icons/hicolor/scalable/apps/diskmanager.svg",
    "/usr/share/doc/diskmanager/",
    "/usr/lib/systemd/system/diskmanager-drivedb-update.service",
    "/usr/lib/systemd/system/diskmanager-drivedb-update.timer",
    "/etc/logrotate.d/diskmanager",
    "/DEBIAN/",
)

FORBIDDEN_SUBSTR = (
    "__pycache__",
    "/tests/",
    "/venv/",
    "/docs/",
)


def _is_forbidden(path):
    # В /usr/bin разрешён только CLI-симлинк — GUI идёт через .desktop.
    if "/usr/bin/" in path and path != "/usr/bin/diskmanager-cli":
        return True
    return any(bad in path for bad in FORBIDDEN_SUBSTR) or (
        path.endswith("/config.ini") and not path.endswith(".example")
    )


HELPER = "/usr/libexec/diskmanager-helper.py"


def _fail(msg):
    print(f"[layout] FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def _iter_stage(root):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            yield os.path.relpath(full, root), full


def _check_stage(root):
    seen_mo = False
    saw_helper = False
    for rel, full in _iter_stage(root):
        path = "/" + rel
        if _is_forbidden(path) and "/DEBIAN/" not in path:
            _fail(f"forbidden path in package: {path}")
        if not any(path.startswith(p) for p in ALLOWED_PREFIXES):
            _fail(f"path outside allowed prefixes: {path}")
        if path == HELPER:
            saw_helper = True
            mode = stat.S_IMODE(os.lstat(full).st_mode)
            if mode != 0o755:
                _fail(f"helper mode {mode:o} != 0755: {path}")
        if path.endswith(".mo") and "/locales/" in path:
            seen_mo = True
    if not saw_helper:
        _fail("helper not staged at /usr/libexec/diskmanager-helper.py")
    compat = os.path.join(root, "usr/libexec/diskmanager-helper")
    if not (os.path.islink(compat) or os.path.isfile(compat)):
        _fail("compat helper path /usr/libexec/diskmanager-helper missing")
    policy = os.path.join(
        root, "usr/share/polkit-1/actions/org.diskmanager.smartctl.policy")
    text = open(policy, encoding="utf-8").read()
    if 'exec.path">/usr/libexec/diskmanager-helper.py<' not in text:
        _fail("polkit exec.path does not point at the installed helper")
    if not seen_mo:
        _fail("no compiled locales (*.mo) in package")
    if not os.path.isfile(os.path.join(root, "usr/share/doc/diskmanager/copyright")):
        _fail("copyright file missing")
    print("[layout] staging OK")


def _check_deb(deb):
    out = subprocess.run(
        ["dpkg-deb", "-c", deb], capture_output=True, text=True, check=True
    ).stdout
    helper_line = None
    saw_helper = saw_mo = False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0].startswith("d"):
            continue
        mode, owner, path = parts[0], parts[1], parts[5]
        path = "/" + path.lstrip("./")
        if " -> " in line:
            path = path.split(" -> ")[0]
        if _is_forbidden(path):
            _fail(f"forbidden path in .deb: {path}")
        if not any(path.startswith(p) for p in ALLOWED_PREFIXES):
            _fail(f"path outside allowed prefixes: {path}")
        if path == HELPER:
            saw_helper, helper_line = True, (mode, owner)
        if path.endswith(".mo"):
            saw_mo = True
    if not saw_helper:
        _fail("helper missing from .deb")
    if helper_line != ("-rwxr-xr-x", "root/root"):
        _fail(f"helper perms wrong: {helper_line}")
    if not saw_mo:
        _fail("no .mo locales in .deb")
    print("[layout] .deb OK")


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else _fail("usage: check_deb_layout.py <dir|deb>")
    if os.path.isdir(target):
        _check_stage(target)
    else:
        _check_deb(target)


if __name__ == "__main__":
    main()
