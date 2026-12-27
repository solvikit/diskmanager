"""tests/test_todo88_recovery_tuning.py — Tests for TODO 8.8 recovery tuning.

Covers:
  - RecoveryProfile enum values and allowlist
  - build_ddrescue_args: correct args per profile, no arbitrary injection
  - profile_from_str: valid/invalid input
  - RecoveryRequest.profile field default and propagation
  - RecoverySummary.profile field and to_dict serialization
"""

from __future__ import annotations

import pytest
from pathlib import Path

from core.recovery_tuning import (
    RecoveryProfile,
    build_ddrescue_args,
    get_all_profiles,
    get_profile_info,
    profile_from_str,
    PROFILE_INFO,
)
from core.recovery_manager import RecoveryRequest, RecoverySummary, RecoveryState, RecoveryTool


# ---------------------------------------------------------------------------
# RecoveryProfile enum
# ---------------------------------------------------------------------------

class TestRecoveryProfileEnum:
    def test_all_profiles_present(self):
        values = {p.value for p in RecoveryProfile}
        assert values == {"safe", "balanced", "deep"}

    def test_get_all_profiles_order(self):
        profiles = get_all_profiles()
        assert profiles[0] == RecoveryProfile.SAFE_FIRST
        assert profiles[1] == RecoveryProfile.BALANCED
        assert profiles[2] == RecoveryProfile.DEEP_SALVAGE

    def test_profile_info_exists_for_all(self):
        for profile in RecoveryProfile:
            info = get_profile_info(profile)
            assert info.profile == profile
            assert info.display_name
            assert info.description
            assert info.tradeoff

    def test_profile_info_fields_safe_first(self):
        info = get_profile_info(RecoveryProfile.SAFE_FIRST)
        assert info.display_name == "Safe First"
        assert info.stress == "Low"
        assert info.extraction == "Basic"

    def test_profile_info_fields_balanced(self):
        info = get_profile_info(RecoveryProfile.BALANCED)
        assert info.display_name == "Balanced"
        assert info.stress == "Medium"
        assert info.extraction == "Good"

    def test_profile_info_fields_deep_salvage(self):
        info = get_profile_info(RecoveryProfile.DEEP_SALVAGE)
        assert info.display_name == "Deep Salvage"
        assert info.stress == "High"
        assert info.extraction == "Maximum"


# ---------------------------------------------------------------------------
# build_ddrescue_args
# ---------------------------------------------------------------------------

class TestBuildDdrescueArgs:
    _SRC = "/dev/sda"
    _DST = "/dev/sdb"
    _MAP = "/tmp/test.map"

    def _build(self, profile: RecoveryProfile) -> list:
        return build_ddrescue_args(profile, self._SRC, self._DST, self._MAP)

    def test_safe_first_contains_no_scrape_flag(self):
        args = self._build(RecoveryProfile.SAFE_FIRST)
        assert "-n" in args

    def test_safe_first_no_retry(self):
        args = self._build(RecoveryProfile.SAFE_FIRST)
        assert "-r" not in args

    def test_balanced_has_retry_passes(self):
        args = self._build(RecoveryProfile.BALANCED)
        assert "-r" in args
        idx = args.index("-r")
        assert int(args[idx + 1]) > 0

    def test_deep_salvage_has_direct_io(self):
        args = self._build(RecoveryProfile.DEEP_SALVAGE)
        assert "-d" in args

    def test_deep_salvage_has_high_retry(self):
        args = self._build(RecoveryProfile.DEEP_SALVAGE)
        assert "-r" in args
        idx = args.index("-r")
        assert int(args[idx + 1]) >= 10

    def test_all_profiles_include_source_dest_mapfile(self):
        for profile in RecoveryProfile:
            args = self._build(profile)
            assert self._SRC in args
            assert self._DST in args
            assert self._MAP in args

    def test_all_profiles_include_base_args(self):
        for profile in RecoveryProfile:
            args = self._build(profile)
            assert "--force" in args
            assert "--sparse" in args

    def test_positional_order_source_dest_map(self):
        """Source, destination, mapfile must appear in this order at the end."""
        for profile in RecoveryProfile:
            args = self._build(profile)
            src_idx = args.index(self._SRC)
            dst_idx = args.index(self._DST)
            map_idx = args.index(self._MAP)
            assert src_idx < dst_idx < map_idx

    def test_invalid_profile_raises_value_error(self):
        with pytest.raises(ValueError, match="Invalid recovery profile"):
            build_ddrescue_args("hacked; rm -rf /", self._SRC, self._DST, self._MAP)  # type: ignore

    def test_no_shell_injection_in_args(self):
        """Args list must not contain shell metacharacters in profile-derived entries."""
        for profile in RecoveryProfile:
            args = self._build(profile)
            # Only source/dest/mapfile (user-provided) may contain paths;
            # profile-derived args must be clean flags
            profile_args = [a for a in args if a not in (self._SRC, self._DST, self._MAP)]
            for arg in profile_args:
                assert ";" not in arg
                assert "|" not in arg
                assert "&" not in arg
                assert "$(" not in arg


# ---------------------------------------------------------------------------
# profile_from_str
# ---------------------------------------------------------------------------

class TestProfileFromStr:
    def test_valid_safe(self):
        assert profile_from_str("safe") == RecoveryProfile.SAFE_FIRST

    def test_valid_balanced(self):
        assert profile_from_str("balanced") == RecoveryProfile.BALANCED

    def test_valid_deep(self):
        assert profile_from_str("deep") == RecoveryProfile.DEEP_SALVAGE

    def test_invalid_raises(self):
        with pytest.raises(ValueError, match="Unknown recovery profile"):
            profile_from_str("remap")

    def test_empty_raises(self):
        with pytest.raises(ValueError):
            profile_from_str("")

    def test_injection_attempt_raises(self):
        with pytest.raises(ValueError):
            profile_from_str("balanced; rm -rf /")


# ---------------------------------------------------------------------------
# RecoveryRequest.profile field
# ---------------------------------------------------------------------------

class TestRecoveryRequestProfile:
    def _make_req(self, profile="balanced") -> RecoveryRequest:
        return RecoveryRequest(
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool=RecoveryTool.DDRESCUE,
            mapfile_path=Path("/tmp/test.map"),
            log_path=Path("/tmp/test.log"),
            profile=profile,
        )

    def test_default_profile_is_balanced(self):
        req = RecoveryRequest(
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool=RecoveryTool.DDRESCUE,
            mapfile_path=Path("/tmp/test.map"),
            log_path=Path("/tmp/test.log"),
        )
        assert req.profile == "balanced"

    def test_safe_profile_stored(self):
        req = self._make_req("safe")
        assert req.profile == "safe"

    def test_deep_profile_stored(self):
        req = self._make_req("deep")
        assert req.profile == "deep"

    def test_request_is_frozen(self):
        req = self._make_req("safe")
        with pytest.raises((AttributeError, TypeError)):
            req.profile = "deep"  # type: ignore


# ---------------------------------------------------------------------------
# RecoverySummary.profile field and serialization
# ---------------------------------------------------------------------------

class TestRecoverySummaryProfile:
    def _make_summary(self, profile="balanced") -> RecoverySummary:
        return RecoverySummary(
            result="success",
            state=RecoveryState.COMPLETED,
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool="ddrescue",
            mapfile_path="/tmp/test.map",
            log_path="/tmp/test.log",
            rescued_bytes=1000,
            bad_sector_bytes=0,
            bad_areas=0,
            read_errors=0,
            started_at="2026-01-01T00:00:00+00:00",
            finished_at="2026-01-01T01:00:00+00:00",
            recommendation="ok",
            profile=profile,
        )

    def test_default_profile_is_balanced(self):
        s = RecoverySummary(
            result="success",
            state=RecoveryState.COMPLETED,
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool="ddrescue",
            mapfile_path="/tmp/test.map",
            log_path="/tmp/test.log",
            rescued_bytes=0,
            bad_sector_bytes=0,
            bad_areas=0,
            read_errors=0,
            started_at="",
            finished_at="",
            recommendation="",
        )
        assert s.profile == "balanced"

    def test_profile_stored_correctly(self):
        s = self._make_summary("safe")
        assert s.profile == "safe"

    def test_profile_in_to_dict(self):
        s = self._make_summary("deep")
        d = s.to_dict()
        assert "profile" in d
        assert d["profile"] == "deep"

    def test_all_profiles_serialized(self):
        for val in ("safe", "balanced", "deep"):
            s = self._make_summary(val)
            assert s.to_dict()["profile"] == val

    def test_effective_params_in_to_dict(self):
        s = self._make_summary("balanced")
        s.effective_params = "ddrescue --force --sparse -r3 /dev/sda /dev/sdb /tmp/test.map"
        d = s.to_dict()
        assert "effective_params" in d
        assert "ddrescue" in d["effective_params"]

    def test_effective_params_default_empty(self):
        s = self._make_summary("safe")
        assert s.effective_params == ""


# ---------------------------------------------------------------------------
# Helper _build_ddrescue_argv — profile really changes argv (T4)
# ---------------------------------------------------------------------------

class TestHelperBuildDdrescueArgv:
    """Tests for the helper-internal _build_ddrescue_argv function.

    Imports directly from the helper script to verify end-to-end profile->argv mapping.
    """

    @classmethod
    def _import_helper(cls):
        import importlib.util, sys
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "diskmanager_helper",
            Path(__file__).parent.parent / "scripts" / "diskmanager-helper.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @classmethod
    def setup_class(cls):
        cls.helper = cls._import_helper()

    def _build(self, profile, phase="FAST_COPY", max_retries=-1):
        return self.helper._build_ddrescue_argv(
            profile, phase, "/dev/sda", "/dev/sdb", "/tmp/test.map",
            max_retries=max_retries,
        )

    # --- Profile differentiation ---

    def test_safe_contains_no_scrape_flag(self):
        argv = self._build("safe")
        assert "-n" in argv

    def test_safe_has_no_retry_flag(self):
        argv = self._build("safe")
        assert "-r" not in argv

    def test_balanced_has_retry_flag(self):
        argv = self._build("balanced")
        assert "-r" in argv
        idx = argv.index("-r")
        assert int(argv[idx + 1]) > 0

    def test_deep_has_direct_flag(self):
        argv = self._build("deep")
        assert "-d" in argv

    def test_deep_has_higher_retries_than_balanced(self):
        bal = self._build("balanced")
        deep = self._build("deep")
        bal_r = int(bal[bal.index("-r") + 1])
        deep_r = int(deep[deep.index("-r") + 1])
        assert deep_r > bal_r

    def test_profiles_produce_different_argv(self):
        argvs = [self._build(p) for p in ("safe", "balanced", "deep")]
        # All three must be distinct
        assert argvs[0] != argvs[1]
        assert argvs[1] != argvs[2]
        assert argvs[0] != argvs[2]

    # --- Phase differentiation ---

    def test_reverse_copy_adds_R_flag(self):
        argv = self._build("balanced", phase="REVERSE_COPY")
        assert "-R" in argv

    def test_fast_copy_no_R_flag(self):
        argv = self._build("balanced", phase="FAST_COPY")
        assert "-R" not in argv

    # --- Positional args always present ---

    def test_positional_source_dest_map_present(self):
        argv = self._build("balanced")
        assert "/dev/sda" in argv
        assert "/dev/sdb" in argv
        assert "/tmp/test.map" in argv

    def test_positional_order(self):
        argv = self._build("balanced")
        src_i = argv.index("/dev/sda")
        dst_i = argv.index("/dev/sdb")
        map_i = argv.index("/tmp/test.map")
        assert src_i < dst_i < map_i

    # --- Base flags always present ---

    def test_base_flags_always_present(self):
        for profile in ("safe", "balanced", "deep"):
            argv = self._build(profile)
            assert "--force" in argv
            assert "--verbose" in argv

    # --- Invalid inputs ---

    def test_invalid_profile_raises(self):
        with pytest.raises(ValueError, match="invalid_profile"):
            self._build("remap")

    def test_invalid_phase_raises(self):
        with pytest.raises(ValueError, match="invalid_phase"):
            self._build("balanced", phase="WIPE")

    def test_injection_attempt_raises(self):
        with pytest.raises(ValueError):
            self._build("safe; rm -rf /")

    # --- No shell metacharacters in profile-derived args ---

    def test_no_shell_injection_in_profile_args(self):
        for profile in ("safe", "balanced", "deep"):
            argv = self._build(profile)
            profile_args = [a for a in argv if a not in ("/dev/sda", "/dev/sdb", "/tmp/test.map")]
            for arg in profile_args:
                assert ";" not in arg
                assert "|" not in arg
                assert "&" not in arg
                assert "$(" not in arg


# ---------------------------------------------------------------------------
# Bounded --max-retries override (T6)
# ---------------------------------------------------------------------------

class TestBoundedMaxRetries:
    """Tests for bounded --max-retries override in recovery_tuning and helper."""

    # --- validate_max_retries ---

    def test_valid_value_returned_unchanged(self):
        from core.recovery_tuning import validate_max_retries
        assert validate_max_retries(5) == 5

    def test_zero_allowed(self):
        from core.recovery_tuning import validate_max_retries
        assert validate_max_retries(0) == 0

    def test_max_allowed(self):
        from core.recovery_tuning import validate_max_retries, MAX_RETRIES_UPPER_BOUND
        assert validate_max_retries(MAX_RETRIES_UPPER_BOUND) == MAX_RETRIES_UPPER_BOUND

    def test_above_max_clamped(self):
        from core.recovery_tuning import validate_max_retries, MAX_RETRIES_UPPER_BOUND
        assert validate_max_retries(999) == MAX_RETRIES_UPPER_BOUND

    def test_below_min_clamped(self):
        from core.recovery_tuning import validate_max_retries, MAX_RETRIES_LOWER_BOUND
        assert validate_max_retries(-5) == MAX_RETRIES_LOWER_BOUND

    def test_non_int_raises_type_error(self):
        from core.recovery_tuning import validate_max_retries
        with pytest.raises(TypeError):
            validate_max_retries("5")  # type: ignore

    # --- build_ddrescue_args_with_overrides ---

    def test_override_replaces_profile_retries(self):
        from core.recovery_tuning import build_ddrescue_args_with_overrides, RecoveryProfile
        argv = build_ddrescue_args_with_overrides(
            RecoveryProfile.BALANCED, "/dev/sda", "/dev/sdb", "/tmp/t.map",
            max_retries=7,
        )
        assert "-r" in argv
        assert argv[argv.index("-r") + 1] == "7"

    def test_safe_profile_ignores_retry_override(self):
        from core.recovery_tuning import build_ddrescue_args_with_overrides, RecoveryProfile
        argv = build_ddrescue_args_with_overrides(
            RecoveryProfile.SAFE_FIRST, "/dev/sda", "/dev/sdb", "/tmp/t.map",
            max_retries=5,
        )
        # Safe First must never add retries regardless of override
        assert "-r" not in argv

    def test_none_override_uses_profile_default(self):
        from core.recovery_tuning import build_ddrescue_args_with_overrides, RecoveryProfile, _PROFILE_ARGS
        argv = build_ddrescue_args_with_overrides(
            RecoveryProfile.BALANCED, "/dev/sda", "/dev/sdb", "/tmp/t.map",
        )
        spec = _PROFILE_ARGS[RecoveryProfile.BALANCED]
        if spec.retry_passes > 0:
            assert "-r" in argv
            assert argv[argv.index("-r") + 1] == str(spec.retry_passes)

    def test_override_clamped_in_helper(self):
        """Helper _build_ddrescue_argv clamps max_retries > 10 to 10."""
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "diskmanager_helper_bounds",
            Path(__file__).parent.parent / "scripts" / "diskmanager-helper.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        argv = mod._build_ddrescue_argv(
            "balanced", "FAST_COPY", "/dev/sda", "/dev/sdb", "/tmp/t.map",
            max_retries=999,
        )
        assert "-r" in argv
        assert int(argv[argv.index("-r") + 1]) <= mod._MAX_RETRIES_MAX

    def test_safe_profile_override_clamped_to_zero_in_helper(self):
        """Helper must not add retries to safe profile even with max_retries override."""
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "diskmanager_helper_safe",
            Path(__file__).parent.parent / "scripts" / "diskmanager-helper.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        argv = mod._build_ddrescue_argv(
            "safe", "FAST_COPY", "/dev/sda", "/dev/sdb", "/tmp/t.map",
            max_retries=5,
        )
        assert "-r" not in argv
