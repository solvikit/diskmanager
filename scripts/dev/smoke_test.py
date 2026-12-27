"""scripts/dev/smoke_test.py — import smoke test for pre-commit hook.

Verifies core modules import cleanly (extracted from .pre-commit-config.yaml
inline `python3 -c` which broke YAML parsing).
"""

import sys

sys.path.insert(0, ".")

try:
    from core.app_config import AppConfig  # noqa: F401
    from core.smart_parser import read_smart  # noqa: F401
    from modules.smart_monitor import SmartMonitor  # noqa: F401

    print("Smoke test passed - core modules import successfully")
except ImportError as e:
    print(f"Smoke test failed: {e}")
    sys.exit(1)
