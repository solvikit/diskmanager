from __future__ import annotations

import json
import socket
import threading
import time

import pytest


@pytest.fixture(autouse=True)
def _mcp_switch_on(monkeypatch):
    # Выключатель «Доступ ИИ» по умолчанию выключен — эти тесты проверяют работу сервера
    monkeypatch.setattr("core.mcp_server._mcp_enabled", lambda: True)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_tcp_server_initialize_roundtrip():
    from core.mcp_server import run_mcp_jsonrpc_tcp_server

    port = _free_port()
    t = threading.Thread(
        target=run_mcp_jsonrpc_tcp_server,
        kwargs={"host": "127.0.0.1", "port": port},
        daemon=True,
    )
    t.start()
    time.sleep(0.15)

    req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
        sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        data = sock.recv(8192).decode("utf-8").strip()

    resp = json.loads(data)
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] == 1
    assert "result" in resp
    assert "capabilities" in resp["result"]


def _call(name, arguments, *, trusted):
    from core.mcp_server import _handle_jsonrpc_request
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}
    return _handle_jsonrpc_request(req, None, trusted=trusted)


def test_tcp_untrusted_blocks_action_tools():
    """permit_id читается из /run/diskmanager-mcp любым локальным
    пользователем — на TCP действия по чужому разрешению закрыты."""
    resp = _call("remap_sector", {
        "permit_id": "a" * 32, "device_path": "/dev/sdz",
        "lba": 1000, "dry_run": False}, trusted=False)
    payload = resp["result"]["structuredContent"]
    assert payload["ok"] is False
    assert payload["error"]["code"] == "transport_untrusted"
    assert resp["result"]["isError"] is True


def test_tcp_untrusted_blocks_permit_request():
    """request_permit тоже действие: запускает root-брокер с pkexec-окном
    на машине владельца."""
    resp = _call("request_permit", {
        "device_path": "/dev/sdz", "ops": ["fsck-ext"]}, trusted=False)
    payload = resp["result"]["structuredContent"]
    assert payload["error"]["code"] == "transport_untrusted"


def test_tcp_untrusted_allows_readonly_tools():
    resp = _call("get_permit_status", {"permit_id": "nonexistent"},
                 trusted=False)
    payload = resp["result"]["structuredContent"]
    # инструмент прошёл транспортный гейт (ошибка — уже про permit)
    assert payload.get("error", {}).get("code") != "transport_untrusted"


def test_tcp_tools_list_hides_privileged():
    from core.mcp_server import _handle_jsonrpc_request, _PRIVILEGED_TOOLS
    resp = _handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
        None, trusted=False)
    names = {t["name"] for t in resp["result"]["tools"]}
    assert names.isdisjoint(_PRIVILEGED_TOOLS)
    assert "get_attached_disks" in names


def test_stdio_trusted_keeps_privileged_tools():
    from core.mcp_server import _handle_jsonrpc_request, _PRIVILEGED_TOOLS
    resp = _handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
        None, trusted=True)
    names = {t["name"] for t in resp["result"]["tools"]}
    assert _PRIVILEGED_TOOLS <= names
