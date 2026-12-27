from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _mcp_switch_on(monkeypatch):
    # Выключатель «Доступ ИИ» по умолчанию выключен — эти тесты проверяют работу сервера
    monkeypatch.setattr("core.mcp_server._mcp_enabled", lambda: True)


def _run(lines: list[str]) -> list[dict]:
    from core.mcp_server import run_mcp_jsonrpc_server

    inp = io.StringIO("\n".join(lines) + "\n")
    out = io.StringIO()
    run_mcp_jsonrpc_server(input_stream=inp, output_stream=out)
    out.seek(0)
    res: list[dict] = []
    for line in out:
        line = line.strip()
        if line:
            res.append(json.loads(line))
    return res


def test_initialize_returns_capabilities():
    req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    res = _run([json.dumps(req)])
    assert len(res) == 1
    msg = res[0]
    assert msg["jsonrpc"] == "2.0"
    assert msg["id"] == 1
    assert "result" in msg
    assert "capabilities" in msg["result"]
    assert "tools" in msg["result"]["capabilities"]


def test_notifications_initialized_has_no_response():
    req = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
    res = _run([json.dumps(req)])
    assert res == []


def test_tools_list_returns_declared_tools():
    req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    res = _run([json.dumps(req)])
    tools = res[0]["result"]["tools"]
    names = {t["name"] for t in tools}
    assert "get_attached_disks" in names
    assert "get_smart_telemetry" in names
    assert "get_hardware_diagnostics" in names
    assert "get_prognosis" in names


def test_tools_call_wraps_legacy_backend_result():
    req = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "get_attached_disks", "arguments": {}},
    }
    with patch("core.mcp_server.handle_request", return_value={"ok": True, "meta": {"x": 1}, "data": {"a": 1}}):
        res = _run([json.dumps(req)])
    result = res[0]["result"]
    assert result["isError"] is False
    assert "structuredContent" in result
    assert result["structuredContent"]["ok"] is True
    assert result["structuredContent"]["data"]["a"] == 1


def test_tools_call_error_marks_is_error_true():
    req = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "unknown_tool", "arguments": {}},
    }
    with patch(
        "core.mcp_server.handle_request",
        return_value={"ok": False, "meta": {"x": 1}, "error": {"code": "unknown_tool", "message": "x", "retryable": False}},
    ):
        res = _run([json.dumps(req)])
    assert res[0]["result"]["isError"] is True


def test_method_not_found_returns_jsonrpc_error():
    req = {"jsonrpc": "2.0", "id": 5, "method": "no/such/method", "params": {}}
    res = _run([json.dumps(req)])
    assert res[0]["error"]["code"] == -32601


def test_parse_error_returns_jsonrpc_parse_error():
    res = _run(["{bad json"])
    assert res[0]["error"]["code"] == -32700


def test_batch_request_returns_batch_response():
    batch = [
        {"jsonrpc": "2.0", "id": 10, "method": "ping", "params": {}},
        {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}},
    ]
    res = _run([json.dumps(batch)])
    assert len(res) == 1
    assert isinstance(res[0], list)
    ids = {msg["id"] for msg in res[0]}
    assert ids == {10, 11}


def test_empty_batch_returns_invalid_request_error():
    res = _run([json.dumps([])])
    assert len(res) == 1
    assert res[0]["error"]["code"] == -32600


def test_tools_list_changed_notification_emitted_on_registry_change():
    from core import mcp_server as m

    orig = m._handle_jsonrpc_request

    def _wrapped(req, helper_path):
        resp = orig(req, helper_path)
        if isinstance(req, dict) and req.get("method") == "ping":
            m._TOOLS_REGISTRY_VERSION += 1
        return resp

    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}),
    ]
    with patch("core.mcp_server._handle_jsonrpc_request", side_effect=_wrapped):
        res = _run(lines)
    assert any(msg.get("method") == "notifications/tools/list_changed" for msg in res)
