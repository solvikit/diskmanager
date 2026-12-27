import core.components as components
from core.components import build_components


def test_every_dependency_explains_user_features():
    comps = build_components()
    assert comps, "реестр пуст"
    for c in comps:
        assert c.title and c.purpose, c.id
        assert c.sections, f"{c.id}: не указано, какие разделы без него не работают"
        assert c.updated_by in ("system", "app", "timer", "manual"), c.id


def test_smartctl_is_required_for_summary():
    smart = next(c for c in build_components() if c.id == "smartctl")
    assert "Сводка" in smart.sections and smart.required


def test_ollama_component_optional_and_manual():
    c = next(c for c in build_components() if c.id == "ollama")
    assert not c.required and c.updated_by == "manual"
    assert "ИИ" in c.title


def test_drivedb_reports_manual_without_timer():
    assert components._drivedb_updated_by(lambda _unit: False) == "manual"
    assert components._drivedb_updated_by(lambda _unit: True) == "timer"


def test_timer_active_checks_active_state(monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setattr(components.shutil, "which", lambda _c: "/bin/systemctl")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout="active\n")

    monkeypatch.setattr(components.subprocess, "run", fake_run)
    assert components._timer_active("diskmanager-drivedb-update.timer") is True
    assert calls == [["systemctl", "is-active", "diskmanager-drivedb-update.timer"]]

    # таймер включён, но остановлен — автообновления нет
    monkeypatch.setattr(components.subprocess, "run",
                        lambda cmd, **kw: MagicMock(returncode=0, stdout="inactive\n"))
    assert components._timer_active("u.timer") is False
    # systemctl вернул ошибку (юнита нет)
    monkeypatch.setattr(components.subprocess, "run",
                        lambda cmd, **kw: MagicMock(returncode=3, stdout="unknown\n"))
    assert components._timer_active("u.timer") is False
    # нет systemctl вообще
    monkeypatch.setattr(components.shutil, "which", lambda _c: None)
    assert components._timer_active("u.timer") is False


def test_dbs_report_missing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(components, "DRIVEDB_PATHS", (tmp_path / "drivedb.h",))
    comps = {c.id: c for c in build_components()}
    assert comps["drivedb"].installed is False
    (tmp_path / "drivedb.h").touch()
    comps = {c.id: c for c in build_components()}
    assert comps["drivedb"].installed is True
