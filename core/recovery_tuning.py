"""core/recovery_tuning.py — Recovery profile definitions and ddrescue argument mapping.

Implements TODO 8.8: bounded recovery profiles for SafeCopyView.

Design constraints:
  - No arbitrary CLI passthrough from UI.
  - All profiles map to a fixed, validated set of ddrescue arguments.
  - Profile selection is the only user-controlled variable in the recovery strategy.
  - Remap and write-tests live in ui/wizards/* behind helper guards (decision 2026-12-22); not exposed here.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import List, Optional

from core.i18n import N_


def _load_recovery_contract():
    """Load shared profile contract used by helper to avoid config drift."""
    contract_path = Path(__file__).resolve().parent.parent / "scripts" / "recovery_profile_contract.py"
    spec = importlib.util.spec_from_file_location("recovery_profile_contract", contract_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load recovery profile contract from {contract_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_CONTRACT = _load_recovery_contract()


# ---------------------------------------------------------------------------
# Profile enum — the only allowed values for recovery profile selection
# ---------------------------------------------------------------------------

class RecoveryProfile(str, Enum):
    SAFE_FIRST   = "safe"
    BALANCED     = "balanced"
    DEEP_SALVAGE = "deep"


# ---------------------------------------------------------------------------
# Profile metadata — displayed in UI
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RecoveryProfileInfo:
    profile:     RecoveryProfile
    display_name: str
    speed:       str   # "Fast" | "Medium" | "Slow"
    stress:      str   # "Low" | "Medium" | "High"
    extraction:  str   # "Basic" | "Good" | "Maximum"
    description: str
    tradeoff:    str


PROFILE_INFO: dict[RecoveryProfile, RecoveryProfileInfo] = {
    RecoveryProfile.SAFE_FIRST: RecoveryProfileInfo(
        profile=RecoveryProfile.SAFE_FIRST,
        display_name="Safe First",
        speed="Fast",
        stress="Low",
        extraction="Basic",
        description=(
            N_("Быстрый первый проход без повторных попыток. "
            "Минимальная нагрузка на деградировавший диск.")
        ),
        tradeoff=(
            N_("⚡ Скорость: высокая  |  🌡 Нагрузка: низкая  |  📦 Извлечение: базовое\n"
            "Рекомендуется для критически нестабильных дисков или первичной оценки.")
        ),
    ),
    RecoveryProfile.BALANCED: RecoveryProfileInfo(
        profile=RecoveryProfile.BALANCED,
        display_name="Balanced",
        speed="Medium",
        stress="Medium",
        extraction="Good",
        description=(
            N_("Прямой проход + обратный проход + ограниченный скрейпинг. "
            "Оптимальный баланс скорости и полноты извлечения.")
        ),
        tradeoff=(
            N_("⚡ Скорость: средняя  |  🌡 Нагрузка: средняя  |  📦 Извлечение: хорошее\n"
            "Рекомендуется для большинства случаев деградации.")
        ),
    ),
    RecoveryProfile.DEEP_SALVAGE: RecoveryProfileInfo(
        profile=RecoveryProfile.DEEP_SALVAGE,
        display_name="Deep Salvage",
        speed="Slow",
        stress="High",
        extraction="Maximum",
        description=(
            N_("Расширенный бюджет повторных попыток, пониженная скорость чтения. "
            "Максимальный шанс извлечения данных с тяжело повреждённых секторов.")
        ),
        tradeoff=(
            N_("⚡ Скорость: низкая  |  🌡 Нагрузка: высокая  |  📦 Извлечение: максимальное\n"
            "Только для дисков, где другие методы не дали результата. "
            "Может ускорить деградацию нестабильного диска.")
        ),
    ),
}


# ---------------------------------------------------------------------------
# Argument mapping — profile -> validated ddrescue CLI args
# No shell=True, no arbitrary user input injected here.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DdrescueArgs:
    """Validated, bounded ddrescue argument set for a given profile."""
    profile:        RecoveryProfile
    extra_args:     List[str]   # additional flags beyond base set
    retry_passes:   int         # -r N
    direct_io:      bool        # -d/--idirect (O_DIRECT)
    reverse_pass:   bool        # second pass in reverse direction
    scrape:         bool        # scraping phase enabled


# Base args always applied (safety invariants, never overridden by profile)
_BASE_ARGS: List[str] = [
    "--force",          # non-interactive
    "--sparse",         # sparse output file (saves space)
]

_PROFILE_ARGS: dict[RecoveryProfile, DdrescueArgs] = {
    RecoveryProfile.SAFE_FIRST: DdrescueArgs(
        profile=RecoveryProfile.SAFE_FIRST,
        extra_args=list(_CONTRACT.PROFILE_FLAGS["safe"]),
        retry_passes=int(_CONTRACT.PROFILE_RETRIES["safe"]),
        direct_io=False,
        reverse_pass=False,
        scrape=False,
    ),
    RecoveryProfile.BALANCED: DdrescueArgs(
        profile=RecoveryProfile.BALANCED,
        extra_args=list(_CONTRACT.PROFILE_FLAGS["balanced"]),
        retry_passes=int(_CONTRACT.PROFILE_RETRIES["balanced"]),
        direct_io=False,
        reverse_pass=True,
        scrape=True,
    ),
    RecoveryProfile.DEEP_SALVAGE: DdrescueArgs(
        profile=RecoveryProfile.DEEP_SALVAGE,
        extra_args=list(_CONTRACT.PROFILE_FLAGS["deep"]),
        retry_passes=int(_CONTRACT.PROFILE_RETRIES["deep"]),
        direct_io=True,
        reverse_pass=True,
        scrape=True,
    ),
}

# Allowed range for retry_passes — enforced at build time
_MAX_RETRY_PASSES = int(_CONTRACT.RECOVERY_MAX_RETRIES_MAX)
_MIN_RETRY_PASSES = int(_CONTRACT.RECOVERY_MAX_RETRIES_MIN)


def get_profile_info(profile: RecoveryProfile) -> RecoveryProfileInfo:
    """Return display metadata for a profile."""
    return PROFILE_INFO[profile]


def get_all_profiles() -> List[RecoveryProfile]:
    """Return ordered list of all valid profiles."""
    return [RecoveryProfile.SAFE_FIRST, RecoveryProfile.BALANCED, RecoveryProfile.DEEP_SALVAGE]


def build_ddrescue_args(
    profile: RecoveryProfile,
    source: str,
    destination: str,
    mapfile: str,
) -> List[str]:
    """Build a validated ddrescue argument list for the given profile.

    Args:
        profile:     One of the RecoveryProfile enum values.
        source:      Source block device path (e.g. /dev/sda).
        destination: Destination block device or image file path.
        mapfile:     Path to the ddrescue mapfile for resume support.

    Returns:
        List of strings suitable for subprocess.run(..., shell=False).

    Raises:
        ValueError: if profile is not a valid RecoveryProfile member.
    """
    if not isinstance(profile, RecoveryProfile):
        raise ValueError(f"Invalid recovery profile: {profile!r}. "
                         f"Must be one of: {[p.value for p in RecoveryProfile]}")

    spec = _PROFILE_ARGS[profile]

    # Validate bounded parameters (defence-in-depth)
    assert _MIN_RETRY_PASSES <= spec.retry_passes <= _MAX_RETRY_PASSES, (
        f"retry_passes out of bounds: {spec.retry_passes}"
    )

    args: List[str] = list(_BASE_ARGS)

    # Profile-specific extra flags
    for flag in spec.extra_args:
        if flag not in ("-d", "-n"):
            raise ValueError(f"Unexpected extra_arg in profile {profile.value}: {flag!r}")
        if flag not in args:
            args.append(flag)

    # Retry passes
    if spec.retry_passes > 0:
        args += ["-r", str(spec.retry_passes)]

    # Positional: source destination mapfile
    args += [source, destination, mapfile]

    return args


def profile_from_str(value: str) -> RecoveryProfile:
    """Parse a profile string to RecoveryProfile, raising ValueError on invalid input."""
    try:
        return RecoveryProfile(value)
    except ValueError:
        valid = [p.value for p in RecoveryProfile]
        raise ValueError(f"Unknown recovery profile {value!r}. Valid values: {valid}")


# ---------------------------------------------------------------------------
# Bounded --max-retries override (TODO 8.8 optional)
# ---------------------------------------------------------------------------

# Hard safety bounds — never exceeded regardless of user input
MAX_RETRIES_LOWER_BOUND = int(_CONTRACT.RECOVERY_MAX_RETRIES_MIN)
MAX_RETRIES_UPPER_BOUND = int(_CONTRACT.RECOVERY_MAX_RETRIES_MAX)


def validate_max_retries(value: int) -> int:
    """Validate and clamp --max-retries to the safe range [0, 10].

    Args:
        value: User-supplied retry count.

    Returns:
        Clamped integer in [MAX_RETRIES_LOWER_BOUND, MAX_RETRIES_UPPER_BOUND].

    Raises:
        TypeError: if value is not an integer.
    """
    if not isinstance(value, int):
        raise TypeError(f"max_retries must be int, got {type(value).__name__}")
    return max(MAX_RETRIES_LOWER_BOUND, min(MAX_RETRIES_UPPER_BOUND, value))


def build_ddrescue_args_with_overrides(
    profile: RecoveryProfile,
    source: str,
    destination: str,
    mapfile: str,
    *,
    max_retries: Optional[int] = None,
) -> List[str]:
    """Build ddrescue args with optional bounded --max-retries override.

    If max_retries is provided it overrides the profile default retry count,
    but is clamped to [MAX_RETRIES_LOWER_BOUND, MAX_RETRIES_UPPER_BOUND].
    The safe profile (-n, no retries) ignores max_retries > 0 to preserve
    its low-stress guarantee.

    Args:
        profile:     RecoveryProfile enum value.
        source:      Source block device path.
        destination: Destination path.
        mapfile:     ddrescue mapfile path.
        max_retries: Optional bounded retry override.

    Returns:
        List of strings for subprocess (no shell=True).
    """
    if not isinstance(profile, RecoveryProfile):
        raise ValueError(f"Invalid recovery profile: {profile!r}")

    spec = _PROFILE_ARGS[profile]
    args: List[str] = list(_BASE_ARGS)

    # Profile-specific extra flags (excluding -r which we handle separately)
    for flag in spec.extra_args:
        if flag not in ("-d", "-n"):
            raise ValueError(f"Unexpected extra_arg in profile {profile.value}: {flag!r}")
        if flag not in args:
            args.append(flag)

    # Determine effective retry count
    if max_retries is not None:
        effective_retries = validate_max_retries(max_retries)
        # Safe First profile must not be overridden to add retries — preserve low-stress guarantee
        if profile == RecoveryProfile.SAFE_FIRST and effective_retries > 0:
            effective_retries = 0
    else:
        effective_retries = spec.retry_passes

    if effective_retries > 0:
        args += ["-r", str(effective_retries)]

    args += [source, destination, mapfile]
    return args
