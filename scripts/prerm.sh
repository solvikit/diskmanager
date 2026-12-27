#!/bin/sh
# DiskManager maintainer script: prerm
# Stop the weekly drivedb update timer BEFORE dpkg removes the unit files.
# Only `remove` is handled: on deconfigure/upgrade the unit files stay in
# place, so there is no orphan risk and the admin's state must be kept.
#
# `stop`, NOT `disable`: `disable` would flip the enabled-state that the
# admin controls through the app toggle (see the marker file in postinst).
# The wants-symlink left behind is kept by postrm on `remove` (needed for
# reinstall detection) and cleaned on `purge`/`disappear`.
set -e

case "$1" in
    remove)
        if command -v systemctl >/dev/null 2>&1; then
            systemctl stop diskmanager-drivedb-update.timer \
                >/dev/null 2>&1 || true
        fi
        ;;
esac

exit 0
