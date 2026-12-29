"""Shared pytest fixtures/environment for the test suite."""

import gc
import os
import tempfile
from pathlib import Path

# Тесты бросают экраны без родителя, в программе ими владеет окно. Сборщик
# мусора удалял такой экран в случайный момент — под работающим потоком или
# посреди обхода виджетов в Qt — и ронял весь прогон.
gc.disable()

# Qt must run headless for all tests; set before any PyQt6 import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Тесты не трогают систему: вместо настоящих программ в PATH — заглушки.
# Иначе прогон показывал окна с паролем, а брошенные systemd-inhibit
# занимали все подключения к D-Bus и не давали компьютеру уснуть.
_STUBS = tempfile.TemporaryDirectory(prefix="dm-test-bin-")
for _tool, _body in {
        "pkexec": "echo 'Not authorized (test stub)' >&2; exit 127",
        "sudo": "exit 1",
        "udisksctl": "echo 'test stub' >&2; exit 1",
        # Пустая машина: иначе исход зависел от того, какой диск здесь системный.
        "lsblk": """echo '{"blockdevices": []}'""",
        "systemd-inhibit": "exec cat"}.items():
    _stub = Path(_STUBS.name) / _tool
    _stub.write_text(f"#!/bin/sh\n{_body}\n")
    _stub.chmod(0o755)
os.environ["PATH"] = _STUBS.name + os.pathsep + os.environ.get("PATH", "")

import pytest


@pytest.fixture(autouse=True)
def _isolated_crc_trend_state(tmp_path, monkeypatch):
    """Тесты не должны читать/писать реальный ~/.local/share/diskmanager/crc_trend.json."""
    import core.crc_trend as crc_trend
    monkeypatch.setattr(crc_trend, "STATE_PATH", tmp_path / "crc_trend.json")


@pytest.fixture(autouse=True)
def _no_real_card_reader(tmp_path, monkeypatch):
    """«/dev/sda» из теста на этой машине может быть пустым гнездом картридера."""
    import core.mounts as mounts
    monkeypatch.setattr(mounts, "_SYS_BLOCK", tmp_path / "no_sys_block")
    import core.device_state_store as device_state_store
    monkeypatch.setattr(device_state_store, "_SYS_BLOCK", tmp_path / "no_sys_block")


@pytest.fixture(autouse=True)
def _isolated_user_data(tmp_path, monkeypatch):
    """Тесты не пишут в настоящий домой каталог и в реальную history.db.

    Раньше сессии копирования из тестов (серийный SNA, /tmp/image.dd) попадали
    в ~/.local/share/diskmanager/recovery_sessions.jsonl пользователя.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    import core.check_recorder as check_recorder
    import core.history_store as history_store
    # _DB_PATH вычислялся при импорте модуля — подменяем, чтобы
    # HistoryStore() по умолчанию не трогал настоящую history.db
    monkeypatch.setattr(history_store, "_DB_PATH", tmp_path / "real_history.db")
    from core.history_store import HistoryStore
    store = HistoryStore(db_path=tmp_path / "history_for_checks.db")
    store.open()
    monkeypatch.setattr(check_recorder, "_store", store)


@pytest.fixture(autouse=True)
def _auto_accept_message_boxes(monkeypatch):
    """Подтверждения идут через ui.widgets.message_box.question → box.exec().

    Тесты, мокавшие QMessageBox.question на классе, больше не перехватывают
    эти вызовы — без автопринятия headless-сьют виснет на модальном exec().
    Тесты, которым нужен другой ответ, патчат `<модуль>._confirm_q`
    или QMessageBox.question напрямую.
    """
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(
        QMessageBox, "exec",
        lambda self, *a, **k: QMessageBox.StandardButton.Yes)
