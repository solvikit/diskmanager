"""core/fs_repair_manager.py - FS repair orchestration (TODO 10.11).

Safety model:
- GUI must stay non-root.
- Privileged actions run only via pkexec helper wrappers.
- Auto-mode permits read-only checks only.
- Any write-capable flow requires Manual-mode.
- Mount guard blocks operations on mounted/system partitions.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, Optional

from core.mount_guard import MountedDeviceError, assert_not_mounted
from core.privileged_helper import (
    fs_detect_via_helper,
    fsck_btrfs_via_helper,
    fsck_ext_via_helper,
    fsck_ntfs_via_helper,
    fsck_xfs_via_helper,
    photorec_run_via_helper,
    surface_validate_via_helper,
    testdisk_run_via_helper,
)

logger = logging.getLogger(__name__)

_FS_TOOL_MAP = {
    "ext2": "ext",
    "ext3": "ext",
    "ext4": "ext",
    "xfs": "xfs",
    "btrfs": "btrfs",
    "ntfs": "ntfs",
    "ntfs3": "ntfs",
}

_SYSTEM_MOUNTPOINTS = {"/", "/boot", "/boot/efi", "/home"}


class FSRepairManager:
    """High-level fs-repair orchestration facade.

    This class keeps all operation gates in one place before calling helper
    subcommands. It is intentionally UI-agnostic.
    """

    def __init__(
        self,
        *,
        op_mode_mgr=None,
        helper_path: Optional[str] = None,
        logger_in: Optional[logging.Logger] = None,
    ) -> None:
        self._op_mode_mgr = op_mode_mgr
        self._helper_path = helper_path
        self._log = logger_in or logger

    def detect_fs(self, target: str) -> Dict[str, Any]:
        """Read-only filesystem detection."""
        return fs_detect_via_helper(target, helper_path=self._helper_path, logger_in=self._log)

    def run_check(
        self,
        partition: str,
        *,
        expected_fs: Optional[str] = None,
        readonly: bool = True,
    ) -> Dict[str, Any]:
        """Run consistency check for a partition.

        readonly=True  -> safe check mode
        readonly=False -> repair mode (manual only)
        """
        if not readonly:
            gate = self._require_manual_mode("fs_repair")
            if gate:
                return gate

        mount_gate = self._require_unmounted(partition)
        if mount_gate:
            return mount_gate

        detect_payload = self.detect_fs(partition)
        if detect_payload.get("error"):
            return detect_payload

        fs_type = self._resolve_fs(expected_fs, detect_payload.get("fs_type"))
        detected_fs = self._resolve_fs(None, detect_payload.get("fs_type"))
        if expected_fs and detected_fs and fs_type != detected_fs:
            return {
                "ok": False,
                "error": "fs_type_mismatch",
                "partition": partition,
                "expected_fs": fs_type,
                "detected_fs": detected_fs,
            }
        if not fs_type:
            return {
                "ok": False,
                "error": "fs_type_unknown",
                "partition": partition,
                "detected_fs": detect_payload.get("fs_type", ""),
            }

        return self._run_fsck(fs_type, partition, readonly=readonly)

    def run_repair(self, partition: str, *, expected_fs: Optional[str] = None) -> Dict[str, Any]:
        """Write-capable fs repair (manual mode only)."""
        return self.run_check(partition, expected_fs=expected_fs, readonly=False)

    def run_testdisk(self, device: str) -> Dict[str, Any]:
        """Structure recovery entrypoint (manual mode only)."""
        gate = self._require_manual_mode("testdisk")
        if gate:
            return gate
        mount_gate = self._require_unmounted(device)
        if mount_gate:
            return mount_gate
        return testdisk_run_via_helper(device, helper_path=self._helper_path, logger_in=self._log)

    def run_photorec(self, device: str, output_dir: str) -> Dict[str, Any]:
        """File carving entrypoint (manual mode only)."""
        gate = self._require_manual_mode("photorec")
        if gate:
            return gate
        mount_gate = self._require_unmounted(device)
        if mount_gate:
            return mount_gate
        return photorec_run_via_helper(
            device,
            output_dir,
            helper_path=self._helper_path,
            logger_in=self._log,
        )

    def run_surface_validation(
        self,
        device: str,
        *,
        device_type: str = "",
        mapfile_dir: str = "/tmp/diskmanager/surface",
        serial: Optional[str] = None,
        resume: bool = False,
    ) -> Dict[str, Any]:
        """Post-wipe surface validation.

        HDD: read-only ddrescue pass -> mapfile.
        SSD/NVMe: no remap; returns recommendation payload.
        """
        normalized_type = (device_type or "").strip().upper()
        if normalized_type in {"SSD", "NVME"}:
            return {
                "ok": True,
                "mode": "advisory",
                "device": device,
                "device_type": normalized_type,
                "summary": "surface_remap_not_applicable",
                "recommendations": [
                    "recheck_smart",
                    "secure_erase_or_format_outside_v1",
                    "run_fstrim_only_if_filesystem_exists",
                ],
            }

        mapdir = Path(mapfile_dir).expanduser()
        # Map is keyed by device identity so a different disk receiving the
        # same device node cannot silently resume another disk's map.
        ident = re.sub(r"[^A-Za-z0-9_.-]", "_", serial) if serial else "noid"
        mapfile = str(mapdir / f"{Path(device).name}.{ident}.surface.map")
        # A fresh validation always starts with a clean map; resume is opt-in.
        if not resume:
            Path(mapfile).unlink(missing_ok=True)
        return surface_validate_via_helper(
            device,
            mapfile,
            helper_path=self._helper_path,
            logger_in=self._log,
        )

    def _require_manual_mode(self, action: str) -> Optional[Dict[str, Any]]:
        if self._op_mode_mgr is None:
            return None
        is_auto = getattr(self._op_mode_mgr, "is_auto", lambda: False)()
        if is_auto:
            return {
                "ok": False,
                "error": "auto_mode_blocks_write",
                "action": action,
            }
        return None

    def _require_unmounted(self, target: str) -> Optional[Dict[str, Any]]:
        try:
            assert_not_mounted(target)
            return None
        except MountedDeviceError as exc:
            mounts = [
                {"device": m.device, "mountpoint": m.mountpoint}
                for m in exc.mount_points
            ]
            has_system = any(m.mountpoint in _SYSTEM_MOUNTPOINTS for m in exc.mount_points)
            return {
                "ok": False,
                "error": "system_mount_blocked" if has_system else "device_mounted",
                "target": target,
                "mount_points": mounts,
            }

    @staticmethod
    def _resolve_fs(expected_fs: Optional[str], detected_fs: Optional[str]) -> str:
        if expected_fs:
            return expected_fs.strip().lower()
        if not detected_fs:
            return ""
        return str(detected_fs).strip().lower()

    def _run_fsck(self, fs_type: str, partition: str, *, readonly: bool) -> Dict[str, Any]:
        bucket = _FS_TOOL_MAP.get(fs_type)
        if bucket == "ext":
            return fsck_ext_via_helper(
                partition,
                readonly=readonly,
                helper_path=self._helper_path,
                logger_in=self._log,
            )
        if bucket == "xfs":
            return fsck_xfs_via_helper(
                partition,
                readonly=readonly,
                helper_path=self._helper_path,
                logger_in=self._log,
            )
        if bucket == "btrfs":
            return fsck_btrfs_via_helper(
                partition,
                readonly=readonly,
                helper_path=self._helper_path,
                logger_in=self._log,
            )
        if bucket == "ntfs":
            if readonly:
                return {
                    "ok": False,
                    "error": "readonly_not_supported",
                    "fs_type": fs_type,
                    "partition": partition,
                }
            return fsck_ntfs_via_helper(
                partition,
                helper_path=self._helper_path,
                logger_in=self._log,
            )

        return {
            "ok": False,
            "error": "unsupported_fs",
            "fs_type": fs_type,
            "partition": partition,
        }
