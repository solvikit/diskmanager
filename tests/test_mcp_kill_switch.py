"""Выключатель «Доступ ИИ» (MCP): при выключении сервер ничего не отдаёт."""
from __future__ import annotations

from pathlib import Path

import pytest

from core import mcp_server


class _Cfg:
    def __init__(self, on: bool):
        self._on = on

    def getbool(self, section, key):
        assert (section, key) == ("mcp", "enabled")
        return self._on


def _patch_cfg(monkeypatch, on):
    monkeypatch.setattr("core.app_config.AppConfig", lambda *a, **k: _Cfg(on))
    # Файл должен существовать; личный config.ini есть не в каждой копии проекта.
    monkeypatch.setattr("core.app_config._CONFIG_PATH", Path(__file__))
    # _mcp_enabled кэширует по mtime конфига — мок заменяет сам конфиг,
    # поэтому кэш сбрасываем явно.
    mcp_server._mcp_cfg_cache = None


def test_enabled_reads_config(monkeypatch):
    _patch_cfg(monkeypatch, True)
    assert mcp_server._mcp_enabled() is True
    _patch_cfg(monkeypatch, False)
    assert mcp_server._mcp_enabled() is False


def test_config_error_means_disabled(monkeypatch):
    def boom(*a, **k):
        raise OSError("config unreadable")
    monkeypatch.setattr("core.app_config.AppConfig", boom)
    assert mcp_server._mcp_enabled() is False


def test_disabled_blocks_tool_call_without_running_handler(monkeypatch):
    _patch_cfg(monkeypatch, False)
    called = []
    monkeypatch.setitem(mcp_server._TOOLS, "get_attached_disks",
                        lambda a, h: called.append(1) or mcp_server._ok({}))
    resp = mcp_server.handle_request({"tool": "get_attached_disks", "arguments": {}})
    assert resp["ok"] is False
    assert resp["error"]["code"] == mcp_server.ERR_MCP_DISABLED
    assert called == []


def test_disabled_hides_tools_from_list(monkeypatch):
    _patch_cfg(monkeypatch, False)
    resp = mcp_server._handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, None)
    assert resp["result"]["tools"] == []


def test_toggle_takes_effect_without_restart(monkeypatch):
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    _patch_cfg(monkeypatch, True)
    assert mcp_server._handle_jsonrpc_request(req, None)["result"]["tools"]
    _patch_cfg(monkeypatch, False)
    assert mcp_server._handle_jsonrpc_request(req, None)["result"]["tools"] == []


def test_enable_mid_session_emits_list_changed(monkeypatch):
    """Включение доступа внутри живой сессии должно давать
    notifications/tools/list_changed — иначе клиент видит пустой список
    до переподключения."""
    import io
    import json as _json
    from unittest.mock import patch as _patch

    state = {"enabled": False}
    _patch_cfg(monkeypatch, False)

    def requests():
        for req in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ):
            yield _json.dumps(req)
        state["enabled"] = True
        yield _json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"})

    out = io.StringIO()
    with _patch.object(mcp_server, "_mcp_enabled",
                       lambda: state["enabled"]):
        mcp_server.run_mcp_jsonrpc_server(
            input_stream=requests(), output_stream=out)

    messages = [_json.loads(line) for line in out.getvalue().splitlines()]
    tools = next(m["result"]["tools"] for m in messages if m.get("id") == 2)
    assert tools == []
    notifications = [
        m for m in messages
        if m.get("method") == "notifications/tools/list_changed"]
    assert notifications, "после включения клиент не узнал о новых tools"
