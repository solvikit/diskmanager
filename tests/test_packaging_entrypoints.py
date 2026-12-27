"""Команды diskmanager-mcp и diskmanager-cli в пакете: лежат и запускаются."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def stage(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    r = subprocess.run(
        ["bash", str(ROOT / "scripts/build.sh"), "--stage-only", "--out", str(out)],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout
    return out / "staging"


def _run_wrapper(stage, name, *args, cwd, stdin=""):
    """Запускает обёртку из пакета, подменив /opt и python на тестовые."""
    text = (stage / "opt/diskmanager/bin" / name).read_text(encoding="utf-8")
    assert "/usr/bin/python3 /opt/diskmanager/" in text
    script = cwd / name
    script.write_text(
        text.replace("/usr/bin/python3", f"'{sys.executable}'")
            .replace("/opt/diskmanager/", f"{stage}/opt/diskmanager/"),
        encoding="utf-8")
    env = {**os.environ, "HOME": str(cwd), "XDG_DATA_HOME": str(cwd / "data"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPATH", None)
    env.pop("XDG_CONFIG_HOME", None)
    return subprocess.run(["sh", str(script), *args], cwd=cwd, env=env,
                          input=stdin, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("name", ["diskmanager-gui", "diskmanager-mcp", "diskmanager-cli"])
def test_wrapper_is_shipped_and_executable(stage, name):
    path = stage / "opt/diskmanager/bin" / name
    assert stat.S_IMODE(path.stat().st_mode) == 0o755


def test_cli_wrapper_runs_from_any_directory(stage, tmp_path):
    r = _run_wrapper(stage, "diskmanager-cli", "--help", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "diskmanager-cli" in r.stdout


def test_cli_wrapper_keeps_working_directory(stage):
    # export --output bundle.zip должен писать в папку пользователя, не в /opt
    text = (stage / "opt/diskmanager/bin/diskmanager-cli").read_text(encoding="utf-8")
    assert "cd " not in text


def test_mcp_wrapper_answers_initialize(stage, tmp_path):
    req = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
           "params": {"protocolVersion": "2024-11-05"}}
    r = _run_wrapper(stage, "diskmanager-mcp", "--transport", "stdio",
                     cwd=tmp_path, stdin=json.dumps(req) + "\n")
    assert r.returncode == 0, r.stderr
    reply = json.loads(r.stdout.splitlines()[0])
    assert reply["result"]["serverInfo"]["name"] == "diskmanager-mcp"


def test_client_config_example_points_to_installed_command():
    cfg = json.loads((ROOT / "docs/mcp_client_config.json").read_text(encoding="utf-8"))
    for server in cfg["mcpServers"].values():
        assert server["command"] == "/opt/diskmanager/bin/diskmanager-mcp"


def test_user_help_is_shipped_where_the_app_reads_it(stage):
    # ui/views/help_view.py читает <корень>/resources/help/<язык>.md
    from core.i18n import SUPPORTED_LANGUAGES
    shipped = stage / "opt/diskmanager/resources/help"
    assert {p.stem for p in shipped.glob("*.md")} == set(SUPPORTED_LANGUAGES)
    assert (shipped / "ru.md").read_bytes() == (ROOT / "resources/help/ru.md").read_bytes()
    for lang in SUPPORTED_LANGUAGES:
        assert len(list((shipped / "images" / lang).glob("*.png"))) == 2


def test_packaged_mcp_reads_ai_switch_from_home(stage, tmp_path):
    cfg = tmp_path / ".config/diskmanager/config.ini"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("[ui]\nfirst_run_done = True\n[mcp]\nenabled = True\n", encoding="utf-8")
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    r = _run_wrapper(stage, "diskmanager-mcp", cwd=tmp_path, stdin=json.dumps(req) + "\n")
    tools = json.loads(r.stdout.splitlines()[0])["result"]["tools"]
    assert "get_attached_disks" in [t["name"] for t in tools]


def test_gui_module_imports_from_package(stage, tmp_path):
    # Пакет без scripts/recovery_profile_contract.py падал при запуске окна
    app = stage / "opt/diskmanager"
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": str(app)}
    r = subprocess.run([sys.executable, "-c", "import main; print(main.__file__)"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith(str(app / "main.py"))
    assert (app / "config/smart_thresholds.json").is_file()
