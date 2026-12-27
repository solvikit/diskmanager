#!/usr/bin/env python3
"""Обновить переводы: собрать строки из кода, дополнить .po, собрать .mo.

    python3 scripts/i18n_update.py           # после правки текстов или .po
    python3 scripts/i18n_update.py --check   # ничего не менять, код 1 при пробелах

Нужен msgfmt (пакет gettext). Строки ищем через ast, а не
xgettext: тот теряет вызовы внутри вложенных f-строк Python 3.12.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.i18n import DOMAIN, SOURCE_LANGUAGE, SUPPORTED_LANGUAGES  # noqa: E402

LOCALES = ROOT / "locales"
PACKAGING = ROOT / "packaging"
METAINFO = PACKAGING / "io.github.solvikit.diskmanager.metainfo.xml"
SOURCES = ("main.py", "core", "ui", "modules", "cli")


def _quote(text: str) -> str:
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
    lines = text.split("\n")
    parts = [ln + "\\n" for ln in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    if len(parts) <= 1:
        return f'"{parts[0] if parts else ""}"'
    return '""\n' + "\n".join(f'"{p}"' for p in parts)


def extract() -> dict[str, list[str]]:
    """Строка -> файлы, где она встречается (в порядке появления)."""
    found: dict[str, list[str]] = {}
    for src in SOURCES:
        path = ROOT / src
        for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
            rel = file.relative_to(ROOT).as_posix()
            calls = [n for n in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id in ("_", "N_")]
            for call in sorted(calls, key=lambda n: (n.lineno, n.col_offset)):
                arg = call.args[0] if call.args else None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
                    files = found.setdefault(arg.value, [])
                    if rel not in files:
                        files.append(rel)
    return found


_PLURALS = {
    "en": "nplurals=2; plural=(n != 1);",
    "de": "nplurals=2; plural=(n != 1);",
    "es": "nplurals=2; plural=(n != 1);",
    "it": "nplurals=2; plural=(n != 1);",
    "fr": "nplurals=2; plural=(n>1);",
    "pt_BR": "nplurals=2; plural=(n>1);",
    "tr": "nplurals=2; plural=(n>1);",
    "ru": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 "
          "&& (n%100<10 || n%100>=20) ? 1 : 2);",
    "uk": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 "
          "&& (n%100<10 || n%100>=20) ? 1 : 2);",
    "cs": "nplurals=3; plural=(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2;",
    "pl": "nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 "
          "&& (n%100<12 || n%100>14) ? 1 : 2);",
    "ar": "nplurals=6; plural=(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 "
          "&& n%100<=10 ? 3 : n%100>=11 ? 4 : 5);",
    "ja": "nplurals=1; plural=0;",
    "ko": "nplurals=1; plural=0;",
    "zh_CN": "nplurals=1; plural=0;",
}


def _header(lang: str, revision_date: str) -> str:
    plural = _PLURALS.get(lang, "nplurals=2; plural=(n != 1);")
    return ('msgid ""\nmsgstr ""\n"Project-Id-Version: diskmanager\\n"\n'
            f'"PO-Revision-Date: {revision_date}\\n"\n'
            '"Last-Translator: DiskManager contributors\\n"\n'
            '"Language-Team: community\\n"\n'
            f'"Language: {lang}\\n"\n"MIME-Version: 1.0\\n"\n'
            '"Content-Type: text/plain; charset=UTF-8\\n"\n'
            '"Content-Transfer-Encoding: 8bit\\n"\n'
            f'"Plural-Forms: {plural}\\n"\n\n')


def write_po(path: Path, lang: str, table: dict[str, str],
             strings: dict[str, list[str]]) -> None:
    """Записать .po/.pot; без перевода строка остаётся пустой."""
    from datetime import datetime, timezone
    path.parent.mkdir(parents=True, exist_ok=True)
    body = []
    for msgid, files in strings.items():
        flag = "#, python-brace-format\n" if "{" in msgid else ""
        body.append(f"#: {' '.join(files)}\n{flag}"
                    f"msgid {_quote(msgid)}\nmsgstr {_quote(table.get(msgid, ''))}\n")
    rev = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M%z")
    path.write_text(_header(lang, rev) + "\n".join(body), encoding="utf-8")


def _compile(po: Path, mo: Path) -> None:
    subprocess.run(["msgfmt", "--check-format", "-o", str(mo), str(po)], check=True)


def _build_metainfo() -> None:
    """Описание для каталогов программ: шаблон .in + packaging/po/*.po."""
    subprocess.run(["msgfmt", "--xml", f"--template={METAINFO}.in",
                    "-d", str(PACKAGING / "po"), "-o", str(METAINFO)], check=True)


def read_po(path: Path) -> dict[str, str]:
    """Готовые переводы из .po (без fuzzy и пустых)."""
    import gettext
    import tempfile
    if not path.exists():
        return {}
    with tempfile.NamedTemporaryFile(suffix=".mo") as tmp:
        _compile(path, Path(tmp.name))
        catalog = gettext.GNUTranslations(open(tmp.name, "rb"))
    return {k: v for k, v in catalog._catalog.items() if isinstance(k, str) and k and v}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="только проверить полноту переводов")
    check = parser.parse_args().check
    strings = extract()
    if not check:
        write_po(LOCALES / f"{DOMAIN}.pot", "", {}, strings)
    gaps = 0
    for lang in SUPPORTED_LANGUAGES:
        po = LOCALES / lang / "LC_MESSAGES" / f"{DOMAIN}.po"
        table = read_po(po)
        if lang == SOURCE_LANGUAGE:   # русский текст и есть исходный
            table = {s: table.get(s, s) for s in strings}
        missing = sum(s not in table for s in strings)
        gaps += missing
        print(f"{lang}: {len(strings) - missing} из {len(strings)}")
        if not check:
            write_po(po, lang, table, strings)
            _compile(po, po.with_suffix(".mo"))
    if not check:
        _build_metainfo()
    return 1 if check and gaps else 0


if __name__ == "__main__":
    sys.exit(main())
