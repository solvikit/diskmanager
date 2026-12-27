#!/bin/sh
# DiskManager maintainer script: postrm
# remove: drop bytecode caches produced by postinst (not user data).
# purge:  additionally drop residual files under /opt/diskmanager and
#         the backup of the retired udev rule.
# User configuration (~/.config/...) is never touched.
set -e

case "$1" in
    remove|purge)
        find /opt/diskmanager -type d -name '__pycache__' \
            -prune -exec rm -rf {} + 2>/dev/null || true
        ;;
esac

case "$1" in
    purge)
        rm -rf /opt/diskmanager 2>/dev/null || true
        # Purge is a clean slate: drop the timer-state markers (postinst
        # consults them), the toggle lock-file and the wants-symlink, so
        # a later install starts fresh.  On plain `remove` all of them
        # survive on purpose: the symlink lets `is-enabled` report
        # "enabled" and postinst can then re-enable the timer on
        # reinstall.
        _drivedb_dir="/var/lib/diskmanager"
        _drivedb_marker="$_drivedb_dir/timer-disabled-by-user"
        _drivedb_was_enabled="$_drivedb_dir/timer-was-enabled"
        _wants_link="/etc/systemd/system/timers.target.wants/diskmanager-drivedb-update.timer"
        if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
            _drivedb_marker="${DRIVEDB_DISABLED_MARKER:-$_drivedb_marker}"
            _drivedb_was_enabled="${DRIVEDB_ENABLED_MARKER:-$_drivedb_was_enabled}"
            _drivedb_dir="$(dirname "$_drivedb_marker")"
            _wants_link="${DRIVEDB_WANTS_LINK:-$_wants_link}"
        fi
        # The drivedb-timer.lock entry is a legacy cleanup: the live lock
        # moved to /run/diskmanager (a path in a purgeable dir would
        # leave a held lock on a dead inode, splitting serialization
        # across old/new inodes after reinstall).  Helpers from earlier
        # builds created it here — removing the stale path lets the
        # state dir go away with rmdir below.
        rm -f "$_drivedb_marker" "$_drivedb_was_enabled" \
            "$_drivedb_dir/drivedb-timer.lock" "$_wants_link" \
            2>/dev/null || true
        rmdir "$_drivedb_dir" 2>/dev/null || true
        _udev_dir="/etc/udev/rules.d"
        if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
            _udev_dir="${UDEV_RULES_DIR:-$_udev_dir}"
        fi
        # Backup of the retired rule, written by postinst.
        rm -f "$_udev_dir/99-smartmon.rules.diskmanager-removed" 2>/dev/null || true
        ;;
esac

case "$1" in
    disappear)
        # The package is being replaced — a `purge` may never follow, so
        # the enabled-symlink must not linger (unlike plain `remove`,
        # where postinst needs it to restore the timer on reinstall).
        # But a replacement may ship the same unit — keep the symlink then.
        _wants_link="/etc/systemd/system/timers.target.wants/diskmanager-drivedb-update.timer"
        _unit_path="/usr/lib/systemd/system/diskmanager-drivedb-update.timer"
        if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
            _wants_link="${DRIVEDB_WANTS_LINK:-$_wants_link}"
            _unit_path="${DRIVEDB_UNIT_PATH:-$_unit_path}"
        fi
        [ -e "$_unit_path" ] || rm -f "$_wants_link" 2>/dev/null || true
        ;;
esac

case "$1" in
    remove|purge|disappear)
        # NOTE: the timers.target.wants symlink is deliberately NOT removed
        # on `remove` — see the `purge`/`disappear` cases for its cleanup.
        # Keeping it on `remove` preserves the enabled-state postinst needs
        # on reinstall.
        if command -v systemctl >/dev/null 2>&1; then
            systemctl daemon-reload >/dev/null 2>&1 || true
        fi
        ;;
esac

exit 0
