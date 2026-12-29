"""tests/test_benchmark_norms.py — W5.1: нормы скорости по типу диска.

Чистая функция judge(kind, transport, mbps) и уточнение подключения
transport_class() по sysfs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.benchmark_norms import judge, transport_class


# ---------------------------------------------------------------------------
# judge: границы диапазонов
# ---------------------------------------------------------------------------

class TestJudgeBoundaries:
    def test_hdd_sata(self):
        assert judge("HDD", "SATA", 79.9)[0] == "slow"
        assert judge("HDD", "SATA", 80.0)[0] == "ok"
        assert judge("HDD", "SATA", 150.0)[0] == "ok"
        assert judge("HDD", "SATA", 250.0)[0] == "ok"
        # выше нормы — это хорошо, не жалуемся
        assert judge("HDD", "SATA", 280.0)[0] == "ok"
        # но шпиндель физически не выдаёт ~300 МБ/с: цифра из кэша ФС
        assert judge("HDD", "SATA", 4842.5)[0] == "suspicious"

    def test_ssd_sata(self):
        assert judge("SSD", "SATA", 449.0)[0] == "slow"
        assert judge("SSD", "SATA", 450.0)[0] == "ok"
        assert judge("SSD", "SATA", 560.0)[0] == "ok"
        assert judge("SSD", "SATA", 590.0)[0] == "ok"
        # SATA III не пропустит >600 МБ/с — замер шёл через кэш
        assert judge("SSD", "SATA", 900.0)[0] == "suspicious"

    def test_nvme_pcie3(self):
        assert judge("NVMe", "pcie3", 1499.0)[0] == "slow"
        assert judge("NVMe", "pcie3", 1500.0)[0] == "ok"
        assert judge("NVMe", "pcie3", 3500.0)[0] == "ok"

    def test_nvme_pcie4(self):
        assert judge("NVMe", "pcie4", 3000.0)[0] == "slow"
        assert judge("NVMe", "pcie4", 3500.0)[0] == "ok"
        assert judge("NVMe", "pcie4", 7400.0)[0] == "ok"

    def test_usb2_never_slow(self):
        # «до 40» — для USB 2.0 нет нижней границы, любая цифра в норме
        assert judge("Unknown", "usb2", 5.0)[0] == "ok"
        assert judge("HDD", "usb2", 38.0)[0] == "ok"

    def test_usb3(self):
        assert judge("SSD", "usb3", 99.0)[0] == "slow"
        assert judge("SSD", "usb3", 100.0)[0] == "ok"
        assert judge("HDD", "usb3", 200.0)[0] == "ok"
        # шпиндель не выдаёт >~300 МБ/с ни по какому интерфейсу
        assert judge("HDD", "usb3", 450.0)[0] == "suspicious"


# ---------------------------------------------------------------------------
# judge: unknown для неизвестного типа
# ---------------------------------------------------------------------------

class TestJudgeUnknown:
    def test_empty_kind_and_transport(self):
        assert judge("", "", 100.0)[0] == "unknown"

    def test_unknown_kind(self):
        assert judge("QuantumDrive", "SATA", 500.0)[0] == "unknown"

    def test_unknown_transport(self):
        assert judge("SSD", "wifi", 500.0)[0] == "unknown"

    def test_bare_usb_without_version(self):
        # просто «USB» — не знаем 2.0 или 3.x, честный unknown
        assert judge("HDD", "USB", 100.0)[0] == "unknown"

    def test_bare_nvme_without_gen(self):
        assert judge("NVMe", "NVMe", 3000.0)[0] == "unknown"

    def test_nvme_sata_is_nonsense(self):
        assert judge("NVMe", "SATA", 500.0)[0] == "unknown"


# ---------------------------------------------------------------------------
# judge: текст для пользователя
# ---------------------------------------------------------------------------

class TestJudgeText:
    def test_ok_text_mentions_label_and_range(self):
        verdict, text = judge("SSD", "SATA", 500.0)
        assert verdict == "ok"
        assert "SSD SATA" in text
        assert "450" in text and "560" in text

    def test_slow_text_mentions_label(self):
        verdict, text = judge("HDD", "SATA", 40.0)
        assert verdict == "slow"
        assert "HDD SATA" in text

    def test_unknown_text_nonempty(self):
        verdict, text = judge("alien", "", 100.0)
        assert verdict == "unknown"
        assert text.strip()

    def test_usb2_text_says_up_to(self):
        verdict, text = judge("SSD", "usb2", 30.0)
        assert verdict == "ok"
        assert "40" in text

    def test_case_insensitive_inputs(self):
        assert judge("ssd", "sata", 500.0)[0] == "ok"
        assert judge("nvme", "PCIe4", 5000.0)[0] == "ok"


# ---------------------------------------------------------------------------
# judge: единицы — mib=True для значений из fio (bw KiB/s / 1024 = MiB/s)
# ---------------------------------------------------------------------------

class TestJudgeUnits:
    def test_mib_false_is_decimal_default(self):
        # 438.7 десятичных МБ/с — ниже нормы SSD SATA
        assert judge("SSD", "SATA", 438.7)[0] == "slow"

    def test_mib_true_converts_before_compare(self):
        # 438.7 MiB/s == ~460 МБ/с — в норме для SSD SATA
        verdict, text = judge("SSD", "SATA", 438.7, mib=True)
        assert verdict == "ok"

    def test_mib_range_text_in_argument_units(self):
        # Диапазон в тексте — в тех же единицах, что показанная цифра:
        # 450–560 МБ/с ≈ 429–534 MiB/s
        _v, text = judge("SSD", "SATA", 438.7, mib=True)
        assert "429" in text and "534" in text

    def test_mib_below_norm_still_slow(self):
        assert judge("SSD", "SATA", 300.0, mib=True)[0] == "slow"


# ---------------------------------------------------------------------------
# transport_class: уточнение по sysfs
# ---------------------------------------------------------------------------

def _fake_usb(root: Path, name: str = "sdb", speed: str = "480") -> None:
    base = root / "devices" / "pci0000:00" / "0000:00:14.0" / "usb2" / "2-1"
    real = base / "2-1:1.0" / "host6" / "target6:0:0" / "6:0:0:0" / "block" / name
    real.mkdir(parents=True)
    (base / "speed").write_text(speed)
    (root / "block").mkdir(exist_ok=True)
    (root / "block" / name).symlink_to(real)


def _fake_nvme(root: Path, name: str = "nvme0n1", link: str = "16.0 GT/s PCIe") -> None:
    base = root / "devices" / "pci0000:00" / "0000:00:1d.0" / "0000:05:00.0"
    real = base / "nvme" / "nvme0" / name
    real.mkdir(parents=True)
    (base / "current_link_speed").write_text(link)
    (root / "block").mkdir(exist_ok=True)
    (root / "block" / name).symlink_to(real)


def _fake_sata(root: Path, name: str = "sda") -> None:
    real = (root / "devices" / "pci0000:00" / "0000:00:17.0" / "ata1"
            / "host0" / "target0:0:0" / "0:0:0:0" / "block" / name)
    real.mkdir(parents=True)
    (root / "block").mkdir(exist_ok=True)
    (root / "block" / name).symlink_to(real)


class TestTransportClass:
    def test_usb2(self, tmp_path):
        _fake_usb(tmp_path, speed="480")
        assert transport_class("/dev/sdb", "SSD", "USB", sysfs=tmp_path) == "usb2"

    def test_usb3(self, tmp_path):
        _fake_usb(tmp_path, speed="5000")
        assert transport_class("/dev/sdb", "HDD", "USB", sysfs=tmp_path) == "usb3"

    def test_nvme_gen4(self, tmp_path):
        _fake_nvme(tmp_path, link="16.0 GT/s PCIe")
        assert transport_class("/dev/nvme0n1", "NVMe", "NVMe", sysfs=tmp_path) == "pcie4"

    def test_nvme_gen3(self, tmp_path):
        _fake_nvme(tmp_path, link="8.0 GT/s PCIe")
        assert transport_class("/dev/nvme0n1", "NVMe", "NVMe", sysfs=tmp_path) == "pcie3"

    def test_sata(self, tmp_path):
        _fake_sata(tmp_path)
        assert transport_class("/dev/sda", "HDD", "SATA", sysfs=tmp_path) == "sata"

    def test_missing_device_returns_empty(self, tmp_path):
        assert transport_class("/dev/sdz", "", "", sysfs=tmp_path) == ""


# ---------------------------------------------------------------------------
# Экран: итог словами рядом с цифрой
# ---------------------------------------------------------------------------

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
class TestBenchmarkViewVerdict:
    @pytest.fixture(autouse=True)
    def _no_real_sysfs(self, tmp_path, monkeypatch):
        """Настоящий /dev/sda этой машины может быть USB-устройством."""
        import functools
        import ui.views.benchmark_view as bv
        monkeypatch.setattr(bv, "transport_class",
                            functools.partial(bv.transport_class, sysfs=tmp_path))

    def _make_view(self):
        from core.device_state_store import DeviceSnapshot, DeviceStateStore
        from ui.views.benchmark_view import BenchmarkView
        store = DeviceStateStore()
        store._devices["/dev/sda"] = DeviceSnapshot(
            path="/dev/sda", model="TestSSD", health_status="Good",
            capacity_bytes=256_000_000_000, device_type="SSD",
            transport="SATA", temperature_c=33.0, smart_enabled=True,
        )
        view = BenchmarkView(store)
        view.set_device("/dev/sda")
        return view

    def _report(self, read_mbps: float, device: str = "/dev/sda") -> dict:
        return {
            "device": device,
            "results": [
                {"label": "SEQ1M Q32T4", "read_mbps": read_mbps, "write_mbps": 0,
                 "read_iops": 0, "write_iops": 0, "latency_us": 0, "error": ""},
                {"label": "RND4K Q1T1", "read_mbps": 30.0, "write_mbps": 0,
                 "read_iops": 0, "write_iops": 0, "latency_us": 0, "error": ""},
            ],
        }

    def test_verdict_ok_shown(self):
        view = self._make_view()
        view._populate_table(self._report(500.0))
        assert view._verdict_lbl.isVisible() or view._verdict_lbl.text()
        text = view._verdict_lbl.text()
        assert "500" in text
        assert "SSD" in text

    def test_verdict_slow_shown(self):
        view = self._make_view()
        view._populate_table(self._report(120.0))
        text = view._verdict_lbl.text()
        assert "120" in text
        assert "SSD" in text

    def test_verdict_hidden_without_seq_results(self):
        view = self._make_view()
        view._populate_table({"device": "/dev/sda", "results": []})
        assert view._verdict_lbl.text() == "" or not view._verdict_lbl.isVisible()

    def test_verdict_reset_on_new_run(self):
        view = self._make_view()
        view._populate_table(self._report(500.0))
        assert view._verdict_lbl.text()
        view._reset_table()
        assert view._verdict_lbl.text() == "" or not view._verdict_lbl.isVisible()

    def test_set_device_clears_previous_results(self):
        """Смена диска после замера: таблица/вердикт/прогресс предыдущего
        диска не должны оставаться на экране."""
        store_view = self._make_view()
        view = store_view
        view._populate_table(self._report(500.0))
        assert view._table.item(0, 1).text() != "—"

        from core.device_state_store import DeviceSnapshot
        view._store._devices["/dev/sdb"] = DeviceSnapshot(
            path="/dev/sdb", model="OtherDisk", health_status="Good",
            capacity_bytes=512_000_000_000, device_type="SSD",
            transport="SATA", smart_enabled=True,
        )
        view.set_device("/dev/sdb")
        for row in range(4):
            for col in range(1, 6):
                assert view._table.item(row, col).text() == "—"
        assert view._verdict_lbl.text() == ""
        assert view._progress.value() == 0
        assert "Готов" in view._status_lbl.text()

    def test_set_device_same_path_keeps_results(self):
        """Перевход на страницу без смены диска не стирает результаты —
        сброс только при реальной смене устройства (ревью)."""
        view = self._make_view()  # выбран /dev/sda
        view._populate_table(self._report(500.0))
        assert view._table.item(0, 1).text() != "—"
        view.set_device("/dev/sda")
        assert view._table.item(0, 1).text() != "—"

    def test_stale_finish_does_not_repaint_but_records(self, monkeypatch):
        """Прогон чужого диска завершился после смены выбора: экран
        остаётся чистым (populate не вызывается), но запись в историю
        идёт по устройству из отчёта."""
        import core.check_recorder as cr
        seen: list[tuple] = []
        monkeypatch.setattr(cr, "record_check",
                            lambda *a, **k: seen.append(a))
        view = self._make_view()
        # прогон был запущен для /dev/sdz — выбор сменили на /dev/sda
        view._run_selected = "/dev/sdz"
        report = self._report(500.0, device="/dev/sdz")
        view._on_finished(report)
        assert view._verdict_lbl.text() == ""
        assert view._progress.value() == 0
        assert seen and seen[0][0] == "/dev/sdz" and seen[0][1] == "benchmark"

    def test_foreign_target_same_selection_renders(self, monkeypatch):
        """Цель замера на другом диске при неизменном выборе — законный
        сценарий: результаты отрисовываются (гард — по выбору, не цели)."""
        import core.check_recorder as cr
        monkeypatch.setattr(cr, "record_check", lambda *a, **k: None)
        view = self._make_view()  # выбран /dev/sda
        view._run_selected = "/dev/sda"
        report = self._report(500.0, device="/dev/sdb")
        view._on_finished(report)
        assert view._table.item(0, 1).text() != "—"
        assert "завершён" in view._status_lbl.text()

    def test_verdict_for_other_device_without_snapshot_is_unknown(self):
        """Цель теста отличается от выбранного диска и снапшота у неё нет —
        нельзя судить чужой диск по нормам выбранного: вердикт unknown."""
        view = self._make_view()  # выбран /dev/sda (SSD SATA) — его метаданные не подменяют чужие
        view._populate_table(self._report(500.0, device="/dev/zzz0"))
        assert "эталона" in view._verdict_lbl.text()

    def test_fio_parsed_output_ssd_460mbps_is_normal(self):
        """Реальный разбор fio: диск на 460 МБ/с (десятичных) даёт
        bw≈449219 KiB/s → 438.7 MiB/s в read_mbps; вердикт обязан сравнить
        с нормами в десятичных МБ/с и не наврать «медленно»."""
        import json as _json
        from core.benchmark_manager import FioTestSpec, _parse_fio_json
        spec = FioTestSpec("SEQ1M Q8T1 Read", rw="read", bs="1M",
                           iodepth=8, numjobs=1, runtime_secs=30, label="SEQ1M Q8T1")
        raw = _json.dumps({"jobs": [{
            "read": {"bw": 460_000_000 / 1024, "iops": 0, "clat_ns": {"mean": 0}},
            "write": {"bw": 0, "iops": 0, "clat_ns": {"mean": 0}},
        }]})
        res = _parse_fio_json(raw, spec)
        assert res.read_mbps < 450  # MiB/s — ниже порога 450 МБ/с
        view = self._make_view()
        view._populate_table({
            "device": "/dev/sda",
            "results": [{
                "label": res.label, "read_mbps": res.read_mbps,
                "write_mbps": 0, "read_iops": 0, "write_iops": 0,
                "latency_us": 0, "error": "",
            }],
        })
        assert "нормально" in view._verdict_lbl.text()

    def test_fio_cmd_includes_group_reporting(self, monkeypatch):
        """numjobs>1: fio обязан агрегировать jobs в один jobs[0] —
        иначе парсер видит лишь 1/N реальной скорости (ревью)."""
        import core.benchmark_manager as bm
        captured: dict = {}

        class _Proc:
            returncode = 0
            stdout = iter(())
            stderr = iter(())

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        def _popen(cmd, **kw):
            captured["cmd"] = cmd
            return _Proc()

        monkeypatch.setattr(bm.subprocess, "Popen", _popen)
        worker = bm.BenchmarkWorker(
            device="/dev/sda", health_status="Good",
            target_dir="/tmp", gatekeeper_decision=None)
        worker._run_single_test(bm._DEFAULT_PROFILE[0], "/tmp/dm-bench.test")
        assert "--group_reporting" in captured["cmd"]
        assert "--numjobs" in captured["cmd"]

    def test_auto_dir_suggested_on_set_device(self, tmp_path, monkeypatch):
        mp = tmp_path / "mnt" / "disk1"
        mp.mkdir(parents=True)
        monkeypatch.setattr(
            "ui.views.benchmark_view.lsblk_mountpoints_all",
            lambda: {"/dev/sda": [str(mp)]},
        )
        view = self._make_view()
        assert view._path_edit.text() == str(mp / ".diskmanager-bench")

    def test_auto_dir_created_on_start_removed_on_finish(self, tmp_path, monkeypatch):
        mp = tmp_path / "mnt" / "disk1"
        mp.mkdir(parents=True)
        monkeypatch.setattr(
            "ui.views.benchmark_view.lsblk_mountpoints_all",
            lambda: {"/dev/sda": [str(mp)]},
        )
        view = self._make_view()
        target = Path(view._path_edit.text())
        assert not target.exists()
        # имитация кода старта: директория создаётся и помечается авто
        target.mkdir(parents=True)
        view._auto_dir = target
        view._reset_buttons()
        assert not target.exists()
        assert view._auto_dir is None

    def test_user_dir_not_removed(self, tmp_path):
        view = self._make_view()
        user_dir = tmp_path / "keepme"
        user_dir.mkdir()
        view._auto_dir = user_dir  # даже помеченная — удаляется только пустая
        (user_dir / "file.txt").write_text("x")
        view._reset_buttons()
        assert user_dir.exists()


class TestCacheBoundFs:
    def test_tmpfs_detected(self):
        from core.benchmark_manager import is_cache_bound_fs
        assert is_cache_bound_fs("/dev/shm") or is_cache_bound_fs("/tmp")

    def test_native_fs_not_flagged(self):
        from core.benchmark_manager import is_cache_bound_fs, target_fstype
        assert target_fstype("/") != ""
        assert not is_cache_bound_fs("/")

    def test_fstype_longest_prefix(self):
        from core.benchmark_manager import target_fstype
        # подкаталоги наследуют fstype ближайшего mountpoint
        assert target_fstype("/dev/shm/x") == "tmpfs" or target_fstype("/tmp/x") == "tmpfs"


class TestFioParsePreamble:
    def test_warning_before_json_stripped(self):
        import json as _json
        from core.benchmark_manager import _DEFAULT_PROFILE, _parse_fio_json
        fio_doc = {"jobs": [{"read": {"bw": 139341, "iops": 136.0,
                                      "clat_ns": {"mean": 58632076}},
                             "write": {"bw": 0, "iops": 0}}]}
        raw = "fio: cache invalidation of /dev/sda failed: Permission denied\n" \
              + _json.dumps(fio_doc)
        res = _parse_fio_json(raw, _DEFAULT_PROFILE[0])
        assert res.error == ""
        assert res.read_mbps == round(139341 / 1024, 2)
        assert res.latency_us == round(58632076 / 1000, 1)


@pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
class TestRawProfileStream:
    def _worker(self):
        from core import benchmark_manager as bm
        from core.health_gatekeeper import evaluate
        return bm.BenchmarkWorker(
            device="/dev/sda", health_status="Good", target_dir="",
            gatekeeper_decision=evaluate("Good"), raw_device="/dev/sda")

    def test_streamed_results_fill_report(self, monkeypatch):
        import json as _json
        from core import benchmark_manager as bm
        fio_doc = {"jobs": [{"read": {"bw": 139341, "iops": 136.0,
                                      "clat_ns": {"mean": 58000000}},
                             "write": {"bw": 0, "iops": 0}}]}
        lines = [
            _json.dumps({"ok": True, "type": "test_result",
                         "label": "SEQ1M Q32T4", "rc": 0,
                         "fio": _json.dumps(fio_doc), "stderr": ""}),
            _json.dumps({"ok": True, "type": "done"}),
        ]

        class FakePopen:
            def __init__(self, *a, **k):
                self.stdout = iter(lines)
                self.stderr = iter([])

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        monkeypatch.setattr(bm.subprocess, "Popen", FakePopen)
        w = self._worker()
        report = bm.BenchmarkReport(
            device="/dev/sda", target_path="/dev/sda", started_at="",
            gatekeeper_verdict="allow", health_status="Good")
        w._run_raw_profile(report)
        first = report.results[0]
        assert first.label == "SEQ1M Q32T4"
        assert first.read_mbps == round(139341 / 1024, 2)
        # оставшиеся 3 спеки без строк в потоке — помечены незавершёнными
        assert len(report.results) == len(bm._DEFAULT_PROFILE)

    def test_helper_error_line_marks_all_failed(self, monkeypatch):
        import json as _json
        from core import benchmark_manager as bm
        lines = [_json.dumps({"ok": False, "error": "fio_not_found"})]

        class FakePopen:
            def __init__(self, *a, **k):
                self.stdout = iter(lines)
                self.stderr = iter([])

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        monkeypatch.setattr(bm.subprocess, "Popen", FakePopen)
        w = self._worker()
        report = bm.BenchmarkReport(
            device="/dev/sda", target_path="/dev/sda", started_at="",
            gatekeeper_verdict="allow", health_status="Good")
        w._run_raw_profile(report)
        assert report.partial_failures == len(bm._DEFAULT_PROFILE)
