"""tests/test_cli_companion.py — Tests for Read-only CLI Companion (TODO 10.8)."""

from __future__ import annotations

import io
import json
import sys
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure project root is in path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_hs(devices=None, snapshots=None, prognosis=None, recovery=None):
    hs = MagicMock()
    hs.known_devices.return_value = devices or []
    hs.snapshots.return_value = snapshots or []
    hs.prognosis_history.return_value = prognosis or []
    hs.recovery_sessions.return_value = recovery or []
    return hs


def _snap(health="Good", temp=38.0, poh=12345, ts="2025-06-01T10:00:00"):
    return {
        "device": "/dev/sda",
        "timestamp": ts,
        "health_status": health,
        "temperature_c": temp,
        "power_on_hours": poh,
        "attributes": [],
    }


def _prog(risk="Low", conf=80, lifetime="12-24m", ts="2025-06-01T10:00:00"):
    return {
        "device": "/dev/sda",
        "timestamp": ts,
        "risk": risk,
        "confidence": conf,
        "lifetime_bucket": lifetime,
        "factors": [],
    }


def _rec(operation="short", outcome="passed",
         started="2025-06-01T10:00:00", finished="2025-06-01T10:05:00"):
    return {
        "device": "/dev/sda",
        "started_at": started,
        "finished_at": finished,
        "operation": operation,
        "outcome": outcome,
        "details": {},
    }


def _run(argv, store_mock=None, capture=True):
    from cli.diskmanager_cli import main
    with patch("cli.diskmanager_cli._get_history_store",
               return_value=store_mock or _make_hs()):
        if capture:
            import io as _io
            buf = _io.StringIO()
            with patch("sys.stdout", buf):
                code = main(argv)
            return code, buf.getvalue()
        return main(argv), ""


# ---------------------------------------------------------------------------
# Parser / help
# ---------------------------------------------------------------------------

class TestCLIParser:

    def test_no_command_prints_help(self, capsys):
        from cli.diskmanager_cli import main
        code = main([])
        assert code == 0

    def test_unknown_command_returns_nonzero(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["unknowncmd"])

    def test_json_flag_is_global(self):
        hs = _make_hs(devices=["/dev/sda"], snapshots=[_snap()])
        code, out = _run(["--json", "devices"], hs)
        data = json.loads(out)
        assert "devices" in data


# ---------------------------------------------------------------------------
# Command: devices
# ---------------------------------------------------------------------------

class TestCmdDevices:

    def test_no_devices_returns_2(self):
        code, _ = _run(["devices"], _make_hs(devices=[]))
        assert code == 2

    def test_lists_known_devices(self):
        hs = _make_hs(devices=["/dev/sda", "/dev/sdb"],
                      snapshots=[_snap()])
        code, out = _run(["devices"], hs)
        assert code == 0
        assert "/dev/sda" in out

    def test_json_output_structure(self):
        hs = _make_hs(devices=["/dev/sda"])
        hs.snapshots.return_value = [_snap()]
        code, out = _run(["--json", "devices"], hs)
        assert code == 0
        data = json.loads(out)
        assert "/dev/sda" in data["devices"]

    def test_store_exception_returns_2(self):
        from cli.diskmanager_cli import main
        with patch("cli.diskmanager_cli._get_history_store",
                   side_effect=RuntimeError("fail")):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = main(["devices"])
        assert code == 2


# ---------------------------------------------------------------------------
# Command: status
# ---------------------------------------------------------------------------

class TestCmdStatus:

    def test_no_devices_returns_2(self):
        code, _ = _run(["status"], _make_hs(devices=[]))
        assert code == 2

    def test_good_health_returns_0(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap("Good")],
                      prognosis=[_prog("Low")])
        code, _ = _run(["status"], hs)
        assert code == 0

    def test_critical_health_returns_1(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap("Failed")],
                      prognosis=[_prog("Critical")])
        code, _ = _run(["status"], hs)
        assert code == 1

    def test_json_output_is_list(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap()],
                      prognosis=[_prog()])
        code, out = _run(["--json", "status"], hs)
        data = json.loads(out)
        assert isinstance(data, list)
        assert data[0]["device"] == "/dev/sda"

    def test_device_filter(self):
        hs = _make_hs(snapshots=[_snap()], prognosis=[_prog()])
        code, out = _run(["status", "--device", "/dev/sda"], hs)
        assert code == 0
        assert "/dev/sda" in out

    def test_no_snapshot_shows_unknown(self):
        hs = _make_hs(devices=["/dev/sda"], snapshots=[], prognosis=[])
        code, out = _run(["status"], hs)
        assert "Unknown" in out


# ---------------------------------------------------------------------------
# Command: history
# ---------------------------------------------------------------------------

class TestCmdHistory:

    def test_requires_device(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["history"])

    def test_no_rows_returns_2(self):
        hs = _make_hs(snapshots=[])
        code, _ = _run(["history", "--device", "/dev/sda"], hs)
        assert code == 2

    def test_shows_rows(self):
        hs = _make_hs(snapshots=[_snap(), _snap(ts="2025-06-02T10:00:00")])
        code, out = _run(["history", "--device", "/dev/sda"], hs)
        assert code == 0
        assert "2025-06-01" in out

    def test_json_output(self):
        hs = _make_hs(snapshots=[_snap()])
        code, out = _run(["--json", "history", "--device", "/dev/sda"], hs)
        data = json.loads(out)
        assert isinstance(data, list)
        assert data[0]["health_status"] == "Good"

    def test_limit_passed_to_store(self):
        hs = _make_hs(snapshots=[_snap()])
        _run(["history", "--device", "/dev/sda", "--limit", "5"], hs)
        hs.snapshots.assert_called_once_with("/dev/sda", limit=5)


# ---------------------------------------------------------------------------
# Command: prognosis
# ---------------------------------------------------------------------------

class TestCmdPrognosis:

    def test_requires_device(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["prognosis"])

    def test_no_rows_returns_2(self):
        code, _ = _run(["prognosis", "--device", "/dev/sda"], _make_hs())
        assert code == 2

    def test_low_risk_returns_0(self):
        hs = _make_hs(prognosis=[_prog("Low")])
        code, _ = _run(["prognosis", "--device", "/dev/sda"], hs)
        assert code == 0

    def test_high_risk_returns_1(self):
        hs = _make_hs(prognosis=[_prog("High")])
        code, _ = _run(["prognosis", "--device", "/dev/sda"], hs)
        assert code == 1

    def test_critical_risk_returns_1(self):
        hs = _make_hs(prognosis=[_prog("Critical")])
        code, _ = _run(["prognosis", "--device", "/dev/sda"], hs)
        assert code == 1

    def test_json_output(self):
        hs = _make_hs(prognosis=[_prog("Moderate", 65)])
        code, out = _run(["--json", "prognosis", "--device", "/dev/sda"], hs)
        data = json.loads(out)
        assert data[0]["risk"] == "Moderate"
        assert data[0]["confidence"] == 65


# ---------------------------------------------------------------------------
# Command: recovery
# ---------------------------------------------------------------------------

class TestCmdRecovery:

    def test_requires_device(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["recovery"])

    def test_no_rows_returns_2(self):
        code, _ = _run(["recovery", "--device", "/dev/sda"], _make_hs())
        assert code == 2

    def test_shows_sessions(self):
        hs = _make_hs(recovery=[_rec("short", "passed")])
        code, out = _run(["recovery", "--device", "/dev/sda"], hs)
        assert code == 0
        assert "short" in out

    def test_json_output(self):
        hs = _make_hs(recovery=[_rec("long", "failed")])
        code, out = _run(["--json", "recovery", "--device", "/dev/sda"], hs)
        data = json.loads(out)
        assert data[0]["operation"] == "long"
        assert data[0]["outcome"] == "failed"

    def test_limit_passed_to_store(self):
        hs = _make_hs(recovery=[_rec()])
        _run(["recovery", "--device", "/dev/sda", "--limit", "3"], hs)
        hs.recovery_sessions.assert_called_once_with("/dev/sda", limit=3)


# ---------------------------------------------------------------------------
# Command: export
# ---------------------------------------------------------------------------

class TestCmdExport:

    def test_requires_device(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["export", "--output", "x.zip"])

    def test_requires_output(self):
        from cli.diskmanager_cli import main
        with pytest.raises(SystemExit):
            main(["export", "--device", "/dev/sda"])

    def test_export_creates_file(self, tmp_path):
        from cli.diskmanager_cli import main
        out_path = str(tmp_path / "bundle.zip")
        hs = _make_hs()
        hs.snapshot_history.return_value = []
        hs.prognosis_history.return_value = []
        with patch("cli.diskmanager_cli._get_history_store", return_value=hs):
            import io as _io
            buf = _io.StringIO()
            with patch("sys.stdout", buf):
                code = main(["export", "--device", "/dev/sda", "--output", out_path])
        assert code == 0
        import zipfile
        assert zipfile.is_zipfile(out_path)


# ---------------------------------------------------------------------------
# Command: config
# ---------------------------------------------------------------------------

class TestCmdConfig:

    def test_config_returns_0(self):
        from cli.diskmanager_cli import main
        cfg_mock = MagicMock()
        cfg_mock.get.return_value = "test_value"
        with patch("cli.diskmanager_cli._get_app_config", return_value=cfg_mock):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = main(["config"])
        assert code == 0

    def test_config_json_is_dict(self):
        from cli.diskmanager_cli import main
        cfg_mock = MagicMock()
        cfg_mock.get.return_value = "x"
        with patch("cli.diskmanager_cli._get_app_config", return_value=cfg_mock):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                main(["--json", "config"])
            data = json.loads(buf.getvalue())
        assert isinstance(data, dict)
        assert "advanced" in data

    def test_config_exception_returns_2(self):
        from cli.diskmanager_cli import main
        with patch("cli.diskmanager_cli._get_app_config",
                   side_effect=RuntimeError("fail")):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = main(["config"])
        assert code == 2


# ---------------------------------------------------------------------------
# _duration_str
# ---------------------------------------------------------------------------

class TestDurationStr:

    def test_under_60s(self):
        from cli.diskmanager_cli import _duration_str
        r = _duration_str("2025-06-01T10:00:00+00:00", "2025-06-01T10:00:45+00:00")
        assert "s" in r

    def test_minutes(self):
        from cli.diskmanager_cli import _duration_str
        r = _duration_str("2025-06-01T10:00:00+00:00", "2025-06-01T10:07:00+00:00")
        assert "m" in r

    def test_hours(self):
        from cli.diskmanager_cli import _duration_str
        r = _duration_str("2025-06-01T10:00:00+00:00", "2025-06-01T12:30:00+00:00")
        assert "h" in r

    def test_no_finished_returns_dash(self):
        from cli.diskmanager_cli import _duration_str
        assert _duration_str("2025-06-01T10:00:00", None) == "—"

    def test_empty_started_returns_dash(self):
        from cli.diskmanager_cli import _duration_str
        assert _duration_str("", "2025-06-01T10:05:00") == "—"


# ---------------------------------------------------------------------------
# Stale flag (last_seen older than 3×interval_seconds)
# ---------------------------------------------------------------------------

class TestStaleFlag:

    def _fresh_ts(self):
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    def test_status_marks_old_snapshot_stale(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap(ts="2020-01-01T00:00:00")])
        code, out = _run(["--json", "status"], hs)
        data = json.loads(out)
        assert data[0]["stale"] is True

    def test_status_fresh_snapshot_not_stale(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap(ts=self._fresh_ts())])
        code, out = _run(["--json", "status"], hs)
        data = json.loads(out)
        assert data[0]["stale"] is False

    def test_status_no_snapshot_is_stale(self):
        hs = _make_hs(devices=["/dev/sda"], snapshots=[])
        code, out = _run(["--json", "status"], hs)
        data = json.loads(out)
        assert data[0]["stale"] is True

    def test_devices_json_includes_details_with_stale(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap(ts="2020-01-01T00:00:00")])
        code, out = _run(["--json", "devices"], hs)
        data = json.loads(out)
        assert "/dev/sda" in data["devices"]
        det = {d["device"]: d for d in data["details"]}
        assert det["/dev/sda"]["stale"] is True
        assert det["/dev/sda"]["health"] == "Good"

    def test_devices_text_shows_stale_marker(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap(ts="2020-01-01T00:00:00")])
        code, out = _run(["devices"], hs)
        assert "[STALE]" in out

    def test_devices_text_no_marker_when_fresh(self):
        hs = _make_hs(devices=["/dev/sda"],
                      snapshots=[_snap(ts=self._fresh_ts())])
        code, out = _run(["devices"], hs)
        assert "[STALE]" not in out


# ---------------------------------------------------------------------------
# Вывод вне терминала и предупреждение об устаревших данных
# ---------------------------------------------------------------------------

class _Tty(io.StringIO):
    def isatty(self):
        return True


class TestCLIPlainOutput:

    _ICONS = "✅⚠❌❓⏳🟢🟡🟠🔴?"

    @pytest.mark.parametrize("argv", [
        ["devices"], ["status"], ["history", "--device", "/dev/sda"],
        ["prognosis", "--device", "/dev/sda"], ["recovery", "--device", "/dev/sda"],
    ])
    def test_icons_only_in_terminal(self, argv):
        from cli.diskmanager_cli import main
        hs = _make_hs(devices=["/dev/sda"], snapshots=[_snap("Failed")],
                      prognosis=[_prog("Critical")], recovery=[_rec()])
        _code, piped = _run(argv, hs)
        assert not set(piped) & set(self._ICONS)

        tty = _Tty()
        with patch("cli.diskmanager_cli._get_history_store", return_value=hs), \
                patch("sys.stdout", tty):
            main(argv)
        assert set(tty.getvalue()) & set(self._ICONS)

    def _status(self, stamps, *flags):
        hs = _make_hs(devices=list(stamps))
        hs.snapshots.side_effect = lambda d, limit=1: (
            [_snap(ts=stamps[d])] if stamps[d] else [])
        return _run([*flags, "status"], hs)

    def test_all_stale_warns_in_stderr_with_newest_date(self, capsys):
        code, out = self._status({"/dev/sda": "2025-06-01T10:00:00",
                                  "/dev/sdb": "2025-07-02T11:00:00",
                                  "/dev/sdc": ""})
        err = capsys.readouterr().err
        assert "2025-07-02 11:00:00" in err
        assert "WARNING" not in out
        assert code == 0

    def test_never_seen_warns_without_date(self, capsys):
        self._status({"/dev/sda": ""})
        err = capsys.readouterr().err
        assert "WARNING" in err and "since" not in err

    def test_no_warning_when_some_data_is_fresh_or_json(self, capsys):
        from datetime import datetime, timezone
        self._status({"/dev/sda": "2025-06-01T10:00:00",
                      "/dev/sdb": datetime.now(timezone.utc).isoformat()})
        self._status({"/dev/sda": "2025-06-01T10:00:00"}, "--json")
        assert capsys.readouterr().err == ""
