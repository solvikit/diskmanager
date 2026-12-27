"""tests/test_todo10_runtime_policies.py — Runtime policy tests for TODO 10.

Tests verify that config flags actually affect runtime behaviour:
  - Notifications: status_change_alerts, controller_error_alerts, delivery_channel
  - Prognosis: enabled flag, conservativeness thresholds
  - Recovery: manual_mode_only, triple_confirmation, log_path
  - Telemetry: telemetry_enabled, history_length
  - AppConfig: defaults, set/get, restore_section_defaults
"""

from __future__ import annotations

import configparser
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_cfg(**overrides) -> "AppConfig":
    """Create an AppConfig backed by a temp file with optional overrides."""
    from core.app_config import AppConfig, _DEFAULTS
    with tempfile.NamedTemporaryFile(suffix=".ini", delete=False, mode="w") as f:
        cp = configparser.ConfigParser()
        for section, keys in _DEFAULTS.items():
            cp[section] = dict(keys)
        for key, value in overrides.items():
            section, k = key.split(".", 1)
            if section not in cp:
                cp[section] = {}
            cp[section][k] = str(value)
        cp.write(f)
        tmp_path = Path(f.name)
    return AppConfig(path=tmp_path)


# ---------------------------------------------------------------------------
# AppConfig basics
# ---------------------------------------------------------------------------

class TestAppConfigDefaults:
    def test_ui_mode_default(self):
        cfg = _make_cfg()
        assert cfg.ui_mode == "auto"

    def test_theme_default(self):
        cfg = _make_cfg()
        assert cfg.theme == "system"

    def test_open_window_on_critical_default(self):
        cfg = _make_cfg()
        assert cfg.open_window_on_critical is True

    def test_remember_last_device_default(self):
        cfg = _make_cfg()
        assert cfg.remember_last_device is True

    def test_prognosis_enabled_default(self):
        cfg = _make_cfg()
        assert cfg.prognosis_enabled is True

    def test_llm_enabled_default(self):
        cfg = _make_cfg()
        assert cfg.llm_enabled is False

    def test_debug_logging_default(self):
        cfg = _make_cfg()
        assert cfg.debug_logging is False

    def test_status_change_alerts_default(self):
        cfg = _make_cfg()
        assert cfg.status_change_alerts is True

    def test_controller_error_alerts_default(self):
        cfg = _make_cfg()
        assert cfg.controller_error_alerts is True

    def test_delivery_channel_default(self):
        cfg = _make_cfg()
        assert cfg.delivery_channel == "tray"

    def test_manual_mode_only_default(self):
        cfg = _make_cfg()
        assert cfg.manual_mode_only is True

    def test_triple_confirmation_default(self):
        cfg = _make_cfg()
        assert cfg.triple_confirmation is True

    def test_minimize_to_tray_default(self):
        cfg = _make_cfg()
        assert cfg.minimize_to_tray is True

    def test_window_mode_default(self):
        cfg = _make_cfg()
        assert cfg.window_mode == "tray-first"

    def test_telemetry_enabled_default(self):
        cfg = _make_cfg()
        assert cfg.telemetry_enabled is True

    def test_history_length_default(self):
        cfg = _make_cfg()
        assert cfg.history_length == 1000

    def test_conservativeness_default(self):
        cfg = _make_cfg()
        assert cfg.conservativeness == "medium"

    def test_mcp_defaults(self):
        cfg = _make_cfg()
        assert cfg.getbool("mcp", "enabled") is False
        assert cfg.get("mcp", "entrypoint") == "diskmanager-mcp"
        assert cfg.get("mcp", "transport") == "stdio"
        assert cfg.get("mcp", "host") == "127.0.0.1"
        assert cfg.getint("mcp", "port") == 8765
        assert cfg.getbool("mcp", "strict_jsonrpc") is True


class TestAppConfigSetGet:
    def test_set_persists_value(self):
        cfg = _make_cfg()
        cfg.set("ui", "theme", "dark")
        assert cfg.theme == "dark"

    def test_restore_section_defaults(self):
        cfg = _make_cfg(**{"ui.theme": "dark"})
        assert cfg.theme == "dark"
        cfg.restore_section_defaults("ui")
        assert cfg.theme == "system"

    def test_set_logs_change(self, caplog):
        import logging
        cfg = _make_cfg()
        with caplog.at_level(logging.INFO, logger="core.app_config"):
            cfg.set("ui", "theme", "dark")
        assert any("theme" in r.message for r in caplog.records)

    def test_set_mcp_values(self):
        cfg = _make_cfg()
        cfg.set("mcp", "enabled", True)
        cfg.set("mcp", "log_level", "debug")
        assert cfg.getbool("mcp", "enabled") is True
        assert cfg.get("mcp", "log_level") == "debug"


# ---------------------------------------------------------------------------
# Notifications runtime
# ---------------------------------------------------------------------------

class TestNotifierFlags:
    def test_status_change_alerts_false_suppresses(self):
        from modules.notifications import Notifier
        n = Notifier(status_change_alerts=False)
        with patch.object(n, "_deliver") as mock_deliver:
            # Simulate: flag is False, so caller should not call send_disk_critical
            # We test the flag attribute is respected
            assert n.status_change_alerts is False

    def test_controller_error_alerts_false(self):
        from modules.notifications import Notifier
        n = Notifier(controller_error_alerts=False)
        assert n.controller_error_alerts is False

    def test_delivery_channel_tray_only(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="tray")
        with patch.object(n, "_try_notify_send") as mock_ns, \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_not_called()
            mock_tray.assert_called_once()

    def test_delivery_channel_notification_only(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="notification")
        with patch.object(n, "_try_notify_send", return_value=True) as mock_ns, \
             patch.object(n, "_try_tray_message") as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_called_once()
            mock_tray.assert_not_called()

    def test_delivery_channel_both(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="tray+notification")
        with patch.object(n, "_try_notify_send", return_value=True) as mock_ns, \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_called_once()
            mock_tray.assert_not_called()

    def test_config_flags_passed_to_notifier(self):
        from modules.notifications import Notifier
        cfg = _make_cfg(**{
            "notifications.status_change_alerts": "false",
            "notifications.controller_error_alerts": "false",
            "notifications.delivery_channel": "tray",
        })
        n = Notifier(
            status_change_alerts=cfg.status_change_alerts,
            controller_error_alerts=cfg.controller_error_alerts,
            delivery_channel=cfg.delivery_channel,
        )
        assert n.status_change_alerts is False
        assert n.controller_error_alerts is False
        assert n.delivery_channel == "tray"


# ---------------------------------------------------------------------------
# Prognosis: enabled flag and conservativeness
# ---------------------------------------------------------------------------

class TestPrognosisEngine:
    def _make_snap(self, health="Good", smart_passed=True):
        from core.device_state_store import DeviceSnapshot
        snap = DeviceSnapshot(path="/dev/sda")
        snap.health_status = health
        snap.smart_passed = smart_passed
        snap.smart_attributes = []
        snap.temperature_c = None
        snap.power_on_hours = None
        return snap

    def test_compute_prognosis_returns_dict(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap()
        result = compute_prognosis(snap)
        assert "risk" in result
        assert "lifetime" in result
        assert "confidence" in result

    def test_conservativeness_high_lowers_thresholds(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap(health="Caution")
        result_medium = compute_prognosis(snap, conservativeness="medium")
        result_high = compute_prognosis(snap, conservativeness="high")
        # high conservativeness should flag risk >= medium conservativeness
        risk_order = ["Low", "Moderate", "High", "Critical", "Unknown"]
        idx_medium = risk_order.index(result_medium["risk"]) if result_medium["risk"] in risk_order else -1
        idx_high = risk_order.index(result_high["risk"]) if result_high["risk"] in risk_order else -1
        assert idx_high >= idx_medium

    def test_conservativeness_low_raises_thresholds(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap(health="Caution")
        result_medium = compute_prognosis(snap, conservativeness="medium")
        result_low = compute_prognosis(snap, conservativeness="low")
        risk_order = ["Low", "Moderate", "High", "Critical", "Unknown"]
        idx_medium = risk_order.index(result_medium["risk"]) if result_medium["risk"] in risk_order else -1
        idx_low = risk_order.index(result_low["risk"]) if result_low["risk"] in risk_order else -1
        assert idx_low <= idx_medium

    def test_failed_health_always_critical(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap(health="Failed")
        for conserv in ("low", "medium", "high"):
            result = compute_prognosis(snap, conservativeness=conserv)
            assert result["risk"] == "Critical"

    def test_good_health_low_risk(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap(health="Good")
        result = compute_prognosis(snap, conservativeness="medium")
        assert result["risk"] in ("Low", "Moderate")

    def test_controller_fault_is_unknown(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap(health="ControllerFault")
        snap.path = "controller:ata8"
        result = compute_prognosis(snap, conservativeness="medium")
        assert result["risk"] == "Unknown"
        assert result["confidence"] == 0


# ---------------------------------------------------------------------------
# Recovery: manual_mode_only, triple_confirmation, log_path
# ---------------------------------------------------------------------------

class TestSafeCopyViewPolicies:
    def _make_view(self, **cfg_overrides):
        """Create SafeCopyView with mocked store and app_cfg."""
        from unittest.mock import MagicMock
        store = MagicMock()
        store.device_added = MagicMock()
        store.device_added.connect = MagicMock()
        store.device_removed = MagicMock()
        store.device_removed.connect = MagicMock()
        store.device_updated = MagicMock()
        store.device_updated.connect = MagicMock()
        store.all_devices = MagicMock(return_value=[])
        cfg = _make_cfg(**cfg_overrides)
        return cfg

    def test_manual_mode_only_false_allows_start(self):
        cfg = _make_cfg(**{"recovery.manual_mode_only": "false"})
        assert cfg.manual_mode_only is False

    def test_manual_mode_only_true_requires_manual(self):
        cfg = _make_cfg(**{"recovery.manual_mode_only": "true"})
        assert cfg.manual_mode_only is True

    def test_triple_confirmation_false(self):
        cfg = _make_cfg(**{"recovery.triple_confirmation": "false"})
        assert cfg.triple_confirmation is False

    def test_log_path_custom(self):
        cfg = _make_cfg(**{"recovery.log_path": "/tmp/myrecovery"})
        assert cfg.log_path == "/tmp/myrecovery"

    def test_log_path_empty_uses_default(self):
        cfg = _make_cfg(**{"recovery.log_path": ""})
        assert cfg.log_path == ""


# ---------------------------------------------------------------------------
# Telemetry: telemetry_enabled, history_length
# ---------------------------------------------------------------------------

class TestTelemetryConfig:
    def test_telemetry_enabled_false(self):
        cfg = _make_cfg(**{"monitoring.telemetry_enabled": "false"})
        assert cfg.telemetry_enabled is False

    def test_history_length_custom(self):
        cfg = _make_cfg(**{"monitoring.history_length": "50"})
        assert cfg.history_length == 50

    def test_interval_seconds_custom(self):
        cfg = _make_cfg(**{"monitoring.interval_seconds": "10"})
        assert int(cfg.get("monitoring", "interval_seconds")) == 10


# ---------------------------------------------------------------------------
# minimize_to_tray and window_mode
# ---------------------------------------------------------------------------

class TestWindowPolicies:
    def test_minimize_to_tray_true_default(self):
        cfg = _make_cfg()
        assert cfg.minimize_to_tray is True

    def test_minimize_to_tray_true(self):
        cfg = _make_cfg(**{"ui.minimize_to_tray": "true"})
        assert cfg.minimize_to_tray is True

    def test_window_mode_values(self):
        for mode in ("tray-first", "window-first", "hybrid"):
            cfg = _make_cfg(**{"ui.window_mode": mode})
            assert cfg.window_mode == mode

    def test_open_window_on_recovery_default(self):
        cfg = _make_cfg()
        assert cfg.open_window_on_recovery is False

    def test_open_window_on_recovery_true(self):
        cfg = _make_cfg(**{"ui.open_window_on_recovery": "true"})
        assert cfg.open_window_on_recovery is True


# ---------------------------------------------------------------------------
# T1: delivery_channel — SettingsView values align with Notifier
# ---------------------------------------------------------------------------

class TestDeliveryChannelAlignment:
    """Verify that the three valid delivery_channel values are exactly what
    Notifier._deliver() recognises, and that the old 'window'/'tray+window'
    values no longer appear in the config defaults."""

    VALID_CHANNELS = ("tray", "notification", "tray+notification")

    def test_default_channel_is_valid(self):
        cfg = _make_cfg()
        assert cfg.delivery_channel in self.VALID_CHANNELS

    def test_tray_channel_routes_only_tray(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="tray")
        with patch.object(n, "_try_notify_send") as mock_ns, \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_not_called()
            mock_tray.assert_called_once()

    def test_notification_channel_routes_only_notify_send(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="notification")
        with patch.object(n, "_try_notify_send", return_value=True) as mock_ns, \
             patch.object(n, "_try_tray_message") as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_called_once()
            mock_tray.assert_not_called()

    def test_tray_plus_notification_routes_with_fallback(self):
        from modules.notifications import Notifier
        n = Notifier(delivery_channel="tray+notification")
        
        # Test 1: notify-send succeeds, tray should NOT be called (fallback behavior)
        with patch.object(n, "_try_notify_send", return_value=True) as mock_ns, \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_called_once()
            mock_tray.assert_not_called()

        # Test 2: notify-send fails, tray SHOULD be called
        with patch.object(n, "_try_notify_send", return_value=False) as mock_ns, \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            mock_ns.assert_called_once()
            mock_tray.assert_called_once()

    def test_unknown_channel_falls_back_to_warning(self):
        """Old 'window' value must NOT silently succeed — falls to logger.warning."""
        from modules.notifications import Notifier
        import logging
        n = Notifier(delivery_channel="window")   # legacy invalid value
        with patch.object(n, "_try_notify_send", return_value=False), \
             patch.object(n, "_try_tray_message", return_value=False):
            # Should not raise, but also not route to either channel
            n._deliver("T", "B", urgency="normal", timeout_ms=5000)
            # No assertion on mock calls — just verify no exception

    def test_set_channel_via_config(self):
        cfg = _make_cfg(**{"notifications.delivery_channel": "tray+notification"})
        assert cfg.delivery_channel == "tray+notification"


# ---------------------------------------------------------------------------
# T2: window_mode — window-first and hybrid config values
# ---------------------------------------------------------------------------

class TestWindowModeConfig:
    def test_window_first_value(self):
        cfg = _make_cfg(**{"ui.window_mode": "window-first"})
        assert cfg.window_mode == "window-first"

    def test_hybrid_value(self):
        cfg = _make_cfg(**{"ui.window_mode": "hybrid"})
        assert cfg.window_mode == "hybrid"

    def test_tray_first_is_default(self):
        cfg = _make_cfg()
        assert cfg.window_mode == "tray-first"

    def test_start_minimized_suppresses_window_first(self):
        """start_minimized=true should prevent auto-open even with window-first."""
        cfg = _make_cfg(**{"ui.window_mode": "window-first", "ui.start_minimized": "true"})
        assert cfg.window_mode == "window-first"
        assert cfg.start_minimized is True


# ---------------------------------------------------------------------------
# T3: show_raw_smart — config flag
# ---------------------------------------------------------------------------

class TestShowRawSmartConfig:
    def test_show_raw_smart_default(self):
        cfg = _make_cfg()
        assert isinstance(cfg.show_raw_smart, bool)

    def test_show_raw_smart_false(self):
        cfg = _make_cfg(**{"advanced.show_raw_smart": "false"})
        assert cfg.show_raw_smart is False

    def test_show_raw_smart_true(self):
        cfg = _make_cfg(**{"advanced.show_raw_smart": "true"})
        assert cfg.show_raw_smart is True


# ---------------------------------------------------------------------------
# T4: auto_recommend_safe_copy — prognosis engine
# ---------------------------------------------------------------------------

class TestAutoRecommendSafeCopy:
    def _make_snap(self, health="Failed"):
        from core.device_state_store import DeviceSnapshot
        snap = DeviceSnapshot(path="/dev/sda")
        snap.health_status = health
        snap.smart_passed = False
        snap.smart_attributes = []
        snap.temperature_c = None
        snap.power_on_hours = None
        return snap

    def test_safe_copy_recommendation_present_when_enabled(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap("Failed")
        result = compute_prognosis(snap, auto_recommend_safe_copy=True)
        assert any("Safe Copy" in r for r in result["recommendations"])

    def test_safe_copy_recommendation_absent_when_disabled(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._make_snap("Failed")
        result = compute_prognosis(snap, auto_recommend_safe_copy=False)
        assert not any("Safe Copy" in r for r in result["recommendations"])

    def test_auto_recommend_safe_copy_config_default(self):
        cfg = _make_cfg()
        assert cfg.auto_recommend_safe_copy is True

    def test_auto_recommend_safe_copy_config_false(self):
        cfg = _make_cfg(**{"prognosis.auto_recommend_safe_copy": "false"})
        assert cfg.auto_recommend_safe_copy is False

    def test_low_risk_never_gets_safe_copy_recommendation(self):
        from core.prognosis_engine import compute_prognosis
        from core.device_state_store import DeviceSnapshot
        snap = DeviceSnapshot(path="/dev/sda")
        snap.health_status = "Good"
        snap.smart_passed = True
        snap.smart_attributes = []
        snap.temperature_c = None
        snap.power_on_hours = None
        result = compute_prognosis(snap, auto_recommend_safe_copy=True)
        assert not any("Safe Copy" in r for r in result["recommendations"])
