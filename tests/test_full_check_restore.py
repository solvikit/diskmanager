"""tests/test_full_check_restore.py — незаконченная полная проверка (F9/6.7).

- снимок прогона восстанавливается в новом раннере: готовое не повторяется;
- файл очищается на FINISHED/STOPPED;
- «Продолжить» повторяет шаги с ошибкой и сохраняет готовые результаты;
- экран: первый прогон идёт по выбранному диску, баннер, возврат на экран;
- проверка поверхности: место продолжения берётся только при продолжении.
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv)

from core import full_check_state as fcs
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.full_check import (
    AvailabilityContext, FullCheckRunner, RunState, StepContext, StepState,
    StepStatus,
)
import ui.views.full_check_view as mod


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(fcs, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(
        mod.device_capabilities, "detect",
        lambda *a, **kw: SimpleNamespace(surface_scan=None, kind="hdd"))
    monkeypatch.setattr(mod.SurfaceScanPanel, "check_status",
                        lambda self: None)


class Step:
    def __init__(self, key, mode="between", result=StepStatus.OK, polls=1):
        self.key, self.pause_mode = key, mode
        self.result, self.polls = result, polls
        self.resumes = []

    def start(self, ctx, state):
        self.resumes.append(dict(state.resume))
        self.left = self.polls

    def poll(self, ctx, state):
        self.left -= 1
        if self.left <= 0:
            state.status = self.result
            state.summary = "готово"

    def pause(self, ctx, state):
        state.resume = {"lba": 777}

    def cancel(self, ctx, state):
        pass


def _runner(*steps, serial="SN1", record=None, now=time.time):
    ctx = StepContext(device="/dev/sda", serial=serial, snap=None,
                      run_async=lambda fn, cb: cb(fn()), now=now)
    return FullCheckRunner(list(steps), ctx, record=record,
                           on_persist=fcs.make_persist(serial))


def _finish(runner):
    for _ in range(50):
        if runner.state in (RunState.FINISHED, RunState.STOPPED):
            return
        runner.tick()


# -- раннер и файл состояния ------------------------------------------------

def test_restore_keeps_done_and_resumes_paused_step():
    r1 = _runner(Step("a", result=StepStatus.WARN),
                 Step("s", mode="resume", polls=99), Step("b"), Step("x"))
    r1.start(["a", "s", "b"])
    r1.tick()
    assert r1.pause() and r1.state == RunState.PAUSED

    a, s, b, x = Step("a"), Step("s", mode="resume"), Step("b"), Step("x")
    r2 = _runner(a, s, b, x)
    assert r2.restore(fcs.load("SN1"))
    assert r2.state == RunState.PAUSED
    assert r2.states["a"].status == StepStatus.WARN
    assert r2.states["x"].status == StepStatus.SKIPPED
    assert r2.started_at == r1.started_at
    assert r2.resume()
    _finish(r2)
    assert a.resumes == [] and x.resumes == []
    assert s.resumes == [{"lba": 777}]
    assert len(b.resumes) == 1
    assert r2.verdict() == "attention"


def test_restore_after_crash_marks_running_surface_as_continued():
    r1 = _runner(Step("s", mode="resume", polls=99))
    r1.start(["s"])                      # программа упала посреди шага
    s = Step("s", mode="resume")
    r2 = _runner(s)
    assert r2.restore(fcs.load("SN1"))
    r2.resume()
    r2.tick()
    assert s.resumes and s.resumes[0]["since"] == r1.states["s"].started_at


def test_restore_unavailable_step_is_not_reported_as_ok():
    r1 = _runner(Step("a"), Step("s", mode="resume", polls=99))
    r1.start(["a", "s"])
    r1.tick()
    r1.pause()
    r2 = _runner(Step("a"), Step("s", mode="resume"))
    r2.states["s"].status = StepStatus.UNAVAILABLE
    assert r2.restore(fcs.load("SN1"))
    r2.resume()
    _finish(r2)
    assert r2.verdict() == "incomplete"


def test_restore_rejects_garbage():
    for bad in ({}, {"steps": []}, {"steps": {"a": 1}}, {"steps": {"zz": {}}}):
        r = _runner(Step("a"))
        assert not r.restore(bad)
        assert r.state == RunState.IDLE


@pytest.mark.parametrize("how", ["finish", "stop"])
def test_state_cleared_when_run_ends(how):
    r = _runner(Step("a"), Step("b", polls=99 if how == "stop" else 1))
    r.start(["a", "b"])
    r.tick()
    assert fcs.load("SN1") is not None
    r.stop() if how == "stop" else _finish(r)
    assert fcs.load("SN1") is None


def test_continue_retries_error_and_keeps_results():
    records = []
    clock = [1000.0]
    a = Step("a", result=StepStatus.WARN)
    b = Step("b", result=StepStatus.ERROR)
    r = _runner(a, b, now=lambda: clock[0],
                record=lambda *args, **kw: records.append(kw) or True)
    r.start(["a", "b"])
    clock[0] += 10
    _finish(r)
    assert r.verdict() == "incomplete"
    clock[0] += 5000                     # простой не входит в длительность
    b.result = StepStatus.OK
    assert r.continue_run(["a", "b"])
    clock[0] += 10
    _finish(r)
    assert len(a.resumes) == 1 and len(b.resumes) == 2
    assert r.verdict() == "attention"
    # итог продолжения — отдельная запись: иначе история осталась бы «прервано»
    assert records[0]["dedupe_key"] != records[1]["dedupe_key"]
    assert records[1]["metrics"]["duration_s"] == 20


# -- экран --------------------------------------------------------------------

def _view(host=None, disks=("/dev/sda",), serials=None, hist=None):
    store = DeviceStateStore()
    for i, d in enumerate(disks):
        serial = (serials or {}).get(d, f"S{i + 1}")
        store._devices[d] = DeviceSnapshot(
            path=d, serial=serial, model="M", health_status="Good",
            device_type="HDD")
    av = AvailabilityContext(
        is_system_disk=lambda s: False, is_removable=lambda s: False,
        supports_selftest=lambda s: True, benchmark_target=lambda s: (True, ""),
        gatekeeper=lambda h, t: SimpleNamespace(verdict=None))
    view = mod.FullCheckView(store, hist, None, host, availability_ctx=av)
    view._confirm_before_run = lambda keys: True
    return view


def test_runner_targets_selected_disk():
    host = SimpleNamespace()
    v = _view(host, disks=("/dev/sda", "/dev/sdb"))
    v.set_device("/dev/sda")
    assert (v.runner.ctx.device, v.runner.ctx.serial) == ("/dev/sda", "S1")
    assert v.runner.on_persist is not None
    v.set_device("/dev/sdb")
    assert (v.runner.ctx.device, v.runner.ctx.serial) == ("/dev/sdb", "S2")
    assert v._device == "/dev/sdb" and "sdb" in v._title.text()
    assert host.full_check_runner is v.runner


def test_serial_arriving_later_reaches_runner():
    v = _view(serials={"/dev/sda": ""})
    v.set_device("/dev/sda")
    assert v.runner.on_persist is None
    v._on_device_updated(DeviceSnapshot(path="/dev/sda", serial="LATE"))
    assert v.runner.ctx.serial == "LATE"
    assert v.runner.on_persist is not None


def _save_unfinished(serial="S1"):
    fcs.save(serial, {
        "device": "/dev/sda", "serial": serial, "started_at": time.time(),
        "state": "paused", "selected": ["smart", "surface"],
        "steps": {"smart": {"status": "ok", "summary": "хорошо"},
                  "surface": {"status": "paused", "resume": {"lba": 4096},
                              "progress": 30}}})


def _wait_marks(view):
    """Дождаться CallWorker'а съёма меток носителя (старт/продолжение)."""
    from PyQt6.QtWidgets import QApplication
    for w in list(getattr(view, "_workers", [])):
        w.wait(5000)
    QApplication.processEvents()


def test_banner_offers_continue(monkeypatch):
    _save_unfinished()
    v = _view()
    v.set_device("/dev/sda")
    assert not v.unfinished_box.isHidden()
    assert "не закончена" in v.unfinished_label.text()
    # пока выбор не сделан, новый прогон не затирает незаконченный
    assert not v.btn_start.isEnabled()
    assert v.step_rows["smart"].only_button.isHidden()
    seen = []
    monkeypatch.setattr(v.surface_panel, "start_scan",
                        lambda lba=None, **kw: seen.append(lba))
    v.btn_unfinished_continue.click()
    _wait_marks(v)                # метки снимаются до продолжения прогона
    assert seen == [4096]
    assert v.unfinished_box.isHidden()
    assert v.runner.states["smart"].status == StepStatus.OK


def test_banner_start_over_clears_record():
    _save_unfinished()
    v = _view()
    v.set_device("/dev/sda")
    v.btn_unfinished_discard.click()
    assert fcs.load("S1") is None
    assert v.unfinished_box.isHidden() and v.btn_start.isEnabled()
    assert v.runner.state == RunState.IDLE


def test_no_banner_without_record():
    v = _view()
    v.set_device("/dev/sda")
    assert v.unfinished_box.isHidden() and v.btn_start.isEnabled()


def test_reopening_screen_does_not_reset_running_scan():
    v = _view()
    v.set_device("/dev/sda")
    v.runner.states["surface"].status = StepStatus.RUNNING
    v.runner.state = RunState.RUNNING
    v.surface_panel._scan_running = True
    v.set_device("/dev/sda")             # ушли в другой раздел и вернулись
    assert v.surface_panel.is_running()


def test_last_report_not_taken_from_other_disk():
    hist = SimpleNamespace(
        all_checks=lambda **kw: [{"id": 5, "serial": "OTHER"}],
        error_events=lambda d: [])
    v = _view(serials={"/dev/sda": ""}, hist=hist)
    v.set_device("/dev/sda")
    assert v._last_check_row() is None


def test_warning_mentions_password_for_selftest():
    from ui.widgets.full_check_warning import FullCheckWarningDialog
    inh = SimpleNamespace(available=lambda: True)
    dlg = FullCheckWarningDialog(step_keys=["selftest_short"], is_laptop=False,
                                 sleep_inhibitor=inh)
    assert any("пароль" in t for t in dlg.warning_items)
    dlg = FullCheckWarningDialog(step_keys=["latency"], is_laptop=False,
                                 sleep_inhibitor=inh)
    assert not any("пароль" in t for t in dlg.warning_items)


# -- проверка поверхности -----------------------------------------------------

class Panel:
    def __init__(self, resume=None, running=False, can_stop=False,
                 finished=False, touched=False):
        self.started, self.stopped = [], 0
        self._r, self._running, self._can = resume, running, can_stop
        self._f, self._t = finished, touched

    def start_scan(self, lba=None, *, confirm=True):
        self.started.append(lba)
        self._running = True

    def stop_scan(self):
        self.stopped += 1

    def can_stop(self):
        return self._can

    stopping = False

    def is_stopping(self):
        return self.stopping

    def result_touched_since(self, ts):
        return self._t

    def resume_point(self):
        return self._r

    def progress_percent(self):
        return 40

    def is_running(self):
        return self._running

    def is_finished(self):
        return self._f


def _st(**resume):
    return StepState(key="surface", status=StepStatus.RUNNING, resume=resume)


def test_new_surface_check_ignores_old_interrupted_file():
    p = Panel(resume=5000)
    mod.SurfaceStep(p).start(None, _st())
    assert p.started == [None]


def test_surface_after_crash_uses_result_file():
    p = Panel(resume=5000, touched=True)
    mod.SurfaceStep(p).start(None, _st(since=1.0, lba=100))
    assert p.started == [5000]
    old = Panel(resume=5000, touched=False)     # файл от прежней проверки
    mod.SurfaceStep(old).start(None, _st(since=1.0))
    assert old.started == [None]


def test_surface_attaches_to_scan_that_kept_running():
    p = Panel(running=True, can_stop=True)
    st = _st(since=1.0)
    mod.SurfaceStep(p).start(None, st)
    assert p.started == [] and st.status == StepStatus.RUNNING


def test_surface_takes_result_finished_while_app_was_closed():
    p = Panel(finished=True, touched=True)
    mod.SurfaceStep(p).start(None, _st(since=1.0))
    assert p.started == []


def test_surface_pause_before_scan_confirmed_is_refused():
    r = _runner(mod.SurfaceStep(Panel(running=True, can_stop=False)))
    r.start(["surface"])
    r.pause()
    assert r.state == RunState.RUNNING           # не «пауза» при живом скане


@pytest.mark.parametrize("stop_worked", [True, False])
def test_surface_quick_resume_waits_for_stop(stop_worked):
    """«Пауза» и сразу «Продолжить»: остановка ещё идёт — не ошибка."""
    p = Panel(resume=5000, running=True, can_stop=True)
    r = _runner(mod.SurfaceStep(p))
    r.start(["surface"])
    p.started.clear()
    r.pause()
    p.stopping = True
    r.resume()
    r.tick()
    assert p.started == [] and r.state == RunState.RUNNING
    p.stopping = False
    p._can = p._running = not stop_worked
    r.tick()
    assert r.states["surface"].status == StepStatus.RUNNING
    # остановился — продолжаем с места; не остановился — следим за ним же
    assert p.started == ([5000] if stop_worked else [])


def test_surface_error_keeps_place():
    p = Panel(resume=5000)
    st = _st()
    mod.SurfaceStep(p).poll(None, st)
    assert st.status == StepStatus.ERROR and st.resume == {"lba": 5000}
