"""Версия поднята после выпуска, и скрипт меняет её сразу везде."""
import datetime
import shutil
import subprocess
from pathlib import Path

import pytest

from core.version import APP_VERSION
from scripts.bump_version import METAINFO, bump, next_version

ROOT = Path(__file__).resolve().parent.parent
FILES = ("core/version.py", "CHANGELOG.md", ".github/ISSUE_TEMPLATE/bug.yml",
         METAINFO, METAINFO + ".in")

# Что попадает к пользователю; документация и тесты номера не требуют.
SHIPPED = ("main.py", "diskmanager-mcp", "core", "ui", "modules", "cli", "config",
           "resources", "locales", "packaging", "scripts", ":!scripts/dev", "requirements.txt")


def test_released_version_is_not_reused():
    """Код изменился после метки vX.Y.Z — нужен новый номер."""
    tag = f"v{APP_VERSION}"
    if not (ROOT / ".git").exists() or subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
            cwd=ROOT, capture_output=True).returncode:
        pytest.skip("текущая версия ещё не выпущена")
    # Без HEAD: незакоммиченные правки тоже считаются.
    changed = subprocess.run(["git", "diff", "--name-only", tag, "--", *SHIPPED], cwd=ROOT,
                             check=True, capture_output=True, text=True).stdout
    assert not changed, (
        f"{tag} уже выпущена, а код изменился: запустите "
        "python3 scripts/bump_version.py patch (или minor/major)")


def test_next_version():
    assert [next_version("1.2.9", p) for p in ("patch", "minor", "major")] == [
        "1.2.10", "1.3.0", "2.0.0"]


@pytest.mark.parametrize("released", [True, False])
def test_bump_changes_every_place(tmp_path, released):
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    new = bump(tmp_path, "minor", released, datetime.date(2030, 1, 2))
    texts = {name: (tmp_path / name).read_text(encoding="utf-8") for name in FILES}
    assert all(new in text for text in texts.values())
    # выпущенная версия остаётся в истории, невыпущенная — переименована
    assert (f"## [{APP_VERSION}]" in texts["CHANGELOG.md"]) is released
    assert (f'version="{APP_VERSION}"' in texts[METAINFO]) is released
