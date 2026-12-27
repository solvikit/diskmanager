"""tests/test_todo108_benchmark.py — Tests for TODO 10.8 Benchmark Module.

Covers:
  - HealthGatekeeper: all verdict paths (allow/confirm/stress/block)
  - BenchmarkManager: validate_target_path, block-device guard, fio JSON parser
  - BenchmarkWorker: fio_not_found signal, abort flow, cleanup contract
  - Data safety: raw block device target rejection
  - _DEFAULT_PROFILE: 4-test canonical matrix shape
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False


# ---------------------------------------------------------------------------
# HealthGatekeeper
# ---------------------------------------------------------------------------

class TestHealthGatekeeper:
    def _eval(self, status: str):
        from core.health_gatekeeper import evaluate
        return evaluate(status)

    def test_good_allows(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Good")
        assert d.verdict == GatekeeperVerdict.ALLOW

    def test_caution_requires_confirm(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Caution")
        assert d.verdict == GatekeeperVerdict.CONFIRM
        assert not d.safe_copy_recommended

    def test_bad_requires_stress(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Bad")
        assert d.verdict == GatekeeperVerdict.STRESS
        assert d.safe_copy_recommended
        assert "STRESS" in d.detail

    def test_failed_requires_stress(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Failed")
        assert d.verdict == GatekeeperVerdict.STRESS

    def test_unknown_blocks(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Unknown")
        assert d.verdict == GatekeeperVerdict.BLOCK
        assert d.safe_copy_recommended

    def test_controller_fault_blocks(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("ControllerFault")
        assert d.verdict == GatekeeperVerdict.BLOCK
        assert d.safe_copy_recommended

    def test_arbitrary_status_blocks(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("SomeRandomStatus")
        assert d.verdict == GatekeeperVerdict.BLOCK

    def test_all_verdicts_have_nonempty_message(self):
        for status in ["Good", "Caution", "Bad", "Failed", "Unknown", "ControllerFault"]:
            d = self._eval(status)
            assert d.message, f"Empty message for status={status!r}"

    def test_stress_detail_mentions_manual_mode(self):
        from core.health_gatekeeper import GatekeeperVerdict
        d = self._eval("Bad")
        assert "Manual" in d.detail or "manual" in d.detail.lower()

    def test_verdict_health_status_preserved(self):
        d = self._eval("Caution")
        assert d.health_status == "Caution"


# ---------------------------------------------------------------------------
# Data Safety: block device guard
# ---------------------------------------------------------------------------

class TestBlockDeviceGuard:
    def _guard(self, path: str) -> bool:
        from core.benchmark_manager import _is_raw_block_device
        return _is_raw_block_device(path)

    def test_sda_blocked(self):
        assert self._guard("/dev/sda")

    def test_sda1_blocked(self):
        assert self._guard("/dev/sda1")

    def test_nvme_blocked(self):
        assert self._guard("/dev/nvme0n1")

    def test_nvme_partition_blocked(self):
        assert self._guard("/dev/nvme0n1p1")

    def test_mapper_blocked(self):
        assert self._guard("/dev/mapper/vg0-lv0")

    def test_md_blocked(self):
        assert self._guard("/dev/md0")

    def test_loop_blocked(self):
        assert self._guard("/dev/loop0")

    def test_home_allowed(self):
        assert not self._guard("/home")

    def test_mnt_allowed(self):
        assert not self._guard("/mnt/data")

    def test_tmp_allowed(self):
        assert not self._guard("/tmp")

    def test_relative_allowed(self):
        assert not self._guard("relative/path")


# ---------------------------------------------------------------------------
# _is_mounted_filesystem
# ---------------------------------------------------------------------------

class TestIsMountedFilesystem:
    def test_tmp_is_accessible(self):
        from core.benchmark_manager import _is_mounted_filesystem
        with tempfile.TemporaryDirectory() as tmpdir:
            assert _is_mounted_filesystem(tmpdir)

    def test_home_is_accessible(self):
        from core.benchmark_manager import _is_mounted_filesystem
        assert _is_mounted_filesystem("/home")

    def test_root_is_accessible(self):
        from core.benchmark_manager import _is_mounted_filesystem
        assert _is_mounted_filesystem("/")

    def test_nonexistent_returns_false(self):
        from core.benchmark_manager import _is_mounted_filesystem
        assert not _is_mounted_filesystem("/this/does/not/exist/xyz123")


# ---------------------------------------------------------------------------
# validate_target_path
# ---------------------------------------------------------------------------

class TestValidateTargetPath:
    def test_block_device_rejected(self):
        from core.benchmark_manager import validate_target_path
        ok, err = validate_target_path("/dev/sda")
        assert not ok
        assert "запрещён" in err or "forbidden" in err.lower() or "block" in err.lower() or "/dev/" in err

    def test_nonexistent_dir_rejected(self):
        from core.benchmark_manager import validate_target_path
        ok, err = validate_target_path("/nonexistent/path/for/test/xyz")
        assert not ok

    def test_existing_dir_passes(self):
        from core.benchmark_manager import validate_target_path
        with tempfile.TemporaryDirectory() as tmpdir:
            ok, err = validate_target_path(tmpdir, required_free_gb=0.0)
            assert ok, f"Expected ok, got err={err!r}"

    def test_insufficient_space_rejected(self):
        from core.benchmark_manager import validate_target_path
        with tempfile.TemporaryDirectory() as tmpdir:
            ok, err = validate_target_path(tmpdir, required_free_gb=99999.0)
            assert not ok
            assert "места" in err or "space" in err.lower() or "ГБ" in err


# ---------------------------------------------------------------------------
# BenchmarkReport.to_dict
# ---------------------------------------------------------------------------

class TestBenchmarkReport:
    def test_to_dict_keys(self):
        from core.benchmark_manager import BenchmarkReport
        r = BenchmarkReport(device="/dev/sda", target_path="/tmp/test.bin",
                            started_at="2024-01-01T00:00:00")
        d = r.to_dict()
        assert "device" in d
        assert "results" in d
        assert "gatekeeper_verdict" in d
        assert "health_status" in d
        assert "aborted" in d
        assert "partial_failures" in d

    def test_to_dict_results_empty(self):
        from core.benchmark_manager import BenchmarkReport
        r = BenchmarkReport(device="/dev/sda", target_path="/tmp/test.bin",
                            started_at="2024-01-01T00:00:00")
        assert r.to_dict()["results"] == []

    def test_partial_failures_zero_by_default(self):
        from core.benchmark_manager import BenchmarkReport
        r = BenchmarkReport(device="/dev/sda", target_path="/tmp/test.bin",
                            started_at="2024-01-01T00:00:00")
        assert r.to_dict()["partial_failures"] == 0

    def test_partial_failures_counted(self):
        from core.benchmark_manager import BenchmarkReport, TestResult
        r = BenchmarkReport(device="/dev/sda", target_path="/tmp/test.bin",
                            started_at="2024-01-01T00:00:00",
                            partial_failures=2)
        r.results.append(TestResult(label="T1", error="fio timeout"))
        r.results.append(TestResult(label="T2", read_mbps=100.0))
        d = r.to_dict()
        assert d["partial_failures"] == 2
        assert d["results"][0]["error"] == "fio timeout"


# ---------------------------------------------------------------------------
# Default profile shape
# ---------------------------------------------------------------------------

class TestDefaultProfile:
    def test_four_tests(self):
        from core.benchmark_manager import _DEFAULT_PROFILE
        assert len(_DEFAULT_PROFILE) == 4

    def test_test_names_unique(self):
        from core.benchmark_manager import _DEFAULT_PROFILE
        names = [s.name for s in _DEFAULT_PROFILE]
        assert len(names) == len(set(names))

    def test_labels_present(self):
        from core.benchmark_manager import _DEFAULT_PROFILE
        expected_labels = {"SEQ1M Q32T4", "SEQ1M Q1T1", "RND4K Q32T1", "RND4K Q1T1"}
        actual = {s.label for s in _DEFAULT_PROFILE}
        assert expected_labels == actual

    def test_all_specs_have_bounded_runtime(self):
        from core.benchmark_manager import _DEFAULT_PROFILE
        for spec in _DEFAULT_PROFILE:
            assert spec.runtime_secs > 0, f"{spec.name} has no runtime limit"
            assert spec.runtime_secs <= 300, f"{spec.name} runtime too long"

    def test_no_shell_not_in_manager(self):
        import ast
        src = (ROOT / "core" / "benchmark_manager.py").read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                val = node.value
                if isinstance(val, ast.Constant) and val.value is True:
                    pytest.fail("shell=True found in benchmark_manager.py — security violation")


# ---------------------------------------------------------------------------
# fio JSON parser
# ---------------------------------------------------------------------------

class TestFioJsonParser:
    def _make_fio_output(
        self,
        read_bw_kb=1024000,
        write_bw_kb=0,
        read_iops=1000,
        write_iops=0,
        lat_ns_mean=500000,
    ) -> str:
        return json.dumps({
            "jobs": [{
                "read": {
                    "bw": read_bw_kb,
                    "iops": read_iops,
                    "clat_ns": {"mean": lat_ns_mean},
                },
                "write": {
                    "bw": write_bw_kb,
                    "iops": write_iops,
                    "clat_ns": {"mean": 0},
                },
            }]
        })

    def _parse(self, raw_json: str):
        from core.benchmark_manager import FioTestSpec, _parse_fio_json
        spec = FioTestSpec("SEQ1M Q8T1 Read", rw="read", bs="1M",
                           iodepth=8, numjobs=1, runtime_secs=30, label="SEQ1M Q8T1")
        return _parse_fio_json(raw_json, spec)

    def test_read_mbps_parsed(self):
        r = self._parse(self._make_fio_output(read_bw_kb=1024000))
        assert abs(r.read_mbps - 1000.0) < 1.0

    def test_read_iops_parsed(self):
        r = self._parse(self._make_fio_output(read_iops=500))
        assert r.read_iops == 500.0

    def test_latency_us_from_ns(self):
        r = self._parse(self._make_fio_output(lat_ns_mean=1_000_000))
        assert abs(r.latency_us - 1000.0) < 1.0

    def test_empty_json_sets_error(self):
        r = self._parse("{}")
        assert r.error != "" or r.read_mbps == 0.0

    def test_invalid_json_sets_error(self):
        r = self._parse("not json at all")
        assert r.error != ""

    def test_label_preserved(self):
        from core.benchmark_manager import FioTestSpec, _parse_fio_json
        spec = FioTestSpec("X", rw="read", bs="4K", iodepth=1, numjobs=1,
                           runtime_secs=10, label="MyLabel")
        r = _parse_fio_json(self._make_fio_output(), spec)
        assert r.label == "MyLabel"


# ---------------------------------------------------------------------------
# BenchmarkWorker signals (Qt required)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
class TestBenchmarkWorkerSignals:
    def _make_decision(self, verdict_str: str = "allow", health: str = "Good"):
        from core.health_gatekeeper import GatekeeperDecision, GatekeeperVerdict
        v = GatekeeperVerdict(verdict_str)
        return GatekeeperDecision(verdict=v, health_status=health, message="ok")

    def test_gatekeeper_block_verdict_emits_failed(self):
        """Worker must self-enforce BLOCK verdict even if caller skips UI gating."""
        from core.benchmark_manager import BenchmarkWorker
        with tempfile.TemporaryDirectory() as tmpdir:
            worker = BenchmarkWorker(
                device="/dev/sda",
                health_status="Unknown",
                target_dir=tmpdir,
                gatekeeper_decision=self._make_decision("block", "Unknown"),
            )
            failed_calls = []
            worker.benchmark_failed.connect(lambda code, msg: failed_calls.append((code, msg)))

            with patch("core.benchmark_manager.shutil.which", return_value="/usr/bin/fio"):
                worker.run()

            assert len(failed_calls) == 1
            assert failed_calls[0][0] == "gatekeeper_block"

    def test_fio_not_found_emits_failed(self):
        from core.benchmark_manager import BenchmarkWorker
        with tempfile.TemporaryDirectory() as tmpdir:
            worker = BenchmarkWorker(
                device="/dev/sda",
                health_status="Good",
                target_dir=tmpdir,
                gatekeeper_decision=self._make_decision("allow"),
            )
            failed_calls = []
            worker.benchmark_failed.connect(lambda code, msg: failed_calls.append((code, msg)))

            with patch("core.benchmark_manager.shutil.which", return_value=None):
                worker.run()

            assert len(failed_calls) == 1
            assert failed_calls[0][0] == "fio_not_found"

    def test_invalid_target_emits_failed(self):
        from core.benchmark_manager import BenchmarkWorker
        worker = BenchmarkWorker(
            device="/dev/sda",
            health_status="Good",
            target_dir="/dev/sda",   # raw block device — invalid
            gatekeeper_decision=self._make_decision("allow"),
        )
        failed_calls = []
        worker.benchmark_failed.connect(lambda code, msg: failed_calls.append((code, msg)))

        with patch("core.benchmark_manager.shutil.which", return_value="/usr/bin/fio"):
            worker.run()

        assert len(failed_calls) == 1
        assert failed_calls[0][0] == "invalid_target"

    def test_abort_before_start_emits_aborted(self):
        from core.benchmark_manager import BenchmarkWorker, FioTestSpec
        import subprocess as _sub

        with tempfile.TemporaryDirectory() as tmpdir:
            fast_spec = [
                FioTestSpec("S", rw="read", bs="1M", iodepth=1, numjobs=1,
                            runtime_secs=1, label="S"),
            ]
            worker = BenchmarkWorker(
                device="/dev/sda",
                health_status="Good",
                target_dir=tmpdir,
                gatekeeper_decision=self._make_decision("allow"),
                profile=fast_spec,
            )
            aborted_calls = []
            finished_calls = []
            worker.benchmark_aborted.connect(lambda r: aborted_calls.append(r))
            worker.benchmark_finished.connect(lambda r: finished_calls.append(r))

            # Pre-set abort flag so it fires immediately after start
            worker._abort_requested = True

            with patch("core.benchmark_manager.shutil.which", return_value="/usr/bin/fio"):
                worker.run()

            assert len(finished_calls) == 0
            assert len(aborted_calls) == 1
            assert aborted_calls[0]["aborted"] is True

    def test_cleanup_file_always_deleted(self):
        """Even on abort, test file must be removed."""
        from core.benchmark_manager import BenchmarkWorker

        with tempfile.TemporaryDirectory() as tmpdir:
            worker = BenchmarkWorker(
                device="/dev/sda",
                health_status="Good",
                target_dir=tmpdir,
                gatekeeper_decision=self._make_decision("allow"),
            )
            worker._abort_requested = True

            with patch("core.benchmark_manager.shutil.which", return_value="/usr/bin/fio"):
                worker.run()

            # No .diskmanager_test_* files should remain
            leftover = list(Path(tmpdir).glob(".diskmanager_test_*.bin"))
            assert len(leftover) == 0, f"Test file not cleaned: {leftover}"

    def test_partial_failures_tracked_on_fio_error(self):
        """If a single fio test returns non-zero rc, partial_failures must be incremented."""
        from core.benchmark_manager import BenchmarkWorker, FioTestSpec
        import subprocess as _sub

        fast_spec = [
            FioTestSpec("ERR", rw="read", bs="1M", iodepth=1, numjobs=1,
                        runtime_secs=1, label="ERR"),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            worker = BenchmarkWorker(
                device="/dev/sda",
                health_status="Good",
                target_dir=tmpdir,
                gatekeeper_decision=self._make_decision("allow"),
                profile=fast_spec,
            )
            finished_calls = []
            worker.benchmark_finished.connect(lambda r: finished_calls.append(r))

            # Simulate fio returning error exit code
            mock_proc = MagicMock()
            mock_proc.returncode = 1
            mock_proc.communicate.return_value = ("", "fio error")
            mock_proc.poll.return_value = None

            with patch("core.benchmark_manager.shutil.which", return_value="/usr/bin/fio"), \
                 patch("core.benchmark_manager.subprocess.Popen", return_value=mock_proc):
                worker.run()

            assert len(finished_calls) == 1
            assert finished_calls[0]["partial_failures"] == 1


# ---------------------------------------------------------------------------
# main_window integration: SEC_BENCHMARK defined and in disk context
# ---------------------------------------------------------------------------

class TestMainWindowIntegration:
    def test_sec_benchmark_defined(self):
        from ui.main_window import SEC_BENCHMARK
        assert isinstance(SEC_BENCHMARK, int)
        assert SEC_BENCHMARK == 5

    def test_sec_benchmark_in_disk_context(self):
        from ui.main_window import SEC_BENCHMARK, _DISK_CONTEXT_SECTIONS
        assert SEC_BENCHMARK in _DISK_CONTEXT_SECTIONS

    def test_sec_benchmark_in_sections_list(self):
        from ui.main_window import SEC_BENCHMARK, _get_sections
        idxs = [i for i, _ in _get_sections()]
        assert SEC_BENCHMARK in idxs

    def test_navigate_to_section_accepts_benchmark(self):
        """navigate_to_section must not raise for SEC_BENCHMARK."""
        from ui.main_window import DiskDiagnosticsCenterWindow, SEC_BENCHMARK
        from core.device_state_store import DeviceStateStore
        store = DeviceStateStore()
        win = DiskDiagnosticsCenterWindow(store)
        # navigate_to_section must handle the index without exception
        try:
            win.navigate_to_section(SEC_BENCHMARK)
        except Exception as exc:
            pytest.fail(f"navigate_to_section(SEC_BENCHMARK) raised: {exc}")
        finally:
            win.close()
            win.deleteLater()


class TestBaseBlockDevices:
    """Multi-branch device resolution: dm-crypt, LVM, multi-PV volumes."""

    def _mocked(self, pkname_map, type_map):
        """Run _base_block_devices with stubbed lsblk lookups."""
        from core import benchmark_manager as bm
        with (
            patch.object(bm, "_block_parents",
                         side_effect=lambda d: pkname_map.get(d, [])),
            patch.object(bm, "_lsblk_field",
                         side_effect=lambda d, f: type_map.get(d, "") if f == "TYPE" else ""),
        ):
            return bm._base_block_devices("/dev/mapper/vg-lv")

    def test_multi_pv_lvm_returns_all_disks(self):
        """LVM on /dev/sda2 + /dev/sdb2 must yield BOTH /dev/sda and /dev/sdb —
        checking only the first parent would skip an unhealthy second PV."""
        pk = {
            "/dev/mapper/vg-lv": ["sda2", "sdb2"],
            "/dev/sda2": ["sda"],
            "/dev/sdb2": ["sdb"],
        }
        ty = {"/dev/sda": "disk", "/dev/sdb": "disk"}
        disks = self._mocked(pk, ty)
        assert sorted(disks) == ["/dev/sda", "/dev/sdb"]

    def test_crypt_on_partition_resolves_to_disk(self):
        pk = {"/dev/mapper/vg-lv": ["nvme0n1p3"], "/dev/nvme0n1p3": ["nvme0n1"]}
        ty = {"/dev/nvme0n1": "disk"}
        assert self._mocked(pk, ty) == ["/dev/nvme0n1"]

    def test_cycle_does_not_hang(self):
        pk = {"/dev/mapper/vg-lv": ["x"], "/dev/x": ["mapper/vg-lv"]}
        assert self._mocked(pk, {}) == []


class TestSysfsParents:
    """_sysfs_parents against a synthetic sysfs tree."""

    def _mk(self, root: Path, name: str, slaves=(), under=None):
        """Create <root>/<name> (or <under>/<name> for partitions)."""
        d = (root / under / name) if under else (root / name)
        d.mkdir(parents=True)
        for s in slaves:
            (d / "slaves" / s).mkdir(parents=True)
        return d

    def test_dm_slaves_returned(self, tmp_path):
        from core.benchmark_manager import _sysfs_parents
        self._mk(tmp_path, "dm-0", slaves=("sda2", "sdb2"))
        assert _sysfs_parents("/dev/mapper/x", tmp_path) is None
        assert _sysfs_parents("dm-0", tmp_path) == ["sda2", "sdb2"]

    def test_partition_parent_is_enclosing_disk(self, tmp_path):
        from core.benchmark_manager import _sysfs_parents
        # /sys/class/block/sda2 -> .../block/sda/sda2: emulate nested layout
        real = tmp_path / "devices" / "block" / "sda" / "sda2"
        real.mkdir(parents=True)
        (real / "partition").write_text("2")
        link = tmp_path / "class_block"
        link.mkdir()
        (link / "sda2").symlink_to(real)
        assert _sysfs_parents("sda2", link) == ["sda"]

    def test_nvme_partition_parent_via_marker(self, tmp_path):
        from core.benchmark_manager import _sysfs_parents
        # Real layout: .../nvme/nvme1/nvme1n1/nvme1n1p1 — no "block" ancestor
        # at the needed level; only the `partition` marker file identifies it.
        real = tmp_path / "devices" / "pci" / "nvme" / "nvme1" / "nvme1n1" / "nvme1n1p1"
        real.mkdir(parents=True)
        (real / "partition").write_text("1")
        link = tmp_path / "class_block"
        link.mkdir()
        (link / "nvme1n1p1").symlink_to(real)
        assert _sysfs_parents("nvme1n1p1", link) == ["nvme1n1"]

    def test_disk_has_no_parents(self, tmp_path):
        from core.benchmark_manager import _sysfs_parents
        real = tmp_path / "devices" / "block" / "sda"
        real.mkdir(parents=True)
        link = tmp_path / "class_block"
        link.mkdir()
        (link / "sda").symlink_to(real)
        assert _sysfs_parents("sda", link) == []


class TestBlockParentsFallback:
    """lsblk fallback must only take the queried node's own PKNAME line."""

    def test_whole_disk_not_its_own_parent(self):
        """`lsblk -no PKNAME /dev/sda` lists pknames of sda's partitions too —
        taking all lines would loop the disk onto itself and drop it."""
        from core import benchmark_manager as bm
        from subprocess import CompletedProcess
        with (
            patch.object(bm, "_sysfs_parents", return_value=None),
            patch.object(bm.subprocess, "run", return_value=CompletedProcess(
                ["lsblk"], 0, "\nsda\nsda\n", "")),
            patch.object(bm, "_lsblk_field", return_value="disk"),
        ):
            assert bm._block_parents("/dev/sda") == []
            disks = bm._base_block_devices("/dev/sda")
        assert disks == ["/dev/sda"]

    def test_partition_fallback_resolves_parent(self):
        from core import benchmark_manager as bm
        from subprocess import CompletedProcess
        def fake_run(argv, **kw):
            if argv[-1] == "/dev/sda2":
                return CompletedProcess(argv, 0, "sda\n", "")
            return CompletedProcess(argv, 0, "\n" if "PKNAME" in argv else "disk\n", "")
        with (
            patch.object(bm, "_sysfs_parents", return_value=None),
            patch.object(bm.subprocess, "run", side_effect=fake_run),
            patch.object(bm, "_lsblk_field", side_effect=lambda d, f: "disk" if f == "TYPE" and d == "/dev/sda" else ""),
        ):
            disks = bm._base_block_devices("/dev/sda2")
        assert disks == ["/dev/sda"]
