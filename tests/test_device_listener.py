"""Tests for core.device_listener — DeviceListener and Hardware Fallback Mode.

Run: venv/bin/python3 -m pytest tests/test_device_listener.py -v
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
except Exception:
    pytest.skip("PyQt6 not available", allow_module_level=True)

from core.device_listener import (
    DeviceListener,
    HardwareFaultReport,
    collect_kernel_errors,
    collect_sysfs_state,
    collect_sata_link_speed,
    collect_pcie_link,
    collect_bypass_probe,
    run_hardware_fallback,
    _KERNEL_FAULT_RE,
)


# ---------------------------------------------------------------------------
# HardwareFaultReport
# ---------------------------------------------------------------------------

class TestHardwareFaultReport:
    def test_to_dict_has_required_keys(self):
        r = HardwareFaultReport(device="/dev/sda")
        d = r.to_dict()
        for key in ("device", "timestamp", "kernel_errors", "sysfs_state",
                    "sata_link_speed", "pcie_lnkcap", "pcie_lnksta",
                    "pcie_degraded", "bypass_probe", "summary"):
            assert key in d

    def test_device_preserved(self):
        r = HardwareFaultReport(device="/dev/nvme0")
        assert r.to_dict()["device"] == "/dev/nvme0"

    def test_defaults(self):
        r = HardwareFaultReport(device="/dev/sda")
        assert r.kernel_errors == []
        assert r.pcie_degraded is False
        assert r.sysfs_state is None


# ---------------------------------------------------------------------------
# Kernel fault regex
# ---------------------------------------------------------------------------

class TestKernelFaultRegex:
    def test_matches_io_error(self):
        assert _KERNEL_FAULT_RE.search("kernel: I/O error, dev sda, sector 0")

    def test_matches_comreset(self):
        assert _KERNEL_FAULT_RE.search("ata1: COMRESET failed (errno=-16)")

    def test_matches_failed_command(self):
        assert _KERNEL_FAULT_RE.search("ata2.00: failed command: READ FPDMA QUEUED")

    def test_matches_nvme_timeout(self):
        assert _KERNEL_FAULT_RE.search("nvme nvme0: I/O 1 QID 0 timeout")

    def test_matches_blk_update(self):
        assert _KERNEL_FAULT_RE.search("blk_update_request: I/O error, dev sdb, sector 0")

    def test_no_match_normal_line(self):
        assert not _KERNEL_FAULT_RE.search("kernel: EXT4-fs (sda1): mounted filesystem")

    def test_case_insensitive(self):
        assert _KERNEL_FAULT_RE.search("ATA1: COMRESET FAILED")


# ---------------------------------------------------------------------------
# collect_kernel_errors
# ---------------------------------------------------------------------------

class TestCollectKernelErrors:
    def test_returns_list(self):
        with patch("core.device_listener._run", return_value=""):
            result = collect_kernel_errors("/dev/sda")
        assert isinstance(result, list)

    def test_filters_matching_lines(self):
        fake_log = (
            "kernel: normal line\n"
            "kernel: I/O error, dev sda, sector 0\n"
            "kernel: another normal line\n"
            "kernel: COMRESET failed on sda\n"
        )
        with patch("core.device_listener._run", return_value=fake_log):
            result = collect_kernel_errors("/dev/sda")
        assert len(result) == 2
        assert any("I/O error" in l for l in result)
        assert any("COMRESET" in l for l in result)

    def test_caps_at_20_lines(self):
        # Generate 30 matching lines
        fake_log = "\n".join(
            [f"kernel: I/O error, dev sda, sector {i}" for i in range(30)]
        )
        with patch("core.device_listener._run", return_value=fake_log):
            result = collect_kernel_errors("/dev/sda")
        assert len(result) <= 20

    def test_empty_log_returns_empty(self):
        with patch("core.device_listener._run", return_value=""):
            result = collect_kernel_errors("/dev/sda")
        assert result == []


# ---------------------------------------------------------------------------
# collect_sysfs_state
# ---------------------------------------------------------------------------

class TestCollectSysfsState:
    def test_returns_state_string(self, tmp_path):
        dev_name = "sda"
        state_dir = tmp_path / "sys" / "block" / dev_name / "device"
        state_dir.mkdir(parents=True)
        (state_dir / "state").write_text("running\n")

        with patch("core.device_listener.Path") as MockPath:
            # Make Path("/sys/block/sda/device/state") point to our tmp file
            real_path = state_dir / "state"
            MockPath.return_value = real_path
            # Use real Path for other calls
            import core.device_listener as dl
            original_path = dl.Path
            dl.Path = Path
            result = collect_sysfs_state(str(tmp_path / "dev" / dev_name))
            dl.Path = original_path

    def test_returns_none_on_missing(self):
        result = collect_sysfs_state("/dev/nonexistent_device_xyz")
        assert result is None


# ---------------------------------------------------------------------------
# collect_pcie_link
# ---------------------------------------------------------------------------

class TestCollectPcieLink:
    def test_non_nvme_returns_none(self):
        cap, sta, degraded = collect_pcie_link("/dev/sda")
        assert cap is None
        assert sta is None
        assert degraded is False

    def test_nvme_no_bdf_returns_none(self):
        with patch("core.device_listener._find_nvme_bdf", return_value=None):
            cap, sta, degraded = collect_pcie_link("/dev/nvme0")
        assert cap is None
        assert sta is None
        assert degraded is False

    def test_nvme_degraded_detected(self):
        fake_lspci = (
            "LnkCap: Port #0, Speed 8GT/s, Width x4, ASPM L0s L1\n"
            "LnkSta: Speed 8GT/s, Width x1\n"
        )
        with patch("core.device_listener._find_nvme_bdf", return_value="0000:01:00.0"), \
             patch("core.device_listener._run", return_value=fake_lspci):
            cap, sta, degraded = collect_pcie_link("/dev/nvme0")
        assert degraded is True
        assert "x4" in cap
        assert "x1" in sta

    def test_nvme_not_degraded(self):
        fake_lspci = (
            "LnkCap: Port #0, Speed 8GT/s, Width x4, ASPM L0s L1\n"
            "LnkSta: Speed 8GT/s, Width x4\n"
        )
        with patch("core.device_listener._find_nvme_bdf", return_value="0000:01:00.0"), \
             patch("core.device_listener._run", return_value=fake_lspci):
            cap, sta, degraded = collect_pcie_link("/dev/nvme0")
        assert degraded is False


# ---------------------------------------------------------------------------
# collect_bypass_probe
# ---------------------------------------------------------------------------

class TestCollectBypassProbe:
    def test_nvme_uses_nvme_id_ctrl(self):
        with patch("core.device_listener._run", return_value="NVME Identify Controller\n") as mock_run:
            result = collect_bypass_probe("/dev/nvme0")
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "nvme"
        assert result == "NVME Identify Controller"

    def test_sata_uses_sg_inq(self):
        with patch("core.device_listener._run", return_value="standard INQUIRY data\n") as mock_run:
            result = collect_bypass_probe("/dev/sda")
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "sg_inq"
        assert result == "standard INQUIRY data"

    def test_returns_none_on_empty(self):
        with patch("core.device_listener._run", return_value=""):
            result = collect_bypass_probe("/dev/sda")
        assert result is None


# ---------------------------------------------------------------------------
# run_hardware_fallback
# ---------------------------------------------------------------------------

class TestRunHardwareFallback:
    def test_returns_report(self):
        with patch("core.device_listener.collect_kernel_errors", return_value=[]), \
             patch("core.device_listener.collect_sysfs_state", return_value="running"), \
             patch("core.device_listener.collect_sata_link_speed", return_value=None), \
             patch("core.device_listener.collect_pcie_link", return_value=(None, None, False)), \
             patch("core.device_listener.collect_bypass_probe", return_value=None):
            report = run_hardware_fallback("/dev/sda")
        assert isinstance(report, HardwareFaultReport)
        assert report.device == "/dev/sda"

    def test_summary_contains_fault_info_on_errors(self):
        with patch("core.device_listener.collect_kernel_errors",
                   return_value=["I/O error, dev sda"]), \
             patch("core.device_listener.collect_sysfs_state", return_value="running"), \
             patch("core.device_listener.collect_sata_link_speed", return_value=None), \
             patch("core.device_listener.collect_pcie_link", return_value=(None, None, False)), \
             patch("core.device_listener.collect_bypass_probe", return_value=None):
            report = run_hardware_fallback("/dev/sda")
        assert "Обнаружены аппаратные ошибки" in report.summary

    def test_summary_no_errors(self):
        with patch("core.device_listener.collect_kernel_errors", return_value=[]), \
             patch("core.device_listener.collect_sysfs_state", return_value="running"), \
             patch("core.device_listener.collect_sata_link_speed", return_value=None), \
             patch("core.device_listener.collect_pcie_link", return_value=(None, None, False)), \
             patch("core.device_listener.collect_bypass_probe", return_value=None):
            report = run_hardware_fallback("/dev/sda")
        assert "не обнаружено" in report.summary

    def test_pcie_degraded_in_summary(self):
        with patch("core.device_listener.collect_kernel_errors", return_value=[]), \
             patch("core.device_listener.collect_sysfs_state", return_value="running"), \
             patch("core.device_listener.collect_sata_link_speed", return_value=None), \
             patch("core.device_listener.collect_pcie_link",
                   return_value=("LnkCap: Width x4", "LnkSta: Width x1", True)), \
             patch("core.device_listener.collect_bypass_probe", return_value=None):
            report = run_hardware_fallback("/dev/sda")
        assert report.pcie_degraded is True
        assert "PCIe" in report.summary


# ---------------------------------------------------------------------------
# DeviceListener — thread start/stop
# ---------------------------------------------------------------------------

class TestDeviceListenerStartStop:
    def test_starts_and_stops_cleanly(self):
        listener = DeviceListener(poll_interval=0.2)
        with patch.object(listener, "_scan_sysfs", return_value=set()):
            listener.start_listening()
            assert listener.isRunning()
            listener.stop_listening()
            finished = listener.wait(3000)
        assert finished
        assert not listener.isRunning()

    def test_stop_before_start_does_not_crash(self):
        listener = DeviceListener(poll_interval=0.2)
        listener.stop_listening()  # should not raise

    def test_double_start_is_safe(self):
        listener = DeviceListener(poll_interval=0.2)
        with patch.object(listener, "_scan_sysfs", return_value=set()):
            listener.start_listening()
            listener.start_listening()
            listener.stop_listening()
            listener.wait(3000)


# ---------------------------------------------------------------------------
# DeviceListener — hotplug signals (sysfs poll mode)
# ---------------------------------------------------------------------------

class TestDeviceListenerHotplug:
    def _wait_until(self, predicate, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            _app.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        _app.processEvents()
        return bool(predicate())

    def test_device_added_signal(self):
        added = []
        listener = DeviceListener(poll_interval=0.1)
        listener._use_udev = False  # force sysfs poll
        listener.device_added.connect(lambda d: added.append(d))

        initial = {"/dev/sda"}
        after = {"/dev/sda", "/dev/sdb"}

        call_count = [0]

        def fake_scan():
            call_count[0] += 1
            return initial if call_count[0] <= 1 else after

        with patch.object(listener, "_scan_sysfs", side_effect=fake_scan):
            listener.start_listening()
            assert self._wait_until(lambda: "/dev/sdb" in added, timeout=3.0)
            listener.stop_listening()
            listener.wait(3000)

        assert "/dev/sdb" in added

    def test_device_removed_signal(self):
        removed = []
        listener = DeviceListener(poll_interval=0.1)
        listener._use_udev = False
        listener.device_removed.connect(lambda d: removed.append(d))

        initial = {"/dev/sda", "/dev/sdb"}
        after = {"/dev/sda"}

        call_count = [0]

        def fake_scan():
            call_count[0] += 1
            return initial if call_count[0] <= 1 else after

        with patch.object(listener, "_scan_sysfs", side_effect=fake_scan):
            listener.start_listening()
            assert self._wait_until(lambda: "/dev/sdb" in removed, timeout=3.0)
            listener.stop_listening()
            listener.wait(3000)

        assert "/dev/sdb" in removed


# ---------------------------------------------------------------------------
# DeviceListener — trigger_hardware_fallback
# ---------------------------------------------------------------------------

class TestTriggerHardwareFallback:
    def test_emits_hardware_fault_detected(self):
        reports = []
        listener = DeviceListener()
        listener.hardware_fault_detected.connect(lambda r: reports.append(r))

        with patch("core.device_listener.run_hardware_fallback") as mock_fallback:
            mock_fallback.return_value = HardwareFaultReport(
                device="/dev/sda",
                summary="test fault",
                kernel_errors=["I/O error"],
            )
            listener.trigger_hardware_fallback("/dev/sda")

        assert len(reports) == 1
        assert reports[0]["device"] == "/dev/sda"
        assert reports[0]["summary"] == "test fault"


def test_media_faults_match_partition_names(monkeypatch):
    """`Buffer I/O error on dev sdb1` — ошибка раздела той же карты:
    имя с номером раздела принадлежит устройству (круг 4)."""
    import core.device_listener as dl
    lines = [
        "2025-01-01T10:00:01+00:00 host kernel: Buffer I/O error on dev sdb1, logical block 10",
        "2025-01-01T10:00:02+00:00 host kernel: Buffer I/O error on dev sdb2, logical block 20",
        "2025-01-01T10:00:03+00:00 host kernel: Buffer I/O error on dev sdz, logical block 1",
        "2025-01-01T10:00:04+00:00 host kernel: Buffer I/O error on dev sdbx, logical block 1",
    ]
    monkeypatch.setattr(dl, "_run", lambda *a, **k: "\n".join(lines))
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "1-3.4")
    res = dl.collect_media_faults("/dev/sdb", 1700000000.0)
    errs = res["errors"]
    assert len(errs) == 2            # sdb1 и sdb2 — наши; sdz и sdbx — нет
    assert res["warning"] is True


def test_media_line_ours_partition_suffix():
    """Имена разделов: sdb1 — раздел sdb; nvme0n1p2 — раздел nvme0n1;
    nvme0n10 — ДРУГОЙ контроллер (не совпадает с nvme0n1)."""
    import core.device_listener as dl
    f = dl._media_line_ours
    assert f("err on dev sdb1", "sdb", "")
    assert f("err on dev sdb15", "sdb", "")
    assert f("err on dev sdb", "sdb", "")
    assert f("err on dev mmcblk0p1", "mmcblk0", "")
    assert f("err on dev nvme0n1p2", "nvme0n1", "")
    assert not f("err on dev nvme0n10", "nvme0n1", "")
    assert not f("err on dev mmcblk1", "mmcblk0", "")
    assert not f("err on dev sdbx", "sdb", "")
    assert not f("err on dev sdbp", "sdb", "")
    assert not f("err on dev sdaa1", "sda", "")
    assert f("err on dev sdaa1", "sdaa", "")


def test_no_entries_sentinel_falls_back_to_dmesg(monkeypatch):
    """«-- No entries --» от journalctl — не данные: запасной dmesg
    должен отработать (круг 8)."""
    base = time.time() - 120
    dmesg = "".join(
        "{:s} usb 1-2: reset SuperSpeed USB device\n".format(
            time.strftime("%Y-%m-%dT%H:%M:%S,000000+00:00",
                          time.localtime(base + i)))
        for i in range(3))

    def fake_run(cmd):
        if cmd[0] == "journalctl":
            return "-- No entries --\n"
        return dmesg

    from core import device_listener as dl
    monkeypatch.setattr(dl, "_run", fake_run)
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "1-2")
    res = dl.collect_media_faults("/dev/sdb", since_ts=base - 10)
    assert res["warning"]
    assert len(res["reset_ts"]) == 3


def test_fractional_cutoff_excludes_earlier_same_second(monkeypatch):
    """Срез не округляется до секунды: ошибка в 10:00:00.1 при границе
    10:00:00.9 отсекается — иначе чужой сбой достанется новой карте
    (круг 10)."""
    journal = (
        "2026-12-30T22:00:00.100000+00:00 sdb: I/O error, dev sdb\n"
        "2026-12-30T22:00:00.950000+00:00 sdb: I/O error, dev sdb\n")

    def fake_run(cmd):
        return journal if cmd[0] == "journalctl" else ""

    from core import device_listener as dl
    monkeypatch.setattr(dl, "_run", fake_run)
    monkeypatch.setattr(dl, "_media_port_reader", lambda d: "")
    ts = dl._journal_ts("2026-12-30T22:00:00.900000+00:00 x")
    res = dl.collect_media_faults("/dev/sdb", since_ts=ts)
    assert len(res["errors"]) == 1
    assert ".950000" in res["errors"][0]
