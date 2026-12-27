#!/usr/bin/env python3
"""WCAG contrast checker for hardcoded UI color pairs.

Extracts #rrggbb literals from ui/ sources, evaluates the pairs that
represent text-on-background usage (curated list below), and reports
ratios against the 4.5:1 minimum for normal text.

Usage:
    python3 scripts/dev/check_contrast.py            # human report
    python3 scripts/dev/check_contrast.py --json     # machine report
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

# (name, foreground, background) — semantic roles resolved via
# ui.theme_helpers.semantic under the active palette (requires QApplication).
PAIRS = [
    ("health badge Good",    "badge_text", "ok"),
    ("health badge Caution", "badge_text", "warn"),
    ("health badge Bad",     "badge_text", "error"),
    ("health badge Unknown", "badge_text", "muted_bg"),
    ("header detail",        "muted",      "base_bg"),
    ("settings badge",       "badge_text", "info"),
    ("warning banner text",  "text",       "warn_bg"),
    ("secondary text",       "muted",      "panel"),
]


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * _srgb_to_linear(r) + 0.7152 * _srgb_to_linear(g) + 0.0722 * _srgb_to_linear(b)


def ratio(fg: str, bg: str) -> float:
    l1, l2 = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def violations(min_ratio: float = 4.5, resolve=None) -> list[dict]:
    """Check curated pairs. *resolve* maps a semantic role name to #rrggbb;
    pairs with a literal "#hex" are used as-is (backwards compat)."""
    if resolve is None:
        def resolve(token):  # noqa: D103
            return token if token.startswith("#") else "#000000"
    out = []
    for name, fg, bg in PAIRS:
        f, b = resolve(fg), resolve(bg)
        r = ratio(f, b)
        if r < min_ratio:
            out.append({
                "pair": name, "fg": f, "bg": b, "ratio": round(r, 2),
            })
    return out


def main() -> int:
    bad = violations()
    if "--json" in sys.argv:
        print(json.dumps(bad, ensure_ascii=False, indent=2))
    else:
        if not bad:
            print("All curated color pairs meet 4.5:1")
        for v in bad:
            print(f"{v['pair']:<22} {v['fg']} on {v['bg']}: {v['ratio']} < 4.5")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
