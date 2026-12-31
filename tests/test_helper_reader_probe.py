"""Тесты команды помощника reader-probe (FLASH_PLAN, итерация 2).

Проба только читает: sg_inq / sg_turs / sg_readcap и O_RDONLY-чтение 1 МиБ
в начале, середине и конце. Ни один вызов не пишет на устройство.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_reader_probe", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_reader_probe")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def _sysfs(tmp_path, size="7815171", removable="1"):
    blk = tmp_path / "sys_block" / "sdc"
    blk.mkdir(parents=True, exist_ok=True)
    (blk / "size").write_text(size)
    (blk / "removable").write_text(removable)
    (blk / "diskseq").write_text("7")
    return tmp_path / "sys_block"


import pytest


@pytest.fixture(autouse=True)
def _sg_tools_present(monkeypatch):
    """sg3_utils есть только Recommends — в CI их может не быть."""
    monkeypatch.setattr(_HELPER.shutil, "which", lambda t: "/usr/bin/" + t)


_READCAP_OUT = (
    "Read Capacity results:\n"
    "   Last LBA=7815167, Number of logical blocks=7815168, "
    "Logical block size=512 bytes\n"
)


def _runner(responses, calls):
    """subprocess.Popen-заглушка: responses — {tool: [(rc, out, err), ...]} FIFO."""
    def popen(argv, **kwargs):
        calls.append(list(argv))
        tool = Path(argv[0]).name
        lst = responses[tool]
        rc, out, err = lst.pop(0) if len(lst) > 1 else lst[0]

        class P:
            returncode = rc

            def communicate(self, timeout=None):
                return out, err

            def kill(self):
                pass

        return P()
    return popen


def _probe(tmp_path, responses, monkeypatch, *, read_result=True, size="7815171"):
    """Прогон _cmd_reader_probe с заглушками. Возвращает (rc, payload, calls, opens)."""
    calls, opens = [], []
    sysfs = _sysfs(tmp_path, size=size)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner(responses, calls))

    fake_fd = 99

    def fake_open(path, flags, *a, **kw):
        opens.append((path, flags))
        if path == "/dev/null":        # ребёнок перенаправляет туда 0,1,2
            return 98
        assert flags & os.O_DIRECT, "probe must bypass page cache"
        assert not (flags & os.O_WRONLY) and not (flags & os.O_RDWR)
        return fake_fd

    def fake_preadv(fd, bufs, off):
        if not read_result:
            raise OSError("Input/output error")
        n = sum(memoryview(b).nbytes for b in bufs)
        return n

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "preadv", fake_preadv)
    monkeypatch.setattr(os, "close", lambda fd: None)
    rc, payload = _capture_emit(_HELPER._cmd_reader_probe, "/dev/sdc", _log())
    return rc, payload, calls, opens


class TestReadOnlyProbe:
    def test_runs_sg_tools_with_15s_timeout_and_reads_3_spots(self, tmp_path, monkeypatch):
        calls, timeouts = [], []
        sysfs = _sysfs(tmp_path)
        monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
        monkeypatch.setattr(os, "open", lambda p, f, *a, **k: 1)
        monkeypatch.setattr(os, "preadv",
                            lambda fd, bufs, off: sum(memoryview(b).nbytes for b in bufs))
        monkeypatch.setattr(os, "close", lambda fd: None)

        def popen(argv, **kwargs):
            calls.append(list(argv))
            tool = Path(argv[0]).name
            out = _READCAP_OUT if tool == "sg_readcap" else ""

            class P:
                returncode = 0

                def communicate(self, timeout=None):
                    timeouts.append(timeout)
                    return out, ""

                def kill(self):
                    pass

            return P()

        monkeypatch.setattr(subprocess, "Popen", popen)
        rc, payload = _capture_emit(
            _HELPER._cmd_reader_probe, "/dev/sdc", _log())
        tools = [Path(c[0]).name for c in calls]
        assert tools == ["sg_inq", "sg_turs", "sg_readcap"]
        assert all(t == 15 for t in timeouts)
        # Только чтение: ни одного флага записи у внешних команд.
        flat = [a for c in calls for a in c]
        assert not [a for a in flat if a in ("-w", "--write", "-W")]
        assert payload["ok"] is True
        assert payload["inquiry_ok"] is True
        assert payload["ready"] is True
        assert payload["capacity_bytes"] == 7815168 * 512
        assert payload["read_ok"] is True

    def test_unit_attention_retried_once(self, tmp_path, monkeypatch):
        responses = {
            "sg_inq": [(0, "VPD INQUIRY", "")],
            "sg_turs": [(6, "Unit attention", ""), (0, "device is ready", "")],
            "sg_readcap": [(0, _READCAP_OUT, "")],
        }
        rc, payload, calls, opens = _probe(tmp_path, responses, monkeypatch)
        turs = [c for c in calls if Path(c[0]).name == "sg_turs"]
        assert len(turs) == 2
        assert payload["ready"] is True

    def test_not_ready_skips_readcap_and_read(self, tmp_path, monkeypatch):
        responses = {
            "sg_inq": [(0, "", "")],
            "sg_turs": [(2, "Medium not present", "")],
        }
        rc, payload, calls, opens = _probe(tmp_path, responses, monkeypatch)
        tools = [Path(c[0]).name for c in calls]
        assert "sg_readcap" not in tools
        assert opens == []
        assert payload["ready"] is False
        assert "not present" in payload["sense"].lower()

    def test_zero_capacity_skips_read(self, tmp_path, monkeypatch):
        responses = {
            "sg_inq": [(0, "", "")],
            "sg_turs": [(0, "ready", "")],
            "sg_readcap": [(0, "Last LBA=-1, Number of logical blocks=0, "
                               "Logical block size=512 bytes", "")],
        }
        rc, payload, calls, opens = _probe(tmp_path, responses, monkeypatch)
        assert opens == []
        assert payload["read_ok"] is None
        assert payload["capacity_bytes"] == 0

    def test_empty_slot_flag_from_sysfs_size_zero(self, tmp_path, monkeypatch):
        responses = {
            "sg_inq": [(0, "", "")],
            "sg_turs": [(0, "ready", "")],
            "sg_readcap": [(0, _READCAP_OUT, "")],
        }
        rc, payload, calls, opens = _probe(
            tmp_path, responses, monkeypatch, size="0")
        assert payload["empty_slot"] is True

    def test_detached_flag_when_block_dir_missing(self, tmp_path, monkeypatch):
        # /sys/block/sdc нет вообще — устройство вынули/не существует.
        monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", tmp_path / "absent")
        class P:
            returncode = 1

            def communicate(self, timeout=None):
                return "", "no device"

            def kill(self):
                pass

        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: P())
        rc, payload = _capture_emit(
            _HELPER._cmd_reader_probe, "/dev/sdc", _log())
        assert payload["detached"] is True

    def test_read_failure_reported(self, tmp_path, monkeypatch):
        responses = {
            "sg_inq": [(0, "", "")],
            "sg_turs": [(0, "ready", "")],
            "sg_readcap": [(0, _READCAP_OUT, "")],
        }
        rc, payload, calls, opens = _probe(
            tmp_path, responses, monkeypatch, read_result=False)
        assert payload["read_ok"] is False

    def test_missing_sg_tool_reports_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_HELPER.shutil, "which", lambda x: None)
        rc, payload = _capture_emit(
            _HELPER._cmd_reader_probe, "/dev/sdc", _log())
        assert payload["ok"] is False
        assert payload["error"] == "sg3_utils_missing"

    def test_probe_failure_logged_without_serial(self, tmp_path, monkeypatch, caplog):
        responses = {"sg_inq": [(3, "", "some sense error")]}
        sysfs = _sysfs(tmp_path)
        monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
        monkeypatch.setattr(subprocess, "Popen", _runner(responses, []))
        with caplog.at_level(logging.WARNING, logger="test_helper_reader_probe"):
            rc, payload = _capture_emit(
                _HELPER._cmd_reader_probe, "/dev/sdc", _log())
        assert payload["inquiry_ok"] is False
        assert "sg_inq" in caplog.text or "reader-probe" in caplog.text


class TestReadcapParse:
    def test_last_lba_times_block_size(self):
        assert _HELPER._readcap_capacity(_READCAP_OUT) == 7815168 * 512

    def test_unparsed_output_is_zero(self):
        assert _HELPER._readcap_capacity("garbage") == 0


class TestReadcapRealFormat:
    def test_sg3_utils_146_output_parsed(self):
        # Реальный вывод sg3_utils 1.46: «Logical block length», не «size».
        out = ("Read Capacity results:\n"
               "   Protection: prot_en=0, p_type=0, p_i_exponent=0 [type=0]\n"
               "   Last LBA=7815167 (0x77407f), Number of logical blocks=7815168\n"
               "   Logical block length=512 bytes\n"
               "   Logical blocks per physical block exponent=0\n")
        assert _HELPER._readcap_capacity(out) == 7815168 * 512


def test_probe_error_maps_to_unknown_verdict():
    # Таймаут/сбой запуска sg_* — это не диагноз носителя.
    from core.reader_probe import verdict_from_probe
    base = {"inquiry_ok": True, "ready": False, "sense": "",
            "capacity_bytes": 0, "read_ok": None}
    assert verdict_from_probe({**base, "probe_error": "timeout"}) == "unknown"
    assert verdict_from_probe({**base, "inquiry_ok": False,
                               "probe_error": "exec_failed"}) == "unknown"


def test_media_swap_mid_probe_flags_detached(tmp_path, monkeypatch):
    """Карту заменили между командами пробы — результат помечается detached."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(os, "open", lambda p, f, *a, **k: 1)
    monkeypatch.setattr(os, "preadv",
                        lambda fd, bufs, off: sum(memoryview(b).nbytes for b in bufs))
    monkeypatch.setattr(os, "close", lambda fd: None)

    def popen(argv, **kw):
        tool = Path(argv[0]).name
        if tool == "sg_turs":
            # Карту вынули/заменили после INQUIRY: diskseq вырос.
            (sysfs / "sdc" / "diskseq").write_text("8")
        out = _READCAP_OUT if tool == "sg_readcap" else ""

        class P:
            returncode = 0

            def communicate(self, timeout=None):
                return out, ""

            def kill(self):
                pass

        return P()

    monkeypatch.setattr(subprocess, "Popen", popen)
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    assert payload["detached"] is True


def test_readcap_timeout_is_probe_error_not_geometry_fail(tmp_path, monkeypatch):
    """Таймаут sg_readcap — сбой пробы, а не «карта не опознаётся»."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)

    def popen(argv, **kw):
        tool = Path(argv[0]).name

        class P:
            returncode = 0

            def communicate(self, timeout=None):
                if tool == "sg_readcap":
                    raise subprocess.TimeoutExpired(argv, timeout)
                return "", ""

            def kill(self):
                pass

        return P()

    monkeypatch.setattr(subprocess, "Popen", popen)
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    assert payload.get("probe_error") == "timeout"
    from core.reader_probe import verdict_from_probe
    assert verdict_from_probe(payload) == "unknown"


def test_odirect_unsupported_gives_inconclusive(tmp_path, monkeypatch):
    """O_DIRECT не поддержан устройством — чтение «не определено», не ложный ok."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(0, _READCAP_OUT, "")],
    }, []))

    def fake_open(path, flags, *a, **kw):
        if path == "/dev/null":        # ребёнок перенаправляет туда 0,1,2
            return 98
        assert flags & os.O_DIRECT
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(os, "open", fake_open)
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    assert payload["read_ok"] is None




def test_probe_aligns_reads_to_logical_block_size(tmp_path, monkeypatch):
    """4Kn-носитель с нечётным числом блоков: смещения и длина выровнены
    по logical_block_size, иначе O_DIRECT даст ложный EINVAL."""
    out = ("   Device size: 4091904 bytes, 999 blocks\n"
           "   Logical block length=4096 bytes\n"
           "   last lba=998, number of logical blocks=999\n")
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(0, out, "")],
    }, []))
    monkeypatch.setattr(os, "open", lambda p, f, *a, **k: 1)
    monkeypatch.setattr(os, "close", lambda fd: None)
    seen = []

    def fake_preadv(fd, bufs, off):
        n = sum(memoryview(b).nbytes for b in bufs)
        assert off % 4096 == 0, f"offset {off} not aligned"
        assert n % 4096 == 0, f"length {n} not aligned"
        seen.append(off)
        return n

    monkeypatch.setattr(os, "preadv", fake_preadv)
    capacity = _HELPER._readcap_capacity(out)
    logical = _HELPER._readcap_block_size(out)
    assert _HELPER._read_spots_direct("/dev/sdc", capacity, logical) is True
    assert len(seen) == 3


def test_native_mmc_transport_is_inconclusive(tmp_path, monkeypatch):
    """Родной MMC-слот (mmcblk*) не говорит по SCSI — проба не применима,
    а не «ридер не отвечает»."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _runner({}, calls))
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/mmcblk0", _log())
    assert payload.get("unsupported_transport") is True
    assert calls == []
    from core.reader_probe import verdict_from_probe
    assert verdict_from_probe(payload) == "unknown"




@pytest.mark.parametrize("rc_c,diag,verdict", [
    (2, "Not ready: Medium not present", "no_card"),
    (3, "Medium error: unrecovered read error", "card_init_fail"),
    (5, "Illegal request: Invalid command operation code", "unknown"),
    (97, "OS error: Input/output error", "unknown"),
    (55, "OS error: Input/output error", "unknown"),
    (9, "some other sg failure", "geometry_fail"),
])
def test_readcap_failure_classified(tmp_path, monkeypatch, rc_c, diag, verdict):
    """rc≠0 у sg_readcap — его собственный sense, а не «геометрия не читается»."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(rc_c, "", diag)],
    }, []))
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    from core.reader_probe import verdict_from_probe
    assert verdict_from_probe(payload) == verdict


def test_readcap_unit_attention_retried_once(tmp_path, monkeypatch):
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(6, "", "Unit attention"), (0, _READCAP_OUT, "")],
    }, calls))
    monkeypatch.setattr(os, "open", lambda p, f, *a, **k: 1)
    monkeypatch.setattr(os, "preadv",
                        lambda fd, bufs, off: sum(memoryview(b).nbytes for b in bufs))
    monkeypatch.setattr(os, "close", lambda fd: None)
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    readcap_calls = [c for c in calls if Path(c[0]).name == "sg_readcap"]
    assert len(readcap_calls) == 2
    assert payload["capacity_bytes"] == 7815168 * 512


def test_verbose_tur_success_output_is_not_sense(tmp_path, monkeypatch):
    """sg_turs -v при rc=0 печатает CDB-диагностику — это не sense.
    Пустое гнездо «готов, размер 0» должно остаться «карты нет»."""
    sysfs = _sysfs(tmp_path, size="0")
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "test unit ready cdb: [00 00 00 00 00 00]", "")],
        "sg_readcap": [(0, "   Device size: 0 bytes\n"
                         "   Logical block length=512 bytes\n", "")],
    }, calls))
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    from core.reader_probe import verdict_from_probe
    assert payload["sense"] == ""
    assert verdict_from_probe(payload) == "no_card"


def test_readcap_invoked_readonly_including_retry(tmp_path, monkeypatch):
    """sg_readcap всегда с --readonly: fallback на RC(16) иначе открывает
    устройство на запись и падает на защищённой карте."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(6, "", "Unit attention"), (0, _READCAP_OUT, "")],
    }, calls))
    monkeypatch.setattr(os, "open", lambda p, f, *a, **k: 1)
    monkeypatch.setattr(os, "preadv",
                        lambda fd, bufs, off: sum(memoryview(b).nbytes for b in bufs))
    monkeypatch.setattr(os, "close", lambda fd: None)
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    readcap_calls = [c for c in calls if Path(c[0]).name == "sg_readcap"]
    assert len(readcap_calls) == 2
    assert all("--readonly" in c for c in readcap_calls)


def _probe_read_payload(tmp_path, monkeypatch, readcap_out=_READCAP_OUT):
    """Общий прогон до этапа чтения (inq/turs/readcap успешны)."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(0, "", "")],
        "sg_turs": [(0, "ready", "")],
        "sg_readcap": [(0, readcap_out, "")],
    }, []))
    return _capture_emit(_HELPER._cmd_reader_probe, "/dev/sdc", _log())


def test_stalled_child_read_deadline_gives_inconclusive(tmp_path, monkeypatch):
    """Зависшее в D-state чтение: родитель ждёт не дольше дедлайна
    и не блокируется на неубиваемом ребёнке."""
    monkeypatch.setattr(_HELPER, "_PROBE_READ_DEADLINE_SEC", 0.5)

    def stalled(*a):
        import time as _t
        _t.sleep(30)
        return True

    monkeypatch.setattr(_HELPER, "_read_spots_direct", stalled)
    t0 = time.monotonic()
    rc, payload = _probe_read_payload(tmp_path, monkeypatch)
    assert time.monotonic() - t0 < 10
    assert payload["read_ok"] is None


def test_child_read_success_and_failure(tmp_path, monkeypatch):
    """Дочерний процесс возвращает True/False через канал ответа."""
    monkeypatch.setattr(_HELPER, "_read_spots_direct", lambda *a: True)
    rc, payload = _probe_read_payload(tmp_path, monkeypatch)
    assert payload["read_ok"] is True
    monkeypatch.setattr(_HELPER, "_read_spots_direct", lambda *a: False)
    rc, payload = _probe_read_payload(tmp_path, monkeypatch)
    assert payload["read_ok"] is False


def test_child_died_without_answer_is_inconclusive(tmp_path, monkeypatch):
    """Ребёнок упал до ответа — «не определено», а не «карта мертва»."""
    def die(*a):
        raise RuntimeError("boom")

    monkeypatch.setattr(_HELPER, "_read_spots_direct", die)
    rc, payload = _probe_read_payload(tmp_path, monkeypatch)
    assert payload["read_ok"] is None


@pytest.mark.parametrize("tool,rc_bad", [
    ("sg_inq", 5), ("sg_inq", 52), ("sg_inq", 92),
    ("sg_turs", 5), ("sg_turs", 55), ("sg_turs", 97),
])
def test_unsupported_or_os_error_is_not_diagnosis(tmp_path, monkeypatch,
                                                tool, rc_bad):
    """«Команда не поддержана» и OS-ошибка (rc>=90) — сбой пробы,
    а не «ридер мёртв» или «карта не опознаётся»."""
    sysfs = _sysfs(tmp_path)
    monkeypatch.setattr(_HELPER, "_SYSFS_BLOCK_DIR", sysfs)
    monkeypatch.setattr(subprocess, "Popen", _runner({
        "sg_inq": [(rc_bad if tool == "sg_inq" else 0, "", "err")],
        "sg_turs": [(rc_bad if tool == "sg_turs" else 0, "ready", "")],
    }, []))
    rc, payload = _capture_emit(
        _HELPER._cmd_reader_probe, "/dev/sdc", _log())
    assert payload.get("probe_error"), payload
    from core.reader_probe import verdict_from_probe
    assert verdict_from_probe(payload) == "unknown"


def test_child_does_not_hold_caller_pipes(tmp_path, monkeypatch):
    """Ребёнок не унаследует stdout/stderr вызывающего: иначе communicate
    у pkexec-обёртки ждал бы EOF, пока ребёнок висит в D-state."""
    def check(*a):
        return os.path.samestat(os.fstat(1), os.stat("/dev/null"))

    monkeypatch.setattr(_HELPER, "_read_spots_direct", check)
    rc, payload = _probe_read_payload(tmp_path, monkeypatch)
    assert payload["read_ok"] is True


def test_probe_run_does_not_wait_for_unkillable_child(monkeypatch):
    """subprocess.run ждёт процесс после kill безусловно — _probe_run
    обязан вернуться с timeout, даже если процесс не умирает."""
    class StubbornProc:
        returncode = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired([], timeout)

        def kill(self):
            pass

    monkeypatch.setattr(_HELPER.subprocess, "Popen",
                        lambda *a, **k: StubbornProc())
    t0 = time.monotonic()
    rc, out, err = _HELPER._probe_run(["sg_inq", "/dev/sdc"], 5, _log())
    assert time.monotonic() - t0 < 5
    assert rc is None and err
