"""D3: блок «Кабель и порт» на CheckCard — оба чтения, вердикт, история.

Проверяет сценарий DIAGNOSTICS_REDESIGN_PLAN §2: главная кнопка
«Проверить подключение» запускает чтение состояния канала и журнала
ядра, вердикт judge_link показывается карточкой, итог пишется в историю
(interface_test), действие «Снизить нагрузку на кабель» прячется при ok.
"""
from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QMessageBox

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")

import ui.views.diagnostics_by_type_view as mod
from tests.test_diagnostics_by_type_view import _make_view  # noqa: E402


# ---------------------------------------------------------------------------
# Подмена двух чтений карточки
# ---------------------------------------------------------------------------

def _patch_reads(monkeypatch, *, info=None, kernel=None, kernel_foreign=None,
                 kernel_exc=None, kernel_error=None):
    """Подменить чтения карточки: sysfs-линк (link_info) и журнал ядра
    через ata_error_scan_via_helper (pkexec). kernel — строки портового
    среза ЭТОГО диска (device_errors); kernel_foreign — чужие ошибки в
    общем срезе. Возвращает счётчики вызовов."""
    seen = {"link": 0, "kernel": 0}
    if info is None:
        info = {"ata": "7", "link": "link7", "speed": "6.0 Gbps",
                "speed_limit": "6.0 Gbps", "hw_speed_limit": "6.0 Gbps",
                "queue_depth": 31}

    def _li(_device):
        seen["link"] += 1
        return dict(info)

    own = list(kernel or [])
    foreign = list(kernel_foreign or [])

    def _scan(_device, **kw):
        seen["kernel"] += 1
        if kernel_exc is not None:
            raise kernel_exc
        if kernel_error is not None:
            return {"error": kernel_error}
        all_errors = own + foreign
        return {"ok": True, "source": "journalctl", "ata": "7",
                "count": len(all_errors), "errors": all_errors,
                "truncated": False, "device_errors": own}

    monkeypatch.setattr(mod.ata_link, "link_info", _li)
    monkeypatch.setattr(
        mod.privileged_helper, "ata_error_scan_via_helper", _scan)
    return seen


def _record_spy(monkeypatch):
    """Подменить record_check шпионом; вернуть список вызовов."""
    recorded = []
    import core.check_recorder as cr
    monkeypatch.setattr(
        cr, "record_check",
        lambda *a, **kw: recorded.append((a, kw)) or True)
    return recorded


def _crc_attr(raw: int):
    from core.device_state_store import SmartAttributeSnapshot
    return SmartAttributeSnapshot(
        attr_id=199, name="UDMA_CRC_Error_Count",
        value=200, worst=200, threshold=0, raw=raw)


# ---------------------------------------------------------------------------
# Карточка и главная кнопка
# ---------------------------------------------------------------------------

def test_iface_block_is_check_card(monkeypatch):
    """Блок интерфейса — CheckCard «Кабель и порт», не QGroupBox."""
    from ui.widgets.check_card import CheckCard
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert isinstance(view._iface_group, CheckCard)
    assert view._iface_group is view._iface_card
    view.deleteLater()


def test_iface_primary_runs_both_reads(monkeypatch):
    """«Проверить подключение» читает и состояние канала, и журнал ядра."""
    seen = _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    n_link = seen["link"]  # set_device уже опрашивал линк в _refresh_interface
    view._btn_iface_check.click()
    assert seen["link"] > n_link
    assert seen["kernel"] == 1
    view.deleteLater()


def test_iface_verdict_ok_shown(monkeypatch):
    """Чистые факты → вердикт ok «Подключение в порядке»."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    card = view._iface_card
    assert card.result_level() == "ok"
    assert "в порядке" in card.result_text().lower()
    view.deleteLater()


def test_iface_verdict_problem_shown(monkeypatch):
    """Растущий CRC (199) → вердикт problem с советом про кабель."""
    from core.crc_trend import is_crc_growing
    is_crc_growing("S1", 3)  # базовая точка: рост до 7 = «растёт»
    _patch_reads(monkeypatch)
    view, _ = _make_view(
        monkeypatch, "hdd",
        snap_fields={"serial": "S1", "smart_attributes": [_crc_attr(7)]})
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    card = view._iface_card
    assert card.result_level() == "problem"
    assert "кабел" in card.result_text().lower()
    view.deleteLater()


def test_iface_kernel_fault_lines_in_details(monkeypatch):
    """Строки журнала со сбоями линка → вердикт attention и
    «Технические подробности» карточки."""
    _patch_reads(monkeypatch, kernel=["ata7.00: hard resetting link"])
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    card = view._iface_card
    assert card.result_level() == "attention"
    assert "hard resetting link" in card.details_text()
    view.deleteLater()


# ---------------------------------------------------------------------------
# «Ещё действия»: ограничение очереди, AAM, восстановление
# ---------------------------------------------------------------------------

def test_iface_qd1_hidden_when_verdict_ok(monkeypatch):
    """Вердикт ok → действие «Снизить нагрузку» скрыто (нечего лечить)."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    assert view._iface_card.result_level() == "ok"
    assert not view._btn_iface_qd1.isVisible()
    view.deleteLater()


def test_iface_qd1_visible_when_problem(monkeypatch):
    """При problem действие «Снизить нагрузку» остаётся доступным."""
    from core.crc_trend import is_crc_growing
    is_crc_growing("S1", 3)
    _patch_reads(monkeypatch)
    view, _ = _make_view(
        monkeypatch, "hdd",
        snap_fields={"serial": "S1", "smart_attributes": [_crc_attr(7)]})
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    assert view._iface_card.result_level() == "problem"
    assert view._btn_iface_qd1.isVisible()
    view.deleteLater()


def test_iface_qd1_confirm_cancel_changes_nothing(monkeypatch):
    """Окно подтверждения показывается; «Отмена» ничего не меняет."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    asked = []

    def _question(*a, **kw):
        asked.append(a)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(mod, "_confirm_q", staticmethod(_question))
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(fn))
    view._on_iface_qd1()
    assert asked, "окно подтверждения не показано"
    text = asked[0][2]
    assert "одной команде" in text
    assert "перезагрузк" in text
    assert calls == []
    assert "/dev/sda" not in view._iface_qd_pending
    assert "/dev/sda" not in view._iface_saved_qd
    view.deleteLater()


def test_iface_qd1_confirm_apply_runs_helper(monkeypatch):
    """«Применить» в окне подтверждения запускает изменение очереди."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    monkeypatch.setattr(
        mod, "_confirm_q",
        staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Apply))
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(fn))
    view._on_iface_qd1()
    assert len(calls) == 1
    assert "/dev/sda" in view._iface_qd_pending
    view.deleteLater()


def test_iface_restore_visible_only_with_saved_depth(monkeypatch):
    """«Вернуть как было» видно, только когда есть сохранённая глубина."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._btn_iface_qd_restore.isVisible()
    view._iface_saved_qd["/dev/sda"] = (
        view._iface_conn_ids("/dev/sda"), 31)
    view._refresh_interface(view._store.device("/dev/sda"))
    assert view._btn_iface_qd_restore.isVisible()
    assert view._btn_iface_qd_restore.isEnabled()
    view.deleteLater()


def test_iface_aam_moved_to_extra_block(monkeypatch):
    """D4: AAM-функции не потеряны — переехали из меню карточки
    «Ещё действия» в свёрнутый блок «Дополнительно»."""
    _patch_reads(monkeypatch)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    # Действия очереди — видимые строки «кнопка + пояснение», не меню.
    from PyQt6.QtWidgets import QPushButton
    texts = [b.text() for b in view._iface_card.findChildren(QPushButton)]
    assert any("Снизить нагрузку" in t for t in texts)
    assert any("Вернуть как было" in t for t in texts)
    assert not any("AAM" in t for t in texts)
    # В «Дополнительно» — опрос и три уровня установки.
    from PyQt6.QtWidgets import QPushButton
    aam_btns = [b for b in view._aam_box.findChildren(QPushButton)
                if "AAM" in b.text()]
    assert len(aam_btns) >= 4  # «Статус AAM» + 128/254/выключить
    view.deleteLater()


# ---------------------------------------------------------------------------
# Запись в историю (interface_test)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("level,facts_kw,expected", [
    ("ok",     {}, "passed"),
    ("info",   {"info": {"ata": "7", "link": "link7", "speed": "1.5 Gbps",
                          "speed_limit": "6.0 Gbps",
                          "hw_speed_limit": "6.0 Gbps", "queue_depth": 31}},
               "info"),
    ("attention", {"kernel": ["ata7.00: hard resetting link"]}, "warning"),
])
def test_iface_record_check_written(monkeypatch, level, facts_kw, expected):
    """Вердикт пишется в историю видом interface_test с маппингом
    уровня на result (ok→passed, info→info, attention→warning)."""
    recorded = _record_spy(monkeypatch)
    _patch_reads(monkeypatch, **facts_kw)
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    assert view._iface_card.result_level() == level
    assert len(recorded) == 1
    args, _kw = recorded[0]
    assert args[0] == "/dev/sda"
    assert args[1] == "interface_test"
    assert args[2] == expected
    metrics = args[3]
    assert metrics["crc_errors"] == 0
    assert metrics["kernel_events"] == len(facts_kw.get("kernel") or [])
    assert "reason" in metrics
    view.deleteLater()


def test_iface_record_check_problem_failed(monkeypatch):
    """problem → result failed, reason=cable."""
    recorded = _record_spy(monkeypatch)
    from core.crc_trend import is_crc_growing
    is_crc_growing("S1", 3)
    _patch_reads(monkeypatch)
    view, _ = _make_view(
        monkeypatch, "hdd",
        snap_fields={"serial": "S1", "smart_attributes": [_crc_attr(7)]})
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    args, _kw = recorded[0]
    assert args[1] == "interface_test"
    assert args[2] == "failed"
    assert args[3]["crc_errors"] == 7
    assert args[3]["reason"] == "cable"
    view.deleteLater()


def test_iface_record_check_skipped_on_unknown(monkeypatch):
    """Нет вообще данных (USB-мост, журнал пуст) → unknown, запись не
    создаётся."""
    recorded = _record_spy(monkeypatch)
    _patch_reads(monkeypatch, info={"ata": None, "link": None,
                                    "speed": None, "speed_limit": None,
                                    "hw_speed_limit": None,
                                    "queue_depth": None})
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    assert view._iface_card.result_level() == "unknown"
    assert recorded == []
    view.deleteLater()


def test_iface_read_error_shows_rights_message(monkeypatch):
    """Ошибка чтения → «Не удалось проверить: нужны права
    администратора», запись в историю не создаётся."""
    recorded = _record_spy(monkeypatch)
    _patch_reads(monkeypatch, kernel_exc=PermissionError("denied"))
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    card = view._iface_card
    assert card.result_level() == "unknown"
    text = card.result_text()
    assert "Не удалось проверить" in text
    assert "прав" in text and "администратор" in text
    assert recorded == []
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью D5: helper-чтение журнала, чужие диски, смена диска во время проверки
# ---------------------------------------------------------------------------

def test_iface_foreign_disk_lines_not_in_verdict(monkeypatch):
    """Ошибки ДРУГОГО диска (общий срез журнала) не должны влиять на
    вердикт и историю этого диска — в факты идут только строки своего
    ata-порта (device_errors)."""
    _patch_reads(
        monkeypatch, kernel=[],
        kernel_foreign=["ata9.00: hard resetting link",
                        "ata9.00: failed command: READ FPDMA QUEUED"])
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    card = view._iface_card
    assert card.result_level() == "ok"
    view.deleteLater()


def test_iface_details_port_section_and_all_errors(monkeypatch):
    """Подробности: секция «Порт этого диска (ataN)» + общий срез."""
    _patch_reads(
        monkeypatch, kernel=["ata7.00: hard resetting link"],
        kernel_foreign=["ata9.00: failed command: READ FPDMA QUEUED"])
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    details = view._iface_card.details_text()
    assert "ata7" in details
    assert "hard resetting link" in details
    assert "ata9.00" in details        # общий срез тоже виден
    view.deleteLater()


def test_iface_helper_error_is_unknown_no_record(monkeypatch):
    """Отказ pkexec/ошибка helper'а — «нет доступа», запись не создаётся."""
    recorded = _record_spy(monkeypatch)
    _patch_reads(monkeypatch, kernel_error="pkexec_not_found")
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_iface_check.click()
    assert view._iface_card.result_level() == "unknown"
    assert recorded == []
    view.deleteLater()


def test_iface_switch_device_during_check_reenables_button(monkeypatch):
    """Смена диска во время проверки: запоздалый ответ отбрасывается по
    гену, а главная кнопка не должна остаться отключённой (set_busy
    выключил её, clear_result возвращает обратно)."""
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod2
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from tests.test_diagnostics_by_type_view import _DeferredWorker, _caps

    _DeferredWorker.instances = []
    monkeypatch.setattr(dc, "detect", lambda *a, **kw: _caps("hdd"))
    monkeypatch.setattr(mod2, "CallWorker", _DeferredWorker)
    _patch_reads(monkeypatch)
    store = DeviceStateStore()
    for path in ("/dev/sda", "/dev/sdb"):
        store._devices[path] = DeviceSnapshot(
            path=path, model="M", serial=path[-1],
            capacity_bytes=500_000_000_000, device_type="HDD")
    view = mod2.DiagnosticsByTypeView(
        store, helper_path="/tmp/fake-helper")
    try:
        view.set_device("/dev/sda")
        view._btn_iface_check.click()
        assert not view._iface_card._primary.isEnabled()   # set_busy
        view.set_device("/dev/sdb")                        # смена посреди проверки
        assert view._iface_card._primary.isEnabled()
    finally:
        view.close()
        view.deleteLater()
