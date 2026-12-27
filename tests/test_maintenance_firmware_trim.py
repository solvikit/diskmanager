"""Статус fstrim.timer, проверка прошивки через fwupd (чтение) и helper-команда."""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from core.firmware_check import check_firmware
from core.trim_status import get_trim_status

_helper_path = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_file_location("dm_helper_fw", _helper_path)
_helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helper)


def _cp(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


def _router(table):
    def run(cmd, **kw):
        for key, out in table.items():
            if key in " ".join(cmd):
                return out
        return _cp("", 1)
    return run


def test_trim_status_enabled_and_support():
    lsblk = json.dumps({"blockdevices": [{"name": "nvme1n1", "disc-max": "2T", "children": [
        {"name": "p4", "fstype": "ext4", "mountpoints": ["/"]},
        {"name": "p5", "fstype": None, "mountpoints": ["[SWAP]"]}]}]})
    run = _router({
        "is-enabled": _cp("enabled\n"),
        "show": _cp("ActiveState=active\nNextElapseUSecRealtime=Mon X\nLastTriggerUSec=Sun Y\n"),
        "lsblk": _cp(lsblk)})
    st = get_trim_status("/dev/nvme1n1", run)
    assert (st.timer, st.timer_active, st.disk_discard) == ("enabled", True, True)
    assert st.next_run == "Mon X" and st.mounts == [("/", "ext4", True)]


def test_trim_status_missing_timer_and_hdd():
    run = _router({"is-enabled": _cp("", 4, "not-found"),
                   "lsblk": _cp(json.dumps({"blockdevices": [{"name": "sda", "disc-max": "0B"}]}))})
    st = get_trim_status("/dev/sda", run)
    assert st.timer == "missing" and st.disk_discard is False


def _devices(flags, serial="SN1"):
    return json.dumps({"Devices": [{"Name": "DISK", "Vendor": "V", "Version": "1.0", "Serial": serial,
                                    "DeviceId": "abc", "Flags": flags}]})


def test_firmware_states():
    base = {"get-devices": _cp(_devices(["updatable", "require-ac"]))}
    # LVFS выключен -> нельзя говорить «обновлений нет»
    off = check_firmware("SN1", "", _router({**base, "get-remotes": _cp(json.dumps(
        {"Remotes": [{"Id": "lvfs", "Enabled": False}]}))}))
    assert off.state == "remote_disabled" and off.requires_ac
    on = {**base, "get-remotes": _cp(json.dumps({"Remotes": [{"Id": "lvfs", "Enabled": True}]}))}
    empty = {**on, "get-updates": _cp('{"Devices": []}', 2)}
    # LVFS не знает модель -> не «актуально», а «нет прошивок в каталоге»
    assert check_firmware("SN1", "", _router({**empty, "get-releases": _cp(
        '{"Error": {"Message": "No releases found"}}')})).state == "no_releases"
    assert check_firmware("SN1", "", _router({**empty, "get-releases": _cp(
        '{"Releases": [{"Version": "1.0"}]}')})).state == "up_to_date"
    rel = {"Devices": [{"Releases": [{"Version": "2.0", "Urgency": "high",
                                      "Description": "<p>Fixes <b>data loss</b></p>", "Issues": ["CVE-1"]}]}]}
    st = check_firmware("SN1", "", _router({**on, "get-updates": _cp(json.dumps(rel))}))
    assert st.state == "update_available" and st.releases[0].critical
    assert st.releases[0].description == "Fixes data loss"
    assert check_firmware("NOPE", "OTHER", _router(base)).state == "no_device"
    nu = _router({"get-devices": _cp(_devices(["internal"]))})
    assert check_firmware("SN1", "", nu).state == "not_updatable"


def test_helper_fstrim_timer_enable_fixed_command(capsys):
    with patch.object(_helper.subprocess, "run", return_value=_cp("", 0)) as run:
        import logging
        assert _helper._cmd_fstrim_timer_enable(logging.getLogger("t")) == 0
    assert run.call_args[0][0] == ["systemctl", "enable", "--now", "fstrim.timer"]
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_view_renders_trim_and_firmware_states():
    import os, sys
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    from core.device_state_store import DeviceStateStore
    from core.firmware_check import FirmwareRelease, FirmwareStatus
    from core.trim_status import TrimStatus
    from ui.views.maintenance_view import MaintenanceView

    view = MaintenanceView(DeviceStateStore())
    view._render_auto_trim(TrimStatus(timer="disabled", disk_discard=True, mounts=[("/x", "ntfs", False)]))
    # isVisible() ложно у нескрытого, но не показанного окна — проверяем явный флаг
    assert not view._btn_auto_trim.isHidden() and "выключен" in view._auto_trim_label.text()
    view._render_auto_trim(TrimStatus(timer="enabled", next_run="Mon"))
    assert view._btn_auto_trim.isHidden()
    view._render_firmware(FirmwareStatus("remote_disabled", device_name="D", vendor="V", current_version="1"))
    assert "LVFS отключён" in view._fw_label.text()
    rel = FirmwareRelease("2.0", urgency="critical", description="fix")
    view._render_firmware(FirmwareStatus("update_available", device_name="D", releases=[rel]))
    assert "важные исправления" in view._fw_label.text() and "fwupdmgr update" in view._fw_label.text()
    view.deleteLater()


def test_vendor_hints_for_known_models():
    from core.firmware_vendors import vendor_firmware_hint as hint
    assert hint("ST500DM002-1BD142").vendor == "Seagate"
    assert hint("WDC WD10EALX-559BA0").vendor.startswith("Western Digital")
    assert hint("WD5003AZEX-00K1GA0").vendor.startswith("Western Digital")
    assert hint("XPG MARS 980 BLADE", "ADATA Technology Co., Ltd.").vendor == "ADATA / XPG"
    assert hint("GIGABYTE AG514K1TB", "Phison").vendor == "GIGABYTE"
    assert hint("Samsung SSD 970 EVO").vendor == "Samsung"
    assert hint("NoName X1") is None
    assert all(h.url.startswith("https://") for h in (hint("ST1000DM010"), hint("Crucial CT500")))


def test_view_shows_vendor_link_when_lvfs_has_nothing():
    import os, sys
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    from core.device_state_store import DeviceStateStore
    from core.firmware_check import FirmwareStatus
    from ui.views.maintenance_view import MaintenanceView

    view = MaintenanceView(DeviceStateStore())
    view._render_firmware(FirmwareStatus("no_releases", device_name="ST500DM002-1BD142", vendor="Seagate"))
    assert "seagate.com/support/downloads" in view._fw_label.text()
    view.deleteLater()


def test_helper_timer_disable_fixed_command(capsys):
    import logging
    with patch.object(_helper.subprocess, "run", return_value=_cp("", 0)) as run:
        assert _helper._cmd_fstrim_timer_disable(logging.getLogger("t")) == 0
    assert run.call_args[0][0] == ["systemctl", "disable", "--now", "fstrim.timer"]


def test_helper_schedule_writes_dropin_and_default_removes(tmp_path, capsys):
    import logging
    log = logging.getLogger("t")
    dropin = tmp_path / "fstrim.timer.d" / "diskmanager.conf"
    with patch.object(_helper, "FSTRIM_DROPIN", dropin), \
         patch.object(_helper.subprocess, "run", return_value=_cp("", 0)) as run:
        assert _helper._cmd_fstrim_timer_schedule("daily", log) == 0
        assert dropin.read_text() == "[Timer]\nOnCalendar=\nOnCalendar=daily\n"
        calls = [c.args[0] for c in run.call_args_list]
        assert ["systemctl", "daemon-reload"] in calls and ["systemctl", "try-restart", "fstrim.timer"] in calls
        assert _helper._cmd_fstrim_timer_schedule("default", log) == 0
        assert not dropin.exists()
        # недопустимое значение не доходит до записи/systemctl
        run.reset_mock()
        assert _helper._cmd_fstrim_timer_schedule("hourly; rm -rf /", log) == 2
        run.assert_not_called()


def test_trim_status_schedule_names():
    show = "ActiveState=active\nTimersCalendar={ OnCalendar=*-*-* 00:00:00 ; next_elapse=X }\n"
    run = _router({"is-enabled": _cp("enabled\n"), "show": _cp(show), "lsblk": _cp("{}")})
    assert get_trim_status("/dev/x", run).schedule == "daily"


def test_view_timer_controls_follow_state():
    import os, sys
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    from core.device_state_store import DeviceStateStore
    from core.trim_status import TrimStatus
    from ui.views.maintenance_view import MaintenanceView

    view = MaintenanceView(DeviceStateStore())
    view._render_auto_trim(TrimStatus(timer="enabled", schedule="monthly"))
    assert not view._btn_auto_disable.isHidden() and not view._btn_auto_apply.isHidden()
    assert view._auto_period.currentData() == "monthly" and view._btn_auto_trim.isHidden()
    view._render_auto_trim(TrimStatus(timer="disabled"))
    assert view._btn_auto_disable.isHidden() and not view._btn_auto_trim.isHidden()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Запись проверки прошивки в историю (R0b)
# ---------------------------------------------------------------------------

def _record_spy(monkeypatch):
    """Подменить record_check шпионом; вернуть список вызовов."""
    recorded = []
    import core.check_recorder as cr
    monkeypatch.setattr(
        cr, "record_check",
        lambda *a, **kw: recorded.append((a, kw)) or True)
    return recorded


def _fw_view():
    import os, sys
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from core.device_state_store import DeviceStateStore
    from ui.views.maintenance_view import MaintenanceView
    view = MaintenanceView(DeviceStateStore())
    view._app_ref = app  # QApplication должен жить дольше виджета
    view._current_path = "/dev/sda"
    return view


def test_firmware_record_passed_and_warning(monkeypatch):
    from core.firmware_check import FirmwareRelease, FirmwareStatus
    rec = _record_spy(monkeypatch)
    view = _fw_view()
    view._render_firmware(FirmwareStatus(
        "up_to_date", device_name="D", vendor="V", current_version="1.0"))
    args, _ = rec[-1]
    assert args[:3] == ("/dev/sda", "firmware_check", "passed")
    assert args[3]["state"] == "up_to_date" and args[3]["current_version"] == "1.0"
    rel = FirmwareRelease("2.0", urgency="critical")
    view._render_firmware(FirmwareStatus(
        "update_available", current_version="1.0", releases=[rel]))
    args, _ = rec[-1]
    assert args[2] == "warning"
    m = args[3]
    assert m["updates_available"] == 1 and m["critical_updates"] == 1
    assert m["latest_version"] == "2.0"
    view.deleteLater()


def test_firmware_record_info_states(monkeypatch):
    from core.firmware_check import FirmwareStatus
    rec = _record_spy(monkeypatch)
    view = _fw_view()
    for state in ("no_releases", "no_device", "not_updatable", "remote_disabled"):
        view._render_firmware(FirmwareStatus(state))
        assert rec[-1][0][1:3] == ("firmware_check", "info"), state
    assert len(rec) == 4
    view.deleteLater()


def test_firmware_record_skipped_on_failure(monkeypatch):
    from core.firmware_check import FirmwareStatus
    rec = _record_spy(monkeypatch)
    view = _fw_view()
    view._render_firmware(FirmwareStatus("error", detail="fwupd упал"))
    view._render_firmware(FirmwareStatus("no_fwupd"))
    view._render_firmware(RuntimeError("boom"))
    assert rec == []
    view.deleteLater()


def test_firmware_record_uses_launched_device(monkeypatch):
    """Пользователь сменил диск, пока fwupd работал — запись идёт на
    диск, чей serial/model проверялись."""
    from core.firmware_check import FirmwareStatus
    rec = _record_spy(monkeypatch)
    view = _fw_view()
    view._current_path = "/dev/sdb"  # выбор сменился до ответа
    view._render_firmware(
        FirmwareStatus("update_available", current_version="1.0"),
        "/dev/sda")
    args, _ = rec[-1]
    assert args[0] == "/dev/sda"
    view.deleteLater()
