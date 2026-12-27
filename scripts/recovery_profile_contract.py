"""Shared recovery profile contract for helper and core (TODO 8.8).

Single source of truth for:
- profile allowlist
- bounded retry limits
- ddrescue argv mapping from (profile, phase)

This module must remain dependency-light so it can be imported by
`/usr/libexec/diskmanager-helper.py` (installed helper) and by core code.
"""

from __future__ import annotations

from typing import Final

RECOVERY_PROFILE_ALLOWLIST: Final[tuple[str, ...]] = ("safe", "balanced", "deep")
RECOVERY_PROFILE_DEFAULT: Final[str] = "balanced"

RECOVERY_MAX_RETRIES_MIN: Final[int] = 0
RECOVERY_MAX_RETRIES_MAX: Final[int] = 10
RECOVERY_MAX_RETRIES_AUTO: Final[int] = -1

DDRESCUE_BASE: Final[list[str]] = ["ddrescue", "--force", "--verbose"]

PROFILE_FLAGS: Final[dict[str, list[str]]] = {
    "safe": ["-n"],
    "balanced": [],
    "deep": ["-d"],  # --idirect: direct disc access; '--direct' is not a valid ddrescue option
}

PROFILE_RETRIES: Final[dict[str, int]] = {
    "safe": 0,
    "balanced": 3,
    "deep": 10,
}

PHASE_FLAGS: Final[dict[str, list[str]]] = {
    "FAST_COPY": [],
    "REVERSE_COPY": ["-R"],
    "SCRAPING": [],
}


def normalize_profile(profile: str) -> str:
    """Normalize profile string into a valid allowlist value.

    Invalid values are downgraded to default profile.
    """
    return profile if profile in RECOVERY_PROFILE_ALLOWLIST else RECOVERY_PROFILE_DEFAULT


def clamp_max_retries(value: int) -> int:
    """Clamp retry override to hard safe bounds."""
    return max(RECOVERY_MAX_RETRIES_MIN, min(RECOVERY_MAX_RETRIES_MAX, value))


def build_ddrescue_argv(
    profile: str,
    phase: str,
    source: str,
    destination: str,
    mapfile: str,
    *,
    max_retries: int = RECOVERY_MAX_RETRIES_AUTO,
) -> list[str]:
    """Build validated ddrescue argv from profile + phase.

    Raises ValueError on invalid profile/phase.
    """
    if profile not in RECOVERY_PROFILE_ALLOWLIST:
        raise ValueError(f"invalid_profile: {profile!r}")
    if phase not in PHASE_FLAGS:
        raise ValueError(f"invalid_phase: {phase!r}")

    argv = list(DDRESCUE_BASE)
    argv += PROFILE_FLAGS[profile]
    argv += PHASE_FLAGS[phase]

    if max_retries >= 0:
        retries = clamp_max_retries(max_retries)
        if profile == "safe":
            retries = 0
    else:
        retries = PROFILE_RETRIES[profile]

    if retries > 0:
        argv += ["-r", str(retries)]

    argv += [source, destination, mapfile]
    return argv
