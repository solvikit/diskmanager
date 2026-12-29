"""Тесты LLM-слоя: OllamaClient, sanitize_facts, explain, интеграция с шагом."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core.ollama_client import (
    OllamaClient, OllamaError, RECOMMENDED_MODELS, _is_loopback,
)
from core import llm_explain


class _Resp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._raw


def _snap(**kw):
    base = dict(
        model="ST500DM002", path="/dev/sda", serial="Z0DEMO01",
        device_type="HDD", transport="sata", capacity_bytes=500e9,
        temperature_c=33.0, health_status="Good",
        mountpoints=["/", "/home"],
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _result(**kw):
    base = dict(risk="Low", lifetime=">12m", confidence=80,
                factors=["SMART в норме"], recommendations=[])
    base.update(kw)
    return base


class TestLoopback:
    def test_loopback_accepted(self):
        for ep in ("http://127.0.0.1:11434", "http://localhost:11434",
                   "http://[::1]:11434"):
            assert _is_loopback(ep)

    def test_external_rejected(self):
        for ep in ("http://api.openai.com", "http://192.168.1.5:11434",
                   "https://ollama.example.com"):
            assert not _is_loopback(ep)
            with pytest.raises(OllamaError):
                OllamaClient(endpoint=ep)


class TestClient:
    def test_list_models(self):
        c = OllamaClient()
        with patch("urllib.request.urlopen",
                   return_value=_Resp({"models": [{"name": "qwen2.5:3b"},
                                                  {"name": "llama3.2:3b"}]})):
            assert c.list_models() == ["qwen2.5:3b", "llama3.2:3b"]

    def test_list_models_down(self):
        c = OllamaClient()
        with patch("urllib.request.urlopen", side_effect=OSError("refused")):
            with pytest.raises(OllamaError):
                c.list_models()
            assert c.is_available() is False

    def test_resolved_model_prefers_config(self):
        c = OllamaClient(model="my:model")
        assert c.resolved_model() == "my:model"

    def test_resolved_model_first_installed(self):
        c = OllamaClient()
        with patch.object(c, "list_models", return_value=["a:1", "b:2"]):
            assert c.resolved_model() == "a:1"
        with patch.object(c, "list_models", return_value=[]):
            with pytest.raises(OllamaError):
                c.resolved_model()

    def test_generate(self):
        c = OllamaClient(model="m:1")
        with patch("urllib.request.urlopen",
                   return_value=_Resp({"response": " диск в порядке "})):
            assert c.generate("p") == "диск в порядке"

    def test_generate_empty(self):
        c = OllamaClient(model="m:1")
        with patch("urllib.request.urlopen",
                   return_value=_Resp({"response": "  "})):
            with pytest.raises(OllamaError):
                c.generate("p")

    def test_generate_http_error(self):
        c = OllamaClient(model="m:1")
        with patch("urllib.request.urlopen",
                   side_effect=OSError("conn refused")):
            with pytest.raises(OllamaError):
                c.generate("p")


class TestSanitize:
    def test_no_pii_fields(self):
        facts = llm_explain.sanitize_facts(_snap(), _result())
        blob = json.dumps(facts, ensure_ascii=False)
        assert "Z0DEMO01" not in blob          # serial
        assert "/dev/sda" not in blob          # path
        assert "/home" not in blob             # mountpoints
        assert "serial" not in facts
        assert "path" not in facts
        assert "mountpoints" not in facts

    def test_whitelisted_fields(self):
        facts = llm_explain.sanitize_facts(_snap(), _result())
        assert facts["model"] == "ST500DM002"
        assert facts["capacity_gb"] == 500
        assert facts["risk"] == "low"
        assert facts["confidence_pct"] == 80
        assert facts["factors"] == ["SMART в норме"]

    def test_factors_truncated(self):
        r = _result(factors=[f"f{i}" for i in range(20)])
        assert len(llm_explain.sanitize_facts(_snap(), r)["factors"]) == 8


class TestPrompt:
    def test_explain_only_no_advice(self):
        p = llm_explain.build_prompt(
            llm_explain.sanitize_facts(_snap(), _result()), "explain_only")
        assert "Совет ИИ" not in p
        assert "low" in p

    def test_recommend_adds_advice(self):
        p = llm_explain.build_prompt(
            llm_explain.sanitize_facts(_snap(), _result()), "recommend")
        assert "Совет ИИ:" in p


class TestExplain:
    def test_returns_text(self):
        c = OllamaClient(model="m:1")
        with patch.object(c, "generate", return_value="объяснение"):
            assert llm_explain.explain(_snap(), _result(), c) == "объяснение"

    def test_error_returns_none(self):
        c = OllamaClient(model="m:1")
        with patch.object(c, "generate", side_effect=OllamaError("down")):
            assert llm_explain.explain(_snap(), _result(), c) is None

    def test_unexpected_returns_none(self):
        c = OllamaClient(model="m:1")
        with patch.object(c, "generate", side_effect=RuntimeError("x")):
            assert llm_explain.explain(_snap(), _result(), c) is None


class TestMaybeExplain:
    def test_disabled(self):
        cfg = SimpleNamespace(llm_enabled=False)
        assert llm_explain.maybe_explain(cfg, _snap(), _result()) is None

    def test_no_cfg(self):
        assert llm_explain.maybe_explain(None, _snap(), _result()) is None

    def test_bad_endpoint(self):
        cfg = SimpleNamespace(llm_enabled=True,
                              llm_endpoint="http://api.openai.com",
                              llm_model="", llm_timeout_s=45,
                              llm_mode="explain_only")
        assert llm_explain.maybe_explain(cfg, _snap(), _result()) is None

    def test_enabled_calls_client(self):
        cfg = SimpleNamespace(llm_enabled=True,
                              llm_endpoint="http://127.0.0.1:11434",
                              llm_model="m:1", llm_timeout_s=45,
                              llm_mode="recommend")
        with patch.object(OllamaClient, "generate",
                          return_value="текст") as g:
            out = llm_explain.maybe_explain(cfg, _snap(), _result())
        assert out == "текст"
        assert "Совет ИИ" in g.call_args[0][0]  # recommend-режим дошёл в prompt


class TestRecommended:
    def test_three_models(self):
        assert len(RECOMMENDED_MODELS) == 3


# ---------------------------------------------------------------------------
# UI: асинхронный блок «Объяснение ИИ» в PrognosisView
# ---------------------------------------------------------------------------

import os
import sys as _sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(_sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark_ui = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
def test_prognosis_view_llm_block_shows_text():
    from types import SimpleNamespace as NS
    from core.device_state_store import DeviceStateStore, DeviceSnapshot
    from ui.views.prognosis_view import PrognosisView

    cfg = NS(llm_enabled=True, llm_endpoint="http://127.0.0.1:11434",
             llm_model="m:1", llm_timeout_s=5, llm_mode="explain_only",
             prognosis_enabled=True, conservativeness="medium",
             auto_recommend_safe_copy=True)
    store = DeviceStateStore()
    view = PrognosisView(store, app_cfg=cfg)
    try:
        snap = DeviceSnapshot(path="/dev/sda", model="D", serial="S",
                              device_type="HDD", health_status="Critical")
        with patch.object(OllamaClient, "generate",
                          return_value="диск скоро умрёт, ИИ"):
            view._current_path = "/dev/sda"
            view._run_prognosis(snap)
            w = view._llm_worker
            assert w is not None
            w.wait(10_000)
            _app.processEvents()
        assert not view._llm_box.isHidden()
        assert "диск скоро умрёт" in view._llm_text.text()
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
def test_prognosis_view_llm_disabled_no_worker():
    from types import SimpleNamespace as NS
    from core.device_state_store import DeviceStateStore, DeviceSnapshot
    from ui.views.prognosis_view import PrognosisView

    cfg = NS(llm_enabled=False, prognosis_enabled=True,
             conservativeness="medium", auto_recommend_safe_copy=True)
    store = DeviceStateStore()
    view = PrognosisView(store, app_cfg=cfg)
    try:
        snap = DeviceSnapshot(path="/dev/sda", model="D", serial="S",
                              device_type="HDD", health_status="Critical")
        view._current_path = "/dev/sda"
        view._run_prognosis(snap)
        assert view._llm_worker is None
        assert view._llm_box.isHidden()
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
def test_prognosis_view_stale_llm_response_after_device_switch():
    """Переключение на диск без снимка вызывает _show_unknown() — ответ
    LLM-запроса прежнего диска не должен всплыть на новом диске."""
    from types import SimpleNamespace as NS
    from core.device_state_store import DeviceStateStore, DeviceSnapshot
    from ui.views.prognosis_view import PrognosisView

    cfg = NS(llm_enabled=True, llm_endpoint="http://127.0.0.1:11434",
             llm_model="m:1", llm_timeout_s=5, llm_mode="explain_only",
             prognosis_enabled=True, conservativeness="medium",
             auto_recommend_safe_copy=True)
    store = DeviceStateStore()
    view = PrognosisView(store, app_cfg=cfg)
    try:
        snap = DeviceSnapshot(path="/dev/sda", model="D", serial="S",
                              device_type="HDD", health_status="Critical")
        view._current_path = "/dev/sda"
        with patch.object(OllamaClient, "generate", return_value="x"):
            view._run_prognosis(snap)      # стартует LLM-запрос, gen=N
            view._llm_worker.wait(5_000)
        gen_at_start = view._llm_gen
        view.set_device("/dev/sdb")        # нет снимка → _show_unknown
        # имитируем запоздалый ответ прежнего запроса (несёт gen=N)
        view._on_llm_done(("старое объяснение", gen_at_start))
        assert view._llm_box.isHidden()
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
@pytest.mark.parametrize("name", ["prognosis", "details"])
def test_view_deleted_before_llm_reply_keeps_thread_alive(name):
    """Окно удалено, а ИИ ещё не ответил: поток не должен быть дочерним —
    иначе Qt аварийно завершает программу."""
    import threading
    from types import SimpleNamespace as NS
    from PyQt6.QtCore import QCoreApplication, QEvent
    from core.device_state_store import DeviceStateStore, DeviceSnapshot
    from ui.views.disk_details_view import DiskDetailsView
    from ui.views.prognosis_view import PrognosisView
    from ui.widgets import surface_scan_panel

    cfg = NS(llm_enabled=True, llm_endpoint="http://127.0.0.1:11434",
             llm_model="m:1", llm_timeout_s=5, llm_mode="explain_only",
             prognosis_enabled=True, conservativeness="medium",
             auto_recommend_safe_copy=True)
    cls = PrognosisView if name == "prognosis" else DiskDetailsView
    view = cls(DeviceStateStore(), app_cfg=cfg)
    snap = DeviceSnapshot(path="/dev/sda", model="D", serial="S",
                          device_type="HDD", health_status="Critical")
    release = threading.Event()
    with patch.object(OllamaClient, "generate",
                      lambda *a, **k: release.wait(5) and ""):
        view._current_path = "/dev/sda"
        if name == "prognosis":
            view._run_prognosis(snap)
        else:
            view._llm_explain_async(snap)
        w = view._llm_worker
        assert w.parent() is None      # понятный отказ вместо аварии ниже
        view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert w.isRunning()
        assert w in surface_scan_panel._LIVE_PANEL_WORKERS
        release.set()
        assert w.wait(5_000)
    _app.processEvents()
    assert w not in surface_scan_panel._LIVE_PANEL_WORKERS
