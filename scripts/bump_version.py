#!/usr/bin/env python3
"""Поднять версию сразу везде: код, CHANGELOG, metainfo, шаблон бага.

    python3 scripts/bump_version.py patch   # только исправления
    python3 scripts/bump_version.py minor   # новая функция
    python3 scripts/bump_version.py major   # ломающее изменение

Текущая версия ещё не выпущена (нет метки vX.Y.Z) — её раздел в CHANGELOG
переименуется; выпущена — появится новый. Метку и коммит скрипт не делает.
"""
from __future__ import annotations

import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METAINFO = "packaging/io.github.solvikit.diskmanager.metainfo.xml"


def next_version(current: str, part: str) -> str:
    major, minor, patch = map(int, current.split("."))
    return {"major": f"{major + 1}.0.0", "minor": f"{major}.{minor + 1}.0",
            "patch": f"{major}.{minor}.{patch + 1}"}[part]


def bump(root: Path, part: str, released: bool, today: datetime.date) -> str:
    code = (root / "core/version.py").read_text(encoding="utf-8")
    old = re.search(r'^APP_VERSION = "(\d+\.\d+\.\d+)"$', code, re.M).group(1)
    new = next_version(old, part)
    heading = f"## [{new}] — {today:%Y-%m}-XX\n"
    release = f'    <release version="{new}" date="{today}"/>\n'
    old_heading = rf"^## \[{re.escape(old)}\].*\n"
    old_release = rf'^ *<release version="{re.escape(old)}".*\n'
    edits = [
        ("core/version.py", rf'^APP_VERSION = "{re.escape(old)}"$', f'APP_VERSION = "{new}"'),
        (".github/ISSUE_TEMPLATE/bug.yml", rf'placeholder: "{re.escape(old)}"',
         f'placeholder: "{new}"'),
        ("CHANGELOG.md", old_heading, heading + (r"\n\g<0>" if released else "")),
        (METAINFO, old_release, release + (r"\g<0>" if released else "")),
        (METAINFO + ".in", old_release, release + (r"\g<0>" if released else "")),
    ]
    # Сначала проверить все файлы, потом писать: версия не меняется наполовину.
    ready = []
    for name, pattern, repl in edits:
        text, count = re.subn(pattern, repl, (root / name).read_text(encoding="utf-8"), flags=re.M)
        if count != 1:
            raise SystemExit(f"{name}: версия {old} найдена {count} раз, ожидался 1")
        ready.append((root / name, text))
    for path, text in ready:
        path.write_text(text, encoding="utf-8")
    return new


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("patch", "minor", "major"):
        print(__doc__, file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    from core.version import APP_VERSION
    released = bool(subprocess.run(["git", "tag", "-l", f"v{APP_VERSION}"], cwd=ROOT,
                                   check=True, capture_output=True, text=True).stdout.strip())
    new = bump(ROOT, sys.argv[1], released, datetime.date.today())
    print(f"{APP_VERSION} → {new}. Опишите изменения в CHANGELOG.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
