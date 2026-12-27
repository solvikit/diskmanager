"""core/bundle_exporter.py — Bundle Exporter (TODO 13.3 compatibility).

Compatibility wrapper for DiagnosticBundle to match project plan naming.
The actual implementation is in diagnostic_bundle.py.

This module provides the expected interface while delegating to DiagnosticBundle.
"""

from __future__ import annotations

from .diagnostic_bundle import DiagnosticBundle, build_bundle

# Re-export main classes and functions for compatibility
__all__ = [
    "DiagnosticBundle",
    "build_bundle",
]

# Maintain backward compatibility
BundleExporter = DiagnosticBundle
