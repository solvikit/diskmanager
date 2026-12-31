"""tests/test_full_check_view.py — экран «Полная проверка» (F7).

Покрытие (по docs/FULL_CHECK_PLAN.md, задача F7):
  - набор строк по умолчанию: лёгкие шаги отмечены, тяжёлые нет;
  - Bad-диск: surface недоступен с причиной + кнопка «Скопировать данные»;
  - кнопки нижней панели по каждому состоянию раннера (фейковые шаги);
  - «Только этот» запускает один шаг;
  - галочки блокируются после старта;
  - итоговый экран для каждого verdict (ok/attention/problem/incomplete);
  - адаптер SurfaceStep: start/poll/pause через панель скана.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _isolated_fc_state(tmp_path, monkeypatch):
    """on_persist раннера не должен писать в настоящий ~/.local/share."""
    from core import full_check_state as fcs

    monkeypatch.setattr(fcs, "STATE_PATH", tmp_path / "full_check_state.json")


# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------

class FakeStep:
    """Шаг-заглушка: завершается после polls_to_finish вызовов poll()."""

    def __init__(self, key, pause_mode="between", polls_to_finish=1,
                 result_status=None):
        from core.full_check import StepStatus

        self.key = key
        self.pause_mode = pause_mode
        self.polls_to_finish = polls_to_finish
        self.result_status = result_status or StepStatus.OK
        self.started = 0
        self.polled = 0
        self.paused = 0
        self.cancelled = 0

    def start(self, ctx, state):
        self.started += 1

    def poll(self, ctx, state):
        self.polled += 1
        state.progress = min(100, int(self.polled / self.polls_to_finish * 100))
        if self.polled >= self.polls_to_finish:
            state.status = self.result_status
            state.summary = "готово"

    def pause(self, ctx, state):
        self.paused += 1

    def cancel(self, ctx, state):
        self.cancelled += 1


def _runner(keys, **step_kw):
    """FullCheckRunner на фейковых шагах, синхронный run_async."""
    from core.full_check import FullCheckRunner, StepContext

    steps = [FakeStep(k, **step_kw.get(k, {})) for k in keys]
    ctx = StepContext(device="/dev/sda", serial="SN1", snap=None,
                      run_async=lambda fn, cb: cb(fn()))
    return FullCheckRunner(steps, ctx), steps


def _av_ctx():
    """AvailabilityContext без реальных обращений к sysfs/proc/mounts."""
    from core.full_check import AvailabilityContext

    return AvailabilityContext(
        is_system_disk=lambda snap: False,
        is_removable=lambda snap: False,
        supports_selftest=lambda snap: True,
        benchmark_target=lambda snap: (True, ""),
        gatekeeper=lambda health, title: SimpleNamespace(verdict=None),
    )


def _make_view(snap_fields=None, host=None, runner=None, monkeypatch=None,
               history_store=None):
    import ui.views.full_check_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    if monkeypatch is not None:
        monkeypatch.setattr(
            mod.device_capabilities, "detect",
            lambda *a, **kw: SimpleNamespace(surface_scan=None, kind="hdd"))
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", **(snap_fields or {}))
    if runner is not None:
        host = host if host is not None else SimpleNamespace()
        host.full_check_runner = runner
    view = mod.FullCheckView(store, history_store, None, host,
                             availability_ctx=_av_ctx())
    # Окно «Перед проверкой» (F8) в тестах не показываем — exec() блокирует.
    view._confirm_before_run = lambda keys: True
    view.set_device("/dev/sda")
    return view


def _finish(runner, limit=50):
    """Крутить tick() до терминального состояния."""
    from core.full_check import RunState

    for _ in range(limit):
        if runner.state in (RunState.FINISHED, RunState.STOPPED):
            break
        runner.tick()


# ---------------------------------------------------------------------------
# Набор строк по умолчанию
# ---------------------------------------------------------------------------

def test_default_rows_checked(monkeypatch):
    view = _make_view(
        {"health_status": "Good", "model": "WD Blue", "device_type": "HDD"},
        monkeypatch=monkeypatch)
    rows = view.step_rows
    checked = {k for k, r in rows.items() if r.checkbox.isChecked()}
    assert {"smart", "error_log", "kernel_log", "latency",
            "selftest_short", "prognosis"} <= checked
    assert not rows["surface"].checkbox.isChecked()
    assert not rows["selftest_long"].checkbox.isChecked()
    # Пояснения у тяжёлых шагов видны, у лёгких — нет.
    assert not rows["surface"].explain_label.isHidden()
    assert not rows["selftest_long"].explain_label.isHidden()
    assert rows["smart"].explain_label.isHidden()


def test_surface_panel_embedded_and_buttons_hidden(monkeypatch):
    view = _make_view({"health_status": "Good"}, monkeypatch=monkeypatch)
    assert view.surface_panel is not None
    # Управление сканом идёт снизу экрана — свои кнопки панели скрыты.
    assert view.surface_panel._btn_scan_start.isHidden()
    assert view.surface_panel._btn_scan_stop.isHidden()


# ---------------------------------------------------------------------------
# Bad-диск: surface недоступен + «Скопировать данные»
# ---------------------------------------------------------------------------

def test_bad_disk_blocks_heavy_and_offers_safe_copy(monkeypatch):
    from core.full_check import StepStatus

    view = _make_view({"health_status": "Bad"}, monkeypatch=monkeypatch)
    row = view.step_rows["surface"]
    assert not row.checkbox.isEnabled()
    assert not row.reason_label.isHidden()
    assert row.reason_label.text()
    assert view.runner.states["surface"].status == StepStatus.UNAVAILABLE
    # Кнопка «Скопировать данные» ведёт в мастер копирования.
    assert not view.btn_safe_copy.isHidden()
    seen = []
    view.safe_copy_requested.connect(seen.append)
    view.btn_safe_copy.click()
    assert seen == ["/dev/sda"]


# ---------------------------------------------------------------------------
# Кнопки нижней панели по состояниям раннера
# ---------------------------------------------------------------------------

def test_buttons_per_runner_state(monkeypatch):
    from core.full_check import RunState

    runner, _steps = _runner(["a", "b"])
    view = _make_view({"health_status": "Good"}, runner=runner,
                      monkeypatch=monkeypatch, history_store=object())
    v = view

    runner.state = RunState.IDLE
    v._update_buttons()
    assert not v.btn_start.isHidden() and v.btn_start.isEnabled()
    assert v.btn_pause.isHidden()
    assert v.btn_stop.isHidden()
    assert v.btn_again.isHidden()
    assert v.btn_report.isHidden()
    assert v.btn_history.isHidden()

    runner.state = RunState.RUNNING
    v._update_buttons()
    assert v.btn_start.isHidden()
    assert not v.btn_pause.isHidden() and v.btn_pause.isEnabled()
    assert not v.btn_stop.isHidden()

    runner.state = RunState.PAUSING
    v._update_buttons()
    assert not v.btn_pause.isHidden() and not v.btn_pause.isEnabled()
    assert not v.btn_stop.isHidden()

    runner.state = RunState.PAUSED
    v._update_buttons()
    assert not v.btn_pause.isHidden() and v.btn_pause.isEnabled()
    assert not v.btn_stop.isHidden()

    for st in (RunState.FINISHED, RunState.STOPPED):
        runner.state = st
        v._update_buttons()
        assert v.btn_start.isHidden()
        assert v.btn_pause.isHidden()
        assert v.btn_stop.isHidden()
        assert not v.btn_again.isHidden()
        assert not v.btn_report.isHidden()
        assert not v.btn_history.isHidden()


def test_pausing_shows_hint(monkeypatch):
    from core.full_check import RunState

    runner, _ = _runner(["a"])
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    runner.state = RunState.PAUSING
    view._refresh()
    assert "доделываю" in view.remaining_label.text().lower()


# ---------------------------------------------------------------------------
# «Только этот» и блокировка галочек
# ---------------------------------------------------------------------------

def _wait_marks(view):
    """Дождаться воркера съёма меток носителя и доставки done-сигнала."""
    from PyQt6.QtWidgets import QApplication
    for w in list(getattr(view, "_workers", [])):
        w.wait(5000)
    QApplication.processEvents()

def test_only_this_starts_single_step(monkeypatch):
    from core.full_check import RunState

    runner, steps = _runner(["a", "b", "c"])
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    view.step_rows["b"].only_button.click()
    _wait_marks(view)   # метки носителя снимаются в CallWorker до старта
    assert runner.state == RunState.RUNNING
    _finish(runner)
    assert steps[0].started == 0
    assert steps[1].started == 1
    assert steps[2].started == 0
    assert runner.state == RunState.FINISHED


def test_checkboxes_locked_after_start(monkeypatch):
    from core.full_check import RunState

    runner, _ = _runner(["a", "b"],
                        a={"polls_to_finish": 100}, b={"polls_to_finish": 1})
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    view.btn_start.click()
    _wait_marks(view)   # метки носителя снимаются в CallWorker до старта
    assert runner.state == RunState.RUNNING
    for row in view.step_rows.values():
        assert not row.checkbox.isEnabled()
        assert row.only_button.isHidden() or not row.only_button.isEnabled()


# ---------------------------------------------------------------------------
# Итоговый экран по каждому verdict
# ---------------------------------------------------------------------------

def _finished_view(monkeypatch, **step_kw):
    runner, steps = _runner(list(step_kw) or ["a"], **step_kw)
    keys = [s.key for s in steps]
    runner.start(keys)
    _finish(runner)
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    view._refresh()
    return view, runner


def test_verdict_ok(monkeypatch):
    from core.full_check import StepStatus

    view, runner = _finished_view(monkeypatch)
    assert runner.verdict() == "ok"
    assert "в порядке" in view.verdict_label.text().lower()
    assert not view.verdict_box.isHidden()


def test_verdict_attention(monkeypatch):
    from core.full_check import StepStatus

    view, runner = _finished_view(
        monkeypatch, a={}, b={"result_status": StepStatus.WARN})
    assert runner.verdict() == "attention"
    assert "замечания" in view.verdict_label.text().lower()


def test_verdict_problem(monkeypatch):
    from core.full_check import StepStatus

    view, runner = _finished_view(
        monkeypatch, a={}, b={"result_status": StepStatus.FAIL})
    assert runner.verdict() == "problem"
    assert "скопир" in view.verdict_label.text().lower()
    # Под заголовком — строка по проблемному шагу.
    assert "готово" in view.verdict_details.text()


def test_verdict_incomplete(monkeypatch):
    from core.full_check import RunState

    runner, _ = _runner(["a", "b"], a={"polls_to_finish": 1},
                        b={"polls_to_finish": 100})
    runner.start(["a", "b"])
    runner.tick()                     # a завершён, b запущен
    assert runner.stop()
    assert runner.state == RunState.STOPPED
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    view._refresh()
    assert "не закончена" in view.verdict_label.text().lower()


# ---------------------------------------------------------------------------
# Пауза/продолжение/остановка через кнопки
# ---------------------------------------------------------------------------

def test_pause_resume_stop_buttons(monkeypatch):
    from core.full_check import RunState

    runner, steps = _runner(["a"], a={"pause_mode": "resume",
                                      "polls_to_finish": 100})
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    runner.start(["a"])
    view._refresh()
    view.btn_pause.click()
    assert runner.state == RunState.PAUSED
    assert steps[0].paused == 1
    view._refresh()
    view.btn_pause.click()            # «Продолжить»
    assert runner.state == RunState.RUNNING
    view._refresh()
    view.btn_stop.click()
    assert runner.state == RunState.STOPPED
    assert steps[0].cancelled == 1


def test_again_resets_to_idle(monkeypatch):
    from core.full_check import RunState

    runner, _ = _runner(["a"])
    runner.start(["a"])
    _finish(runner)
    assert runner.state == RunState.FINISHED
    view = _make_view({}, runner=runner, monkeypatch=monkeypatch)
    view._refresh()
    view.btn_again.click()
    assert runner.state == RunState.IDLE


def test_history_button_emits_device(monkeypatch):
    view = _make_view({}, monkeypatch=monkeypatch)
    seen = []
    view.history_requested.connect(seen.append)
    view.btn_history.click()
    assert seen == ["/dev/sda"]


def test_back_button_emits(monkeypatch):
    view = _make_view({}, monkeypatch=monkeypatch)
    seen = []
    view.back_requested.connect(lambda: seen.append(True))
    view.btn_back.click()
    assert seen == [True]


# ---------------------------------------------------------------------------
# SurfaceStep — адаптер панели скана
# ---------------------------------------------------------------------------

class FakePanel:
    def __init__(self):
        self.started_with = []
        self.stopped = 0
        self._progress = 0
        self._finished = False
        self._running = False
        self._resume = None
        self._summary = {"bad": 0, "slow": 0, "total_blocks": 0,
                         "done_blocks": 0}

    def check_status(self):
        self.status_polls = getattr(self, "status_polls", 0) + 1

    def start_scan(self, lba, *, confirm=True):
        self.started_with.append(lba)
        self._running = True

    def stop_scan(self):
        self.stopped += 1
        self._running = False

    def resume_point(self):
        return self._resume

    def progress_percent(self):
        return self._progress

    def is_finished(self):
        return self._finished

    def is_running(self):
        return self._running

    can_stop = is_running

    def is_stopping(self):
        return False

    def result_summary(self):
        return dict(self._summary)


def _ctx():
    from core.full_check import StepContext

    return StepContext(device="/dev/sda", serial="SN1", snap=None,
                       run_async=lambda fn, cb: cb(fn()))


def test_surface_step_start_poll_pause(monkeypatch):
    from core.full_check import StepState, StepStatus
    import ui.views.full_check_view as mod

    panel = FakePanel()
    step = mod.SurfaceStep(panel)
    st = StepState(key="surface", resume={"lba": 777})
    st.status = StepStatus.RUNNING      # раннер ставит RUNNING до start()
    step.start(_ctx(), st)
    assert panel.started_with == [777]

    panel._progress = 40
    step.poll(_ctx(), st)
    assert st.progress == 40
    assert st.status == StepStatus.RUNNING

    panel._finished = True
    panel._summary = {"bad": 3, "slow": 1, "total_blocks": 100,
                      "done_blocks": 100}
    step.poll(_ctx(), st)
    assert st.status == StepStatus.FAIL

    st2 = StepState(key="surface")
    st2.status = StepStatus.RUNNING
    panel._resume = 123456
    step.pause(_ctx(), st2)
    assert st2.resume == {"lba": 123456}
    assert panel.stopped == 1


def test_surface_step_warn_and_ok(monkeypatch):
    from core.full_check import StepState, StepStatus
    import ui.views.full_check_view as mod

    panel = FakePanel()
    step = mod.SurfaceStep(panel)

    st = StepState(key="surface")
    st.status = StepStatus.RUNNING
    panel._finished = True
    panel._summary = {"bad": 0, "slow": 5, "total_blocks": 10,
                      "done_blocks": 10}
    step.poll(_ctx(), st)
    assert st.status == StepStatus.WARN

    st2 = StepState(key="surface")
    st2.status = StepStatus.RUNNING
    panel._summary = {"bad": 0, "slow": 0, "total_blocks": 10,
                      "done_blocks": 10}
    step.poll(_ctx(), st2)
    assert st2.status == StepStatus.OK


def test_surface_step_error_when_not_started(monkeypatch):
    from core.full_check import StepState, StepStatus
    import ui.views.full_check_view as mod

    panel = FakePanel()               # start_scan не вызывался/не запустился
    panel._running = False
    step = mod.SurfaceStep(panel)
    st = StepState(key="surface")
    st.status = StepStatus.RUNNING
    step.poll(_ctx(), st)
    assert st.status == StepStatus.ERROR


# ---------------------------------------------------------------------------
# F11: «Открыть отчёт» / запись итога
# ---------------------------------------------------------------------------

class _FakeHistoryStore:
    """Минимальный стор для _last_check_row()."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def all_checks(self, *, serial=None, kind=None, limit=20):
        rows = [r for r in self.rows
                if (serial is None or r.get("serial") == serial)
                and (kind is None or r.get("kind") == kind)]
        return rows[:limit]

    def error_events(self, device):
        return []


def _terminal_view(monkeypatch, history_store=None):
    """View с раннером, приведённым к FINISHED."""
    from core.full_check import RunState
    runner, _ = _runner(["a"])
    view = _make_view({"serial": "SN1"}, runner=runner,
                      monkeypatch=monkeypatch, history_store=history_store)
    runner.state = RunState.FINISHED
    view._update_buttons()
    return view, runner


def test_report_button_emits_check_id(monkeypatch):
    """«Открыть отчёт» → report_requested с id последней записи (6.10)."""
    hs = _FakeHistoryStore([{"id": 42, "serial": "SN1", "kind": "full_check"}])
    view, _runner_ = _terminal_view(monkeypatch, history_store=hs)
    seen = []
    view.report_requested.connect(lambda cid, dev: seen.append((cid, dev)))
    view.btn_history.click()
    assert seen == [(42, "/dev/sda")]


def test_report_buttons_hidden_without_history_store(monkeypatch):
    """Без плана истории кнопки отчёта на итоговом экране скрыты (6.10)."""
    view, _runner_ = _terminal_view(monkeypatch, history_store=None)
    assert view.btn_report.isHidden()
    assert view.btn_history.isHidden()
    assert not view.btn_again.isHidden()      # «ещё раз» — не отчёт, видна


def test_runner_created_with_record_hook(monkeypatch):
    """_create_runner передаёт record=_do_record_check в раннер (F11)."""
    view = _make_view({}, monkeypatch=monkeypatch)
    view._create_runner()
    assert view._runner._record == view._do_record_check


# ---------------------------------------------------------------------------
# W5-bench: BenchmarkStep — адаптер BenchmarkWorker под Step
# ---------------------------------------------------------------------------

class _FakeSignal:
    def __init__(self):
        self._subs = []

    def connect(self, fn):
        self._subs.append(fn)

    def emit(self, *args):
        for fn in self._subs:
            fn(*args)


class _FakeBenchWorker:
    def __init__(self, **kw):
        self.kw = kw
        self.benchmark_started = _FakeSignal()
        self.benchmark_progress = _FakeSignal()
        self.benchmark_finished = _FakeSignal()
        self.benchmark_failed = _FakeSignal()
        self.benchmark_aborted = _FakeSignal()
        self.started = False
        self.abort_requested = False
        self.deleted = False

    def start(self):
        self.started = True

    def request_abort(self):
        self.abort_requested = True

    def deleteLater(self):
        self.deleted = True


class _FakeSnap:
    path = "/dev/sda"
    health_status = "Good"
    device_type = "hdd"
    transport = "sata"


def _bench_step(record=None, pick_dir=None):
    from ui.views.full_check_view import BenchmarkStep
    holder = {}
    def factory(**kw):
        w = _FakeBenchWorker(**kw)
        holder["w"] = w
        return w
    step = BenchmarkStep(get_snap=lambda: _FakeSnap(),
                         pick_dir=pick_dir or (lambda snap: "/mnt/data"),
                         worker_cls=factory, record=record)
    return step, holder


def _ctx_state():
    from core.full_check import StepContext, StepState, StepStatus
    ctx = StepContext(device="/dev/sda", serial="SN1", snap=_FakeSnap(),
                      run_async=lambda fn, cb: cb(fn()))
    state = StepState(key="benchmark", status=StepStatus.RUNNING)
    return ctx, state


def test_bench_start_creates_and_starts_worker():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    assert w.started is True
    assert w.kw["device"] == "/dev/sda"
    assert w.kw["target_dir"] == "/mnt/data"
    assert w.kw["health_status"] == "Good"
    assert w.kw["gatekeeper_decision"] is not None
    assert state.status.name == "RUNNING"          # ещё работает


def test_bench_no_target_is_error():
    step, holder = _bench_step(pick_dir=lambda snap: None)
    ctx, state = _ctx_state()
    step.start(ctx, state)
    assert "w" not in holder
    assert state.status.name == "ERROR"


def test_bench_card_is_read_only():
    """Флешка и карта: чтение устройства, даже если раздел подключён."""
    recorded = []
    step, holder = _bench_step(record=lambda *a: recorded.append(a))
    ctx, state = _ctx_state()
    ctx.snap = type("Card", (_FakeSnap,), {"device_type": "Flash",
                                           "transport": "usb3"})()
    step.start(ctx, state)
    w = holder["w"]
    assert w.kw["raw_device"] == "/dev/sda" and w.kw["target_dir"] == ""
    w.benchmark_finished.emit({
        "device": "/dev/sda", "write_skipped": True,
        "results": [{"label": "SEQ1M", "read_mbps": 38.0,
                     "write_mbps": 0.0},
                    {"label": "RND4K", "read_mbps": 0.0, "read_iops": 1}]})
    step.poll(ctx, state)
    assert state.status.name == "OK"         # 38 МБ/с — не «медленно»
    assert "38" in state.summary
    assert "write_mbps" not in recorded[0][3]["SEQ1M"]
    assert recorded[0][3]["RND4K"]["read_mbps"] == 0.0   # медленно, но измерено


def test_bench_cached_fs_uses_raw_mode(monkeypatch):
    """FUSE/tmpfs-точка: fio --direct=1 игнорируется → честный raw-замер."""
    import ui.views.full_check_view as m
    monkeypatch.setattr(m, "is_cache_bound_fs", lambda p: True)
    step, holder = _bench_step()
    step._helper_path = "/opt/helper"
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    assert w.kw["raw_device"] == "/dev/sda"
    assert w.kw["helper_path"] == "/opt/helper"
    assert w.kw["target_dir"] == ""      # write-тесты пропускаются


def test_bench_plain_fs_uses_file_mode(monkeypatch):
    import ui.views.full_check_view as m
    monkeypatch.setattr(m, "is_cache_bound_fs", lambda p: False)
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    assert w.kw["raw_device"] is None
    assert w.kw["helper_path"] is None
    assert w.kw["target_dir"] == "/mnt/data"


def test_bench_suspicious_speed_is_warn(monkeypatch):
    """4843 МБ/с на HDD — не «нормально», а WARN (замер из кэша)."""
    import ui.views.full_check_view as m
    monkeypatch.setattr(m, "is_cache_bound_fs", lambda p: False)
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    report = {"device": "/dev/sda", "partial_failures": 0,
              "results": [{"label": "T", "read_mbps": 4842.5,
                           "write_mbps": 335.0, "read_iops": 1,
                           "write_iops": 1, "latency_us": 1,
                           "error": ""}]}
    w.benchmark_finished.emit(report)
    step.poll(ctx, state)
    assert state.status.name == "WARN"


def test_bench_finished_ok_and_records():
    calls = []
    step, holder = _bench_step(record=lambda *a, **k: calls.append((a, k)))
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    report = {"device": "/dev/sda", "partial_failures": 0,
              "results": [{"label": "SEQ1M Q8T1", "read_mbps": 150.0,
                           "write_mbps": 120.0, "read_iops": 100,
                           "write_iops": 90, "latency_us": 500,
                           "error": ""}]}
    w.benchmark_finished.emit(report)
    step.poll(ctx, state)
    assert state.status.name == "OK"
    assert state.progress == 100
    assert "МБ/с" in state.summary
    assert len(calls) == 1
    args, kw = calls[0]
    assert args[0] == "/dev/sda" and args[1] == "benchmark"
    metrics = kw.get("metrics") or args[3]
    assert "SEQ1M Q8T1" in metrics


def test_bench_slow_is_warn():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    w = holder["w"]
    w.benchmark_finished.emit(
        {"device": "/dev/sda", "results": [
            {"label": "SEQ1M Q8T1", "read_mbps": 5.0, "error": ""}]})
    step.poll(ctx, state)
    assert state.status.name == "WARN"


def test_bench_partial_names_the_failed_test():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    holder["w"].benchmark_finished.emit(
        {"device": "/dev/sda", "partial_failures": 1, "results": [
            {"label": "SEQ1M Q32T4", "error": "fio timeout"},
            {"label": "SEQ1M Q1T1", "read_mbps": 28.0, "error": ""}]})
    step.poll(ctx, state)
    assert state.status.name == "WARN"
    assert "SEQ1M Q32T4" in state.summary and "Q1T1" not in state.summary
    assert state.metrics["test"] == "SEQ1M Q1T1"


def test_bench_write_error_is_not_called_a_timeout():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    holder["w"].benchmark_finished.emit(
        {"device": "/dev/sda", "partial_failures": 2, "results": [
            {"label": "SEQ1M Q32T4", "error": "fio timeout"},
            {"label": "SEQ1M Q1T1", "read_mbps": 28.0, "error": "",
             "write_error": "fio rc=1: I/O error"}]})
    step.poll(ctx, state)
    assert "SEQ1M Q1T1" in state.summary and "ошибкой" in state.summary


def test_bench_failed_is_error():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    holder["w"].benchmark_failed.emit("fio_missing", "fio не найден")
    step.poll(ctx, state)
    assert state.status.name == "ERROR"
    assert "fio" in state.summary


def test_bench_cancel_requests_abort():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    step.cancel(ctx, state)
    assert holder["w"].abort_requested is True
    step2, holder2 = _bench_step()
    step2.start(ctx, make_state := state)
    step2.pause(ctx, state)
    assert holder2["w"].abort_requested is True


def test_bench_progress_updates_state():
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    holder["w"].benchmark_progress.emit("SEQ1M", 40, 100.0, 150.0, 120.0, 40.0)
    step.poll(ctx, state)
    assert state.progress == 40
    assert state.metrics.get("read_mbps") == 150.0


# --- регрессии ревью Этапа 9 -----------------------------------------------

def test_bench_stale_worker_signals_ignored():
    """Запоздалые сигналы старого воркера не портят новый прогон (ревью #2)."""
    step, holder = _bench_step()
    ctx, state = _ctx_state()
    step.start(ctx, state)
    old = holder["w"]
    # «Продолжить»: новый старт — новый воркер, старый ещё доабарчивает
    holder.clear()
    step.start(ctx, state)
    new = holder["w"]
    # старый добил — его сигналы должны быть проигнорированы
    old.benchmark_finished.emit(
        {"device": "/dev/sda", "aborted": True, "results": []})
    old.benchmark_progress.emit("X", 99, 0.0, 1.0, 1.0, 0.0)
    step.poll(ctx, state)
    assert state.status.name == "RUNNING"          # не SKIPPED и не ERROR
    # новый воркер нормально завершается
    new.benchmark_finished.emit(
        {"device": "/dev/sda", "results": [
            {"label": "SEQ1M", "read_mbps": 150.0, "error": ""}]})
    step.poll(ctx, state)
    assert state.status.name == "OK"


def test_flash_f3_stale_result_ignored():
    """«cancelled» старого f3-прогона не ломает новый (ревью #2)."""
    from core.full_check_steps import FlashF3Step
    from core.full_check import StepContext, StepState, StepStatus
    pending = []
    def run_check(device, progress=None, cancel_event=None, **_kw):
        pending.append(cancel_event)
        return {"ok": True, "fake": False}
    step = FlashF3Step(run_check=run_check)
    ctx = StepContext(device="/dev/sda", serial="SN1", snap=None,
                      run_async=lambda fn, cb: cb(fn()))
    state = StepState(key="flash_f3", status=StepStatus.RUNNING)
    step.start(ctx, state)
    first_ev = pending[0]
    state.status = StepStatus.RUNNING
    step.pause(ctx, state)                       # старый прогон оборвётся
    # новый прогон — result «cancelled» от старого придёт позже в _apply:
    state.status = StepStatus.RUNNING
    step.start(ctx, state)
    # эмулируем запоздалый колбэк старого прогона
    step._apply({"ok": False, "error": "cancelled"}, state, run_id=1)
    assert state.status == StepStatus.OK          # итог нового — не ERROR


def test_set_device_foreign_run_keeps_device(monkeypatch):
    """set_device(B) при живом прогоне A не перезаписывает _device (ревью #5)."""
    from core.full_check import RunState
    runner, _ = _runner(["a"])
    runner.state = RunState.RUNNING
    runner.ctx.device = "/dev/sda"
    view = _make_view({"health_status": "Good"}, runner=runner,
                      monkeypatch=monkeypatch)
    view.set_device("/dev/sdb")
    assert view._device == "/dev/sda"           # не B — прогон идёт по A
    assert "/dev/sdb" not in (view._serial or "")


# ---------------------------------------------------------------------------
# Освежение медленных блоков и пересчёт времени
# ---------------------------------------------------------------------------

def test_total_time_follows_checkboxes(monkeypatch):
    """Галочка тяжёлого шага сразу меняет «Выбранные проверки займут …»."""
    view = _make_view({"health_status": "Good", "device_type": "HDD",
                       "capacity_bytes": 500_000_000_000},
                      monkeypatch=monkeypatch)
    before = view._remaining_seconds()
    old_text = view.remaining_label.text()
    view.step_rows["surface"].checkbox.setChecked(True)
    assert view._remaining_seconds() > before + 3600
    assert view.remaining_label.text() != old_text


def _slow_view(monkeypatch, mounts=(), system=False):
    import ui.widgets.slow_blocks_box as box_mod
    from core.mount_guard import MountEntry
    view = _make_view({"health_status": "Good", "device_type": "HDD",
                       "serial": "SN1"}, monkeypatch=monkeypatch)
    box = view.slow_box
    box._op_mode_mgr = SimpleNamespace(is_manual=lambda: True)
    box._call_async = lambda fn, cb: cb(fn())
    monkeypatch.setattr(box_mod, "is_system_disk", lambda snap: system)
    monkeypatch.setattr(box_mod, "_confirm_q",
                        lambda *a, **k: box_mod.QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(box_mod.mount_guard, "get_mount_points",
                        lambda d: [MountEntry(*m) for m in mounts])
    log = []
    monkeypatch.setattr(box_mod.mount_guard, "udisksctl_error",
                        lambda act, dev: log.append((act, dev)) or "")
    panel = view.surface_panel
    panel._scan_buckets = [0, 4, 5, 0]
    panel._scan_finished = True
    panel._update_scan_controls()
    return view, box, box_mod, log


def test_refresh_unmounts_verifies_and_mounts_back(monkeypatch):
    view, box, mod, log = _slow_view(
        monkeypatch, mounts=[("/dev/sda5", "/media/D")])
    assert "2" in box.button.text() and not box.button.isHidden()

    def fake(dev, serial, **kw):
        log.append(("refresh", dev))
        assert box.is_busy() and not view.btn_start.isEnabled()
        return {"ok": True, "refreshed": 2, "failed": 0, "blocks": 2,
                "still_slow": 0}

    monkeypatch.setattr(mod.privileged_helper, "refresh_run_via_helper", fake)
    box.start()
    assert log == [("unmount", "/dev/sda5"), ("refresh", "/dev/sda"),
                   ("mount", "/dev/sda5")]
    assert box.status.level() == "ok"
    assert box.button.isHidden()          # лечить больше нечего
    assert view.btn_start.isEnabled()


def test_refresh_reports_still_slow(monkeypatch):
    _view, box, mod, _log = _slow_view(monkeypatch)
    monkeypatch.setattr(
        mod.privileged_helper, "refresh_run_via_helper",
        lambda *a, **k: {"ok": True, "refreshed": 2, "failed": 0,
                         "blocks": 2, "still_slow": 1})
    box.start()
    assert box.status.level() == "warn"
    assert not box.button.isHidden()


def test_refresh_never_touches_system_disk(monkeypatch):
    _view, box, _mod, log = _slow_view(
        monkeypatch, mounts=[("/dev/sda1", "/")], system=True)
    box.start()
    assert log == [] and box.status.level() == "error"


@pytest.mark.parametrize("error, busy", [
    ("GDBus.Error:org.freedesktop.UDisks2.Error.DeviceBusy: target is busy", True),
    ("GDBus.Error:org.freedesktop.DBus.Error.LimitsExceeded: max", False),
])
def test_refresh_busy_partition_stops_before_writing(monkeypatch, error, busy):
    _view, box, mod, _log = _slow_view(
        monkeypatch, mounts=[("/dev/sda5", "/media/D")])
    calls = []
    monkeypatch.setattr(mod.mount_guard, "udisksctl_error", lambda *a: error)
    monkeypatch.setattr(mod.privileged_helper, "refresh_run_via_helper",
                        lambda *a, **k: calls.append(a))
    box.start()
    assert calls == [] and box.status.level() == "error"
    # Причина названа настоящая, а не всегда «закройте файлы».
    assert ("LimitsExceeded" in box.status.text()) is not busy


@pytest.mark.parametrize("mounts", [
    [("/dev/sda5", "/mnt/data")],
    [("/dev/sda5", "/media/D"), ("/dev/sda5", "/media/copy")],
    [("/dev/sda2", "[SWAP]")],
])
def test_refresh_leaves_unusual_mounts_alone(monkeypatch, mounts):
    _view, box, _mod, log = _slow_view(monkeypatch, mounts=mounts)
    box.start()
    assert log == [] and box.status.level() == "error"


def test_refresh_says_when_partition_did_not_come_back(monkeypatch):
    _view, box, mod, _log = _slow_view(
        monkeypatch, mounts=[("/dev/sda5", "/media/D")])
    monkeypatch.setattr(mod.mount_guard, "udisksctl_error",
                        lambda act, dev: "" if act == "unmount" else "x")
    monkeypatch.setattr(
        mod.privileged_helper, "refresh_run_via_helper",
        lambda *a, **k: {"ok": True, "refreshed": 2, "failed": 0,
                         "blocks": 2, "still_slow": 0})
    box.start()
    assert box.status.level() == "warn" and "/dev/sda5" in box.status.text()


def test_refresh_sees_every_mount_of_partition(monkeypatch):
    """/home, продублированный в /media, отключать нельзя."""
    import json

    import core.mount_guard as mg
    out = json.dumps({"blockdevices": [{"name": "sda", "mountpoints": [None],
        "children": [{"name": "sda1",
                      "mountpoints": ["/media/u/data", "/home"]}]}]})
    monkeypatch.setattr(mg.subprocess, "run", lambda cmd, **k: SimpleNamespace(
        returncode=0 if "NAME,MOUNTPOINTS" in cmd else 1, stdout=out))
    mounts = mg.get_mount_points("/dev/sda")
    assert {m.mountpoint for m in mounts} == {"/media/u/data", "/home"}
    from ui.widgets.slow_blocks_box import _can_mount_back
    assert not _can_mount_back(mounts)


def test_refresh_rechecks_mounts_before_unmounting(monkeypatch):
    _view, _box, mod, log = _slow_view(
        monkeypatch, mounts=[("/dev/sda5", "/media/D"), ("/dev/sda6", "/home")])
    assert mod._run("/dev/sda", "SN1", ["/dev/sda5"], None)["error"] \
        == "device_mounted"
    assert log == []


def test_refresh_survives_program_exit(tmp_path):
    """Поток Qt убит при выходе — разделы всё равно подключаются обратно."""
    import subprocess
    import sys
    from pathlib import Path
    log = tmp_path / "log"
    code = f'''
import sys, time
from PyQt6.QtCore import QCoreApplication
from core.maintenance_manager import CallWorker
from core.mount_guard import MountEntry
import ui.widgets.slow_blocks_box as b
def note(t): open({str(log)!r}, "a").write(t + "\\n")
b.mount_guard.get_mount_points = lambda d: [MountEntry("/dev/x1", "/media/D")]
b.mount_guard.udisksctl_error = lambda act, dev: note(act) or ""
b.privileged_helper.refresh_run_via_helper = lambda *a, **k: time.sleep(1) or {{"ok": True}}
app = QCoreApplication([])
w = CallWorker(lambda: b._run_to_the_end("/dev/x", "S", ["/dev/x1"], None))
w.start(); time.sleep(0.4)
w.terminate(); w.wait(500)
note("exit"); sys.exit(0)
'''
    subprocess.run([sys.executable, "-c", code], timeout=30,
                   cwd=Path(__file__).resolve().parent.parent)
    assert log.read_text().split() == ["unmount", "exit", "mount"]


def test_pending_start_does_not_fire_on_replaced_runner(monkeypatch):
    """Круг 3 P1: пока метки снимаются, диск сменили A→B→A — раннер
    заменили. Запоздалый колбэк не должен стартовать сироту."""
    from core.full_check import FullCheckRunner, StepContext
    from ui.views.full_check_view import FullCheckView

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    def _mk_runner():
        return FullCheckRunner(
            [Step()], StepContext(device="/dev/sdr", serial="S",
                                  snap=None, run_async=lambda *a: None))

    old_runner = _mk_runner()
    callbacks = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="1-100"),
        _check_marks={}, _marks_token=None,
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None,
        _runner=old_runner)
    FullCheckView._start_checked_run(
        view, lambda: old_runner.start(["flash_f3"]), old_runner)
    # A → B → A: раннер заменён новым для «того же» диска
    view._runner = _mk_runner()
    callbacks[0](("identity", "1-100", "CARD"))
    from core.full_check import RunState
    assert old_runner.state == RunState.IDLE       # сирота не стартовал
    assert view._runner.state == RunState.IDLE


def test_pending_start_fires_when_runner_unchanged(monkeypatch):
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    import ui.views.full_check_view as mod
    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    callbacks = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="1-100"),
        _check_marks={}, _marks_token=None,
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None,
        _runner=runner)
    monkeypatch.setattr(mod, "media_state", lambda d: "1-100")
    FullCheckView._start_checked_run(
        view, lambda: runner.start(["flash_f3"]), runner)
    callbacks[0](("identity", "1-100", "CARD"))
    assert runner.state == RunState.RUNNING
    assert view._check_marks["/dev/sdr"] == ("identity", "1-100", "CARD")


def test_discard_cancels_pending_restore(monkeypatch):
    """Круг 4: «Начать заново» во время съёма меток — запоздалый колбэк
    не должен восстановить и продолжить удалённый прогон."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="1-100"),
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: setattr(view, "_unfinished", None),
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    FullCheckView._on_restore(view)
    assert callbacks                       # съём меток ушёл в фон
    view._unfinished = None                # пользователь нажал «заново»
    view._marks_token = None               # _on_discard обязан инвалидировать
    callbacks[0](("identity", "1-100", "CARD"))
    assert runner.state == RunState.IDLE   # прогон не воскрес


def test_restore_refuses_when_media_changed(monkeypatch):
    """Круг 4 P1: прогон карты A сохранён под серийником ридера; пока
    прогон лежал — вставили карту B. Восстановление отказано, запись —
    в корзину (шаги A не «пройдут» под видом B)."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "media_state": "1-100",           # снимали при карте A
           "media_mark": "CARD-A",
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    discarded = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="2-200"),   # на месте уже B
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: discarded.append(True),
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    import ui.views.full_check_view as mod
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    monkeypatch.setattr(
        "ui.views.full_check_view.QMessageBox.warning",
        lambda *a, **k: None)
    monkeypatch.setattr(mod, "media_state", lambda d: "2-200")
    FullCheckView._on_restore(view)
    callbacks[0](("identity", "2-200", "CARD-B"))     # метки карты B
    assert runner.state == RunState.IDLE
    assert discarded == [True]


def test_runner_snapshot_carries_media_marks(monkeypatch):
    """Метки носителя попадают в снимок прогона — без них восстановление
    не может отличить карту A от карты B."""
    from core.full_check import FullCheckRunner, StepContext
    runner = FullCheckRunner(
        [], StepContext(device="/dev/sdr", serial="S", snap=None,
                        run_async=lambda *a: None))
    runner.ctx.media_state = "1-100"
    runner.ctx.media_mark = "CARD-A"
    snap = runner.snapshot()
    assert snap["media_state"] == "1-100" and snap["media_mark"] == "CARD-A"


def test_restore_refuses_same_state_different_mark(monkeypatch):
    """diskseq повторяется после ребута: <diskseq>-<size> совпал, но метка
    другая — это другая карта той же ёмкости, прогон A ей не засчитываем."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "media_state": "1-100", "media_mark": "CARD-A",
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    discarded = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="1-100"),
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: discarded.append(True),
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    import ui.views.full_check_view as mod
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    monkeypatch.setattr(
        "ui.views.full_check_view.QMessageBox.warning", lambda *a, **k: None)
    monkeypatch.setattr(mod, "media_state", lambda d: "1-100")
    FullCheckView._on_restore(view)
    callbacks[0](("identity", "1-100", "CARD-B"))   # тот же state, иная метка
    assert runner.state == RunState.IDLE
    assert discarded == [True]


def test_stale_capture_rejected_at_delivery(monkeypatch):
    """Круг 6 P1: карту сменили МЕЖДУ съёмом меток и доставкой ответа —
    живое состояние sysfs перепроверяется, старт не происходит."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView
    import ui.views.full_check_view as mod

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    callbacks = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="1-100"),
        _check_marks={}, _marks_token=None,
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None,
        _runner=runner)
    # Пока ответ шёл — карту заменили: живое состояние уже другое.
    monkeypatch.setattr(mod, "media_state", lambda d: "9-OTHER")
    monkeypatch.setattr(
        "ui.views.full_check_view.QMessageBox.warning", lambda *a, **k: None)
    FullCheckView._start_checked_run(
        view, lambda: runner.start(["flash_f3"]), runner)
    callbacks[0](("identity", "1-100", "CARD-A"))
    assert runner.state == RunState.IDLE


def test_single_f3_step_result_recorded(monkeypatch):
    """«Только этот» по f3 пишет итог шага в историю — поддельная карта
    не останется незамеченной (круг 7)."""
    from core.full_check import FullCheckRunner, StepContext, RunState, StepStatus

    class F3:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state):
            state.status = StepStatus.FAIL
            state.summary = "fake"
            state.metrics["lost_sectors"] = 5
    rec = []
    runner = FullCheckRunner(
        [F3()], StepContext(device="/dev/sdr", serial="S", snap=None,
                            run_async=lambda *a: None),
        record=lambda *a, **k: rec.append((a, k)) or True)
    assert runner.start_only("flash_f3")
    runner.tick()  # шаг завершён — финиш
    runner.tick()
    assert runner.state in (RunState.FINISHED, RunState.STOPPED)
    assert rec and rec[0][0][1] == "flash_f3"
    assert rec[0][0][2] == "failed"
    assert rec[0][1].get("dedupe_key")


def test_restore_keeps_captured_marks_for_legacy_snapshot(monkeypatch):
    """Снимок до 2г без меток: восстановление НЕ затирает свежеснятые
    ctx.media_* — f3 продолжает страховаться живым состоянием."""
    from core.full_check import FullCheckRunner, StepContext, RunState

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S", snap=None,
                              run_async=lambda *a: None))
    runner.ctx.media_state = "5-555"
    runner.ctx.media_mark = "CARD-B"
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    assert runner.restore(rec)
    assert runner.ctx.media_state == "5-555"   # не None от legacy-снимка
    assert runner.ctx.media_mark == "CARD-B"


def test_restore_after_reboot_accepts_same_mark(monkeypatch):
    """Ребут: diskseq сменился, но метка карты та же — восстановление
    разрешено, прогон перепривязан к ЖИВОМУ media_state."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView
    import ui.views.full_check_view as mod

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "media_state": "1-100", "media_mark": "CARD-A",
           "boot_id": "old-boot",
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="7-777"),
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: None,
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    monkeypatch.setattr(mod, "media_state", lambda d: "7-777")
    monkeypatch.setattr(mod, "boot_id", lambda: "new-boot")
    FullCheckView._on_restore(view)
    callbacks[0](("identity", "7-777", "CARD-A"))   # та же карта, иной diskseq
    assert runner.state == RunState.RUNNING         # восстановился
    assert runner.ctx.media_state == "7-777"        # привязан к живому


def test_restore_after_reboot_refuses_other_mark(monkeypatch):
    """Ребут + ДРУГАЯ метка — не та карта: отказ и запись в корзину."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView
    import ui.views.full_check_view as mod

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "media_state": "1-100", "media_mark": "CARD-A",
           "boot_id": "old-boot",
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    discarded = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="7-777"),
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: discarded.append(True),
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    monkeypatch.setattr(mod, "media_state", lambda d: "7-777")
    monkeypatch.setattr(mod, "boot_id", lambda: "new-boot")
    monkeypatch.setattr(
        "ui.views.full_check_view.QMessageBox.warning", lambda *a, **k: None)
    FullCheckView._on_restore(view)
    callbacks[0](("identity", "7-777", "CARD-B"))
    assert runner.state == RunState.IDLE
    assert discarded == [True]


def test_restore_same_boot_reinsert_accepted(monkeypatch):
    """Ту же загрузку, но карту вытащили и вставили обратно: diskseq
    сменился, метка и размер те же — это ПЕРЕТЫК, прогон продолжается
    и перепривязывается к живому состоянию (круг 8)."""
    from core.full_check import FullCheckRunner, StepContext, RunState
    from ui.views.full_check_view import FullCheckView
    import ui.views.full_check_view as mod

    class Step:
        key = "flash_f3"
        pause_mode = "restart"
        def start(self, ctx, state): pass

    runner = FullCheckRunner(
        [Step()], StepContext(device="/dev/sdr", serial="S",
                              snap=None, run_async=lambda *a: None))
    rec = {"device": "/dev/sdr", "serial": "S", "started_at": 1,
           "state": "paused", "selected": ["flash_f3"],
           "media_state": "1-100", "media_mark": "CARD-A",
           "boot_id": "same-boot",
           "steps": {"flash_f3": {"status": "paused", "resume": {},
                                  "progress": 10}}}
    callbacks = []
    discarded = []
    view = SimpleNamespace(
        _device="/dev/sdr",
        _snap=SimpleNamespace(media_state="9-100"),
        _check_marks={}, _marks_token=None,
        _unfinished=rec, _runner=runner,
        _confirm_before_run=lambda keys: True,
        _on_discard=lambda: discarded.append(True),
        _run_async=lambda fn, cb: callbacks.append(cb),
        _refresh=lambda: None, _acquire_inhibit=lambda: None)
    view._start_checked_run = (
        lambda fn, r=None: FullCheckView._start_checked_run(view, fn, r))
    monkeypatch.setattr(mod, "media_state", lambda d: "9-100")
    monkeypatch.setattr(mod, "boot_id", lambda: "same-boot")
    FullCheckView._on_restore(view)
    callbacks[0](("identity", "9-100", "CARD-A"))  # перетык: diskseq иной
    assert runner.state == RunState.RUNNING
    assert runner.ctx.media_state == "9-100"
    assert discarded == []


@pytest.mark.parametrize("dtype, checked", [("Flash", True), ("HDD", False)])
def test_surface_checked_by_default_only_for_flash(monkeypatch, dtype, checked):
    view = _make_view({"device_type": dtype, "health_status": "Unknown"},
                      monkeypatch=monkeypatch)
    assert view.step_rows["surface"].checkbox.isChecked() is checked
    assert view.step_rows["smart"].isHidden() is checked
    # совет «достаточно шагов выше» карте не подходит: они её не читают
    assert ("шагов выше" in view.step_rows["surface"].explain_label.text()) is not checked
