"""tests/test_full_check_state.py — файл незавершённой полной проверки (F9).

Покрытие:
  - save -> load -> тот же снимок;
  - load без записи -> None;
  - clear удаляет только свой серийник;
  - запись старше 30 дней -> None и удалена из файла;
  - битый JSON -> None, без падения;
  - два серийника независимы;
  - "running" при загрузке становится "pending" (прогон -> "paused");
  - make_persist — on_persist-мост для FullCheckRunner.
"""

from __future__ import annotations

import json
import time

from core import full_check_state as fcs


SNAPSHOT = {
    "device": "/dev/sda",
    "serial": "S3Z1NB0K",
    "started_at": time.time(),
    "state": "paused",
    "steps": {
        "smart": {"status": "ok", "summary": "ok", "metrics": {}},
        "surface": {"status": "paused", "resume": {"lba": 123456}},
    },
}


def _path(tmp_path):
    return tmp_path / "full_check_state.json"


def test_save_load_roundtrip(tmp_path):
    p = _path(tmp_path)
    fcs.save("S3Z1NB0K", SNAPSHOT, path=p)
    assert fcs.load("S3Z1NB0K", path=p) == SNAPSHOT


def test_load_missing_returns_none(tmp_path):
    assert fcs.load("S3Z1NB0K", path=_path(tmp_path)) is None


def test_clear(tmp_path):
    p = _path(tmp_path)
    fcs.save("S3Z1NB0K", SNAPSHOT, path=p)
    fcs.clear("S3Z1NB0K", path=p)
    assert fcs.load("S3Z1NB0K", path=p) is None
    # повторный clear по пустому файлу не падает
    fcs.clear("S3Z1NB0K", path=p)


def test_stale_record_returns_none_and_removed(tmp_path):
    p = _path(tmp_path)
    fcs.save("S3Z1NB0K", SNAPSHOT, path=p)
    state = json.loads(p.read_text(encoding="utf-8"))
    state["S3Z1NB0K"]["started_at"] = time.time() - fcs.MAX_AGE_S - 1
    p.write_text(json.dumps(state), encoding="utf-8")

    assert fcs.load("S3Z1NB0K", path=p) is None
    assert "S3Z1NB0K" not in json.loads(p.read_text(encoding="utf-8"))


def test_broken_json_returns_none(tmp_path):
    p = _path(tmp_path)
    p.write_text("{not json", encoding="utf-8")
    assert fcs.load("S3Z1NB0K", path=p) is None
    # и после битого файла можно писать
    fcs.save("S3Z1NB0K", SNAPSHOT, path=p)
    assert fcs.load("S3Z1NB0K", path=p) == SNAPSHOT


def test_two_serials_independent(tmp_path):
    p = _path(tmp_path)
    other = dict(SNAPSHOT, device="/dev/sdb", serial="OTHER123")
    fcs.save("S3Z1NB0K", SNAPSHOT, path=p)
    fcs.save("OTHER123", other, path=p)

    assert fcs.load("S3Z1NB0K", path=p) == SNAPSHOT
    assert fcs.load("OTHER123", path=p) == other

    fcs.clear("S3Z1NB0K", path=p)
    assert fcs.load("S3Z1NB0K", path=p) is None
    assert fcs.load("OTHER123", path=p) == other


def test_running_becomes_pending_on_load(tmp_path):
    p = _path(tmp_path)
    crashed = dict(SNAPSHOT, state="running")
    crashed["steps"] = {
        "smart": {"status": "ok", "summary": "ok", "metrics": {}},
        "surface": {"status": "running", "resume": {"lba": 123456}},
    }
    fcs.save("S3Z1NB0K", crashed, path=p)

    loaded = fcs.load("S3Z1NB0K", path=p)
    assert loaded["state"] == "paused"
    assert loaded["steps"]["surface"]["status"] == "pending"
    assert loaded["steps"]["smart"]["status"] == "ok"


def test_normalize_loaded_pure(tmp_path):
    rec = fcs.normalize_loaded({"state": "pausing",
                                "steps": {"a": {"status": "running"}}})
    assert rec["state"] == "paused"
    assert rec["steps"]["a"]["status"] == "pending"


def test_make_persist_saves_runner_snapshot(tmp_path):
    """on_persist-мост: make_persist(serial) -> save(serial, snapshot)."""
    from core.full_check import (
        FullCheckRunner, StepContext, StepStatus,
    )

    class DoneStep:
        key = "smart"
        pause_mode = "between"

        def start(self, ctx, state):
            state.status = StepStatus.OK

        def poll(self, ctx, state):
            pass

        def pause(self, ctx, state):
            pass

        def cancel(self, ctx, state):
            pass

    p = _path(tmp_path)
    ctx = StepContext(device="/dev/sda", serial="S3Z1NB0K", snap=None,
                      run_async=lambda fn, cb: cb(fn()))
    runner = FullCheckRunner([DoneStep()], ctx,
                             on_persist=fcs.make_persist("S3Z1NB0K", path=p))
    assert runner.start(["smart"])

    loaded = fcs.load("S3Z1NB0K", path=p)
    assert loaded is not None
    assert loaded["device"] == "/dev/sda"
    assert loaded["steps"]["smart"]["status"] == "ok"


def test_empty_serial_not_saved(tmp_path):
    """Пустой серийник — общий ключ «дисков без серийника»: запись под ним
    смешала бы LBA продолжения разных устройств — пропускаем."""
    p = tmp_path / "st.json"
    st = {"state": "running", "started_at": 1.0, "steps": {}}
    fcs.save("", st, path=p)
    assert not p.exists()
    assert fcs.load("", path=p) is None
    fcs.clear("", path=p)                       # no-op, не падает
    assert fcs.load("SN1", path=p) is None      # файл всё ещё отсутствует
