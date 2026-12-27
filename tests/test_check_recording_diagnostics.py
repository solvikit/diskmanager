"""R0b: запись проверок в историю из обработчиков diagnostics_by_type_view.

Покрывает виды: flash_f3 (_on_fake_done), seek_test (_on_seek_done),
read_zones (_on_areas_done), error_log (_on_errlog_done) и действие
interface_test (_on_iface_qd_done: qd_limit / qd_restore).
Правило: ошибка выполнения (helper не ответил, res.error, нет прав)
— не результат проверки и не пишется.
"""
from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")

import ui.views.diagnostics_by_type_view as mod  # noqa: E402
from tests.test_diagnostics_by_type_view import (  # noqa: E402
    _DeferredWorker, _make_view, _make_view_deferred, _qd_done)


def _record_spy(monkeypatch):
    """Подменить record_check шпионом; вернуть список вызовов."""
    recorded = []
    import core.check_recorder as cr
    monkeypatch.setattr(
        cr, "record_check",
        lambda *a, **kw: recorded.append((a, kw)) or True)
    return recorded


def _flash_done(view, device, res):
    """Вызвать _on_fake_done как от живой проверки (валидный токен)."""
    token = object()
    view._active_flash_checks[device] = token
    view._on_fake_done(device, token, res)


def _seek_done(view, device, res, ident=None):
    """Вызвать _on_seek_done как от живого запроса (валидный токен)."""
    token = object()
    if ident is None:
        ident = view._iface_conn_ids(device)
    view._seek_running[device] = (token, ident)
    view._on_seek_done(res, device, token)


# ---------------------------------------------------------------------------
# flash_f3 — _on_fake_done
# ---------------------------------------------------------------------------

def test_flash_f3_passed_recorded(monkeypatch):
    """Честный объём → flash_f3/passed с числами и строками f3."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sda", {
        "ok": True, "fake": False, "ok_sectors": 1974271,
        "lost_sectors": 0, "ok_h": "964.00 MB", "lost_h": "0.00 B",
        "read_speed": "835.91 MB/s", "write_speed": "80.00 MB/s"})
    assert len(recorded) == 1
    args, _kw = recorded[0]
    assert args[:3] == ("/dev/sda", "flash_f3", "passed")
    m = args[3]
    assert m["ok_sectors"] == 1974271 and m["lost_sectors"] == 0
    assert m["read_speed"] == "835.91 MB/s"
    view.deleteLater()


def test_flash_f3_fake_recorded_failed(monkeypatch):
    """Подделка (fake=True, потерянные сектора) → flash_f3/failed."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sda", {
        "ok": True, "fake": True, "ok_sectors": 1000,
        "lost_sectors": 244832, "lost_h": "119.55 MB"})
    args, _kw = recorded[0]
    assert args[2] == "failed"
    assert args[3]["lost_sectors"] == 244832
    view.deleteLater()


@pytest.mark.parametrize("err", [
    "not_mounted", "f3_missing", "no_space", "mount_gone",
    "mount_mismatch", "run_error", "write_failed", "read_failed"])
def test_flash_f3_execution_error_not_recorded(monkeypatch, err):
    """Проверка не состоялась (res.error) — записи нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sda", {"ok": False, "error": err})
    assert recorded == []
    view.deleteLater()


def test_flash_f3_cancelled_recorded_aborted(monkeypatch):
    """Остановка пользователем — прогон был → aborted (как badblocks)."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sda", {"ok": False, "error": "cancelled"})
    args, _kw = recorded[0]
    assert args[1] == "flash_f3" and args[2] == "aborted"
    view.deleteLater()


def test_flash_f3_unparsed_result_not_recorded(monkeypatch):
    """fake=None (вывод f3 не разобран) — итога нет, не пишем."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sda", {"ok": True, "fake": None})
    assert recorded == []
    view.deleteLater()


def test_flash_f3_noncurrent_device_still_recorded(monkeypatch):
    """Ушли с диска во время проверки: прогон состоялся — запись для
    device всё равно создаётся (токен = принадлежность подключению)."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    _flash_done(view, "/dev/sdb", {"ok": True, "fake": False,
                                   "ok_sectors": 10})
    assert len(recorded) == 1
    assert recorded[0][0][0] == "/dev/sdb"
    view.deleteLater()


def test_flash_f3_stale_token_not_recorded(monkeypatch):
    """Протухший токен (диск вынули) — результат отброшен, записи нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    view._active_flash_checks["/dev/sda"] = object()  # другой токен
    view._on_fake_done("/dev/sda", object(), {"ok": True, "fake": False})
    assert recorded == []
    view.deleteLater()


# ---------------------------------------------------------------------------
# seek_test — _on_seek_done
# ---------------------------------------------------------------------------

def test_seek_test_passed_recorded(monkeypatch):
    """Равномерные задержки → seek_test/passed с ms-метриками."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {
        "ok": True, "pattern": "butterfly", "count": 200, "errors": 0,
        "min_ms": 0.4, "avg_ms": 8.2, "p50_ms": 7.9,
        "p95_ms": 12.0, "max_ms": 21.0})
    assert len(recorded) == 1
    args, _kw = recorded[0]
    assert args[:3] == ("/dev/sda", "seek_test", "passed")
    m = args[3]
    assert m["count"] == 200 and m["errors"] == 0
    assert m["p50_ms"] == 7.9 and m["p95_ms"] == 12.0
    assert m["pattern"] == "butterfly"
    view.deleteLater()


def test_seek_test_spread_recorded_warning(monkeypatch):
    """p95 > 3×p50 (как в тексте «разброс задержек») → warning."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {
        "ok": True, "count": 200, "errors": 0,
        "min_ms": 0.4, "avg_ms": 40.0, "p50_ms": 7.0,
        "p95_ms": 90.0, "max_ms": 120.0})
    assert recorded[0][0][2] == "warning"
    view.deleteLater()


def test_seek_test_errors_recorded_warning(monkeypatch):
    """Часть обращений с ошибкой → warning даже при нормальных задержках."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {
        "ok": True, "count": 200, "errors": 3,
        "min_ms": 0.4, "avg_ms": 8.0, "p50_ms": 7.0,
        "p95_ms": 12.0, "max_ms": 20.0})
    assert recorded[0][0][2] == "warning"
    view.deleteLater()


def test_seek_test_execution_error_not_recorded(monkeypatch):
    """ok=False (helper не смог) — записи нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {"ok": False, "error": "open_failed"})
    assert recorded == []
    view.deleteLater()


def test_seek_test_unknown_identity_not_recorded(monkeypatch):
    """Идентичность подключения не подтверждена — успешное измерение
    не показываем и не пишем (могли измерить заместителя)."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {
        "ok": True, "count": 100, "errors": 0,
        "min_ms": 1, "avg_ms": 8, "p50_ms": 7, "p95_ms": 12, "max_ms": 20},
        ident=("", ""))
    assert recorded == []
    view.deleteLater()


def test_seek_test_foreign_identity_not_recorded(monkeypatch):
    """ident запроса не совпал с текущим подключением — записи нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _seek_done(view, "/dev/sda", {
        "ok": True, "count": 100, "errors": 0,
        "min_ms": 1, "avg_ms": 8, "p50_ms": 7, "p95_ms": 12, "max_ms": 20},
        ident=("", "ANOTHER-SERIAL"))
    assert recorded == []
    view.deleteLater()


def test_seek_test_noncurrent_device_recorded(monkeypatch):
    """Ответ для не показанного диска с подтверждённой идентичностью —
    экран не трогаем, но прогон пишется (device своего устройства)."""
    from core.device_state_store import DeviceSnapshot
    recorded = _record_spy(monkeypatch)
    view, store = _make_view(monkeypatch, "hdd")
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", model="M", serial="S2",
        capacity_bytes=1, device_type="HDD")
    view.set_device("/dev/sda")
    ident = ("", "S2")  # serial sdb на момент запроса
    _seek_done(view, "/dev/sdb", {
        "ok": True, "count": 100, "errors": 0,
        "min_ms": 1, "avg_ms": 8, "p50_ms": 7, "p95_ms": 12, "max_ms": 20},
        ident=ident)
    assert len(recorded) == 1
    assert recorded[0][0][0] == "/dev/sdb"
    view.deleteLater()


# ---------------------------------------------------------------------------
# read_zones — _on_areas_done (HPA/DCO/ATA Security)
# ---------------------------------------------------------------------------

def test_read_zones_clean_recorded_info(monkeypatch):
    """Все области в порядке → read_zones/info с флагами состояния."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._record_areas_check("/dev/sda", {
        "ok": True,
        "hpa": {"available": True, "enabled": False},
        "dco": {"available": True},
        "security": {"available": True, "supported": True,
                     "enabled": False, "locked": False,
                     "frozen": True, "expired": False}})
    assert len(recorded) == 1
    args, _kw = recorded[0]
    assert args[:3] == ("/dev/sda", "read_zones", "info")
    m = args[3]
    assert m["hpa_enabled"] == 0 and m["sec_locked"] == 0
    assert m["sec_frozen"] == 1 and m["dco_available"] == 1
    view.deleteLater()


@pytest.mark.parametrize("res", [
    {"ok": True,
     "hpa": {"available": True, "enabled": True,
             "max_current": 100, "max_native": 200},
     "dco": {"available": False}, "security": {"available": False}},
    {"ok": True,
     "hpa": {"available": True, "enabled": False},
     "dco": {"available": True},
     "security": {"available": True, "supported": True,
                  "enabled": True, "locked": True,
                  "frozen": False, "expired": False}},
])
def test_read_zones_findings_recorded_warning(monkeypatch, res):
    """HPA включён либо диск ЗАБЛОКИРОВАН → warning."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._record_areas_check("/dev/sda", res)
    assert recorded[0][0][2] == "warning"
    view.deleteLater()


def test_read_zones_error_not_recorded(monkeypatch):
    """Не удалось получить сведения — записи нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._record_areas_check("/dev/sda", {"ok": False, "error": "helper_auth_denied"})
    view._record_areas_check("/dev/sda", Exception("boom"))
    assert recorded == []
    view.deleteLater()


# ---------------------------------------------------------------------------
# error_log — _on_errlog_done
# ---------------------------------------------------------------------------

def test_error_log_empty_recorded_passed(monkeypatch):
    """Пустой журнал («ошибок нет») → error_log/passed."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._record_errlog_check("/dev/sda", {"ok": True, "stdout": ""})
    args, _kw = recorded[0]
    assert args[:3] == ("/dev/sda", "error_log", "passed")
    assert args[3]["lines"] == 0
    view.deleteLater()


def test_error_log_nvme_entries_recorded_warning(monkeypatch):
    """NVMe: разобранные записи журнала — это ошибки диска → warning."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "nvme", device_type="NVMe")
    view.set_device("/dev/sda")
    view._record_errlog_check("/dev/sda", {
        "ok": True, "stdout": '{"errors":[{"x":1},{"x":2}]}',
        "data": {"errors": [{"x": 1}, {"x": 2}]}})
    args, _kw = recorded[0]
    assert args[2] == "warning"
    assert args[3]["entries"] == 2
    view.deleteLater()


def test_error_log_raw_text_recorded_info(monkeypatch):
    """Сырой sg_logs-текст есть, но записей не разобрать → info."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._record_errlog_check("/dev/sda", {"ok": True, "stdout": "log page 1\nlog page 2"})
    args, _kw = recorded[0]
    assert args[2] == "info"
    assert args[3]["lines"] == 2
    view.deleteLater()


def test_error_log_failure_not_recorded(monkeypatch):
    """res.error и ok=False (команда упала) — записей нет."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._record_errlog_check("/dev/sda", {"error": "pkexec_not_found"})
    view._record_errlog_check("/dev/sda", {"ok": False, "returncode": 1, "stdout": ""})
    assert recorded == []
    view.deleteLater()


# ---------------------------------------------------------------------------
# Смена диска во время запроса — запись идёт на исходный диск (always)
# ---------------------------------------------------------------------------

def _snaps():
    return {
        "/dev/sda": {"serial": "S1", "model": "Disk A", "device_type": "HDD"},
        "/dev/sdb": {"serial": "S2", "model": "Disk B", "device_type": "HDD"},
    }


def test_areas_records_original_device_after_switch(monkeypatch):
    """Ответ «Области» пришёл после смены диска: пишем на /dev/sda,
    текст на экране не меняем."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view_deferred(
        monkeypatch, "hdd", _snaps())
    monkeypatch.setattr(
        mod.privileged_helper, "drive_areas_info_via_helper",
        lambda *a, **kw: {"ok": True, "hpa": {"available": True,
                                             "enabled": True},
                          "dco": {}, "security": {}})
    view.set_device("/dev/sda")
    view._on_areas()
    worker = _DeferredWorker.instances[-1]
    view.set_device("/dev/sdb")  # gen-гард сделает ответ «протухшим»
    worker.run()
    # Запись — на исходный диск (проверка состоялась)
    assert recorded and recorded[0][0][0] == "/dev/sda"
    assert recorded[0][0][1] == "read_zones"
    view.deleteLater()


def test_errlog_records_original_device_after_switch(monkeypatch):
    """Ответ журнала пришёл после смены диска: пишем на /dev/sda."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view_deferred(
        monkeypatch, "hdd", _snaps())
    monkeypatch.setattr(
        mod.privileged_helper, "sg_logs_via_helper",
        lambda *a, **kw: {"ok": True, "stdout": "log page 1"})
    view.set_device("/dev/sda")
    view._on_errlog()
    worker = _DeferredWorker.instances[-1]
    view.set_device("/dev/sdb")
    worker.run()
    assert recorded and recorded[0][0][0] == "/dev/sda"
    assert recorded[0][0][1] == "error_log"
    view.deleteLater()


# ---------------------------------------------------------------------------
# interface_test — действие _on_iface_qd_done (qd_limit / qd_restore)
# ---------------------------------------------------------------------------

def test_iface_qd_limit_recorded_passed(monkeypatch):
    """Ограничение очереди применено → interface_test/passed,
    action=qd_limit."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _qd_done(view, {"ok": True, "depth": 1, "prev_depth": 31}, "/dev/sda")
    args, _kw = recorded[0]
    assert args[:3] == ("/dev/sda", "interface_test", "passed")
    m = args[3]
    assert m["action"] == "qd_limit"
    assert m["depth"] == 1 and m["prev_depth"] == 31
    view.deleteLater()


def test_iface_qd_restore_recorded(monkeypatch):
    """«Вернуть как было» → action=qd_restore."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _qd_done(view, {"ok": True, "depth": 31}, "/dev/sda", restore=True)
    args, _kw = recorded[0]
    assert args[2] == "passed"
    assert args[3]["action"] == "qd_restore"
    view.deleteLater()


def test_iface_qd_refusal_recorded_failed(monkeypatch):
    """Helper ответил отказом (ok есть, но False) — действие не
    удалось → failed (план: «действие» пишется с result=удалось ли)."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _qd_done(view, {"ok": False, "error": "device_changed"}, "/dev/sda")
    args, _kw = recorded[0]
    assert args[2] == "failed"
    assert args[3]["error"] == "device_changed"
    view.deleteLater()


def test_iface_qd_transport_error_not_recorded(monkeypatch):
    """Ответ без ключа ok (helper не запускался: нет pkexec, timeout) —
    не результат действия, не пишется."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _qd_done(view, {"error": "pkexec_not_found"}, "/dev/sda")
    _qd_done(view, Exception("worker died"), "/dev/sda")
    assert recorded == []
    view.deleteLater()


def test_iface_qd_stale_token_not_recorded(monkeypatch):
    """Ответ чужого токена (запрос инвалидирован) — не пишется."""
    recorded = _record_spy(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._iface_qd_pending["/dev/sda"] = object()  # владелец — другой токен
    view._on_iface_qd_done(
        {"ok": True, "depth": 1, "prev_depth": 31}, "/dev/sda",
        object(), ("", "S1"), restore=False)
    assert recorded == []
    view.deleteLater()
