#!/bin/sh
# DiskManager maintainer script: postinst
# Installs runtime prerequisites created at package-install time:
#   - reload polkit so the shipped action takes effect
#   - retire the udev rule of earlier builds (raw disk access for `smartmon`)
#   - precompile /opt/diskmanager bytecode
# Idempotent: safe to run on install, upgrade and reconfigure.
set -e

case "$1" in
    configure|reconfigure|abort-upgrade)
        # Migrate away the legacy passwordless polkit rule installed by
        # older manual setup. The historical file is known byte-for-byte
        # (it was written by a fixed heredoc), so its sha256 is embedded
        # below — Debian allows excluding /usr/share/doc, so the digest
        # cannot live in a shipped file. Only an exact hash match is
        # ours — any local modification means the file belongs to the
        # administrator and is left alone.
        _rules_dir="/etc/polkit-1/rules.d"
        if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
            _rules_dir="${POLKIT_RULES_DIR:-$_rules_dir}"
        fi
        _legacy="$_rules_dir/90-diskmanager-smart.rules"
        _legacy_sha="50bd0d0a0ab65084f580feebda0bd760dea4484911275033cbb173003d6e1bc8"
        # Every reappearance is moved aside under a unique backup name.
        if [ -f "$_legacy" ] && \
            [ "$(sha256sum "$_legacy" 2>/dev/null | cut -d' ' -f1)" \
              = "$_legacy_sha" ]; then
            _backup="${_legacy}.diskmanager-removed"
            _i=1
            while [ -e "$_backup" ]; do
                _backup="${_legacy}.diskmanager-removed.$_i"
                _i=$((_i + 1))
            done
            if mv "$_legacy" "$_backup" 2>/dev/null; then
                echo "diskmanager: passwordless polkit rule moved to" \
                    "$_backup" >&2
            fi
        fi

        # Earlier builds shipped a udev rule giving group smartmon raw
        # read/write access to every disk. SMART never worked through it:
        # the kernel refuses ATA/NVMe pass-through without root, the pkexec
        # helper does that job. Move the rule aside (udev reads *.rules only)
        # and take back the access it left on live device nodes. The cleanup
        # is keyed on the moved file, so a failed one is retried next time.
        _udev_dir="/etc/udev/rules.d"
        _dev_dir="/dev"
        if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
            _udev_dir="${UDEV_RULES_DIR:-$_udev_dir}"
            _dev_dir="${DISKMANAGER_DEV_DIR:-$_dev_dir}"
        fi
        _udev_rule="$_udev_dir/99-smartmon.rules"
        if grep -q smartmon "$_udev_rule" 2>/dev/null; then
            if mv -f "$_udev_rule" "$_udev_rule.diskmanager-removed"; then
                echo "diskmanager: raw disk access rule moved to" \
                    "$_udev_rule.diskmanager-removed" >&2
            fi
        fi
        if [ -e "$_udev_rule.diskmanager-removed" ]; then
            _left=0
            if command -v udevadm >/dev/null 2>&1; then
                udevadm control --reload >/dev/null 2>&1 || _left=1
                # Events already running with the old rule must finish first.
                udevadm settle --timeout=10 >/dev/null 2>&1 || _left=1
            fi
            for dev in "$_dev_dir"/sd* "$_dev_dir"/nvme*; do
                # -e (not -b/-c) so the sandbox test can use regular files.
                [ -e "$dev" ] || continue
                if getent group smartmon >/dev/null 2>&1; then
                    setfacl -x g:smartmon "$dev" 2>/dev/null || _left=1
                fi
                # The oldest rule made smartmon the owning group; udev resets
                # that only on "add", so restore the system defaults here.
                [ "$(stat -L -c %G "$dev" 2>/dev/null)" = "smartmon" ] || continue
                if [ -c "$dev" ]; then
                    chown root:root "$dev" && chmod 0600 "$dev" || _left=1
                else
                    chown root:disk "$dev" && chmod 0660 "$dev" || _left=1
                fi
            done
            if [ "$_left" = 1 ]; then
                echo "diskmanager: could not remove direct disk access of group" \
                    "smartmon; restart the computer to finish" >&2
            fi
        fi

        if command -v systemctl >/dev/null 2>&1; then
            systemctl reload polkit.service >/dev/null 2>&1 || \
                systemctl restart polkit.service >/dev/null 2>&1 || true
            # Pick up new/changed unit files on every configure.
            systemctl daemon-reload >/dev/null 2>&1 || true
            # Weekly drivedb auto-update timer (W4.2). Enable policy:
            #   fresh install ($2 empty AND no state markers) -> enable
            #     unconditionally.  Either marker proves a previous package
            #     life, so an empty $2 with a marker (dpkg may pass none on
            #     reinstall-after-remove) is NOT fresh — fall through to the
            #     regular policy below instead of wiping the admin's choice.
            #   unit already enabled     -> just (re)start the timer and
            #     drop a stale disabled-marker: e.g. remove->reinstall keeps
            #     the wants symlink, so the marker may linger while systemd
            #     still reports enabled — do not leave the timer stopped
            #     until reboot.
            #   unit disabled + marker   -> admin disabled via the app: keep.
            #   unit disabled + was-enabled marker -> admin ran
            #     `systemctl disable` manually: respect.
            #   disabled w/o markers     -> unit never enabled (upgrade from
            #     a pre-timer release): enable.
            _drivedb_marker="/var/lib/diskmanager/timer-disabled-by-user"
            _drivedb_was_enabled="/var/lib/diskmanager/timer-was-enabled"
            if [ "${DISKMANAGER_TEST:-0}" = "1" ]; then
                _drivedb_marker="${DRIVEDB_DISABLED_MARKER:-$_drivedb_marker}"
                _drivedb_was_enabled="${DRIVEDB_ENABLED_MARKER:-$_drivedb_was_enabled}"
            fi
            _drivedb_dir="$(dirname "$_drivedb_was_enabled")"
            _enable_timer=0
            if [ "$1" = "configure" ]; then
                _isen="$(systemctl is-enabled \
                    diskmanager-drivedb-update.timer 2>/dev/null || true)"
                # Either marker = state from a previous package life, so an
                # empty $2 does NOT make this a fresh install — fall through
                # to the regular policy instead of enabling unconditionally.
                if [ -z "${2:-}" ] && [ ! -f "$_drivedb_marker" ] && \
                    [ ! -f "$_drivedb_was_enabled" ]; then
                    _enable_timer=1
                elif [ "$_isen" = "enabled" ] || \
                     [ "$_isen" = "enabled-runtime" ]; then
                    systemctl start diskmanager-drivedb-update.timer \
                        >/dev/null 2>&1 || true
                    # Both marker effects apply to a PERSISTENT enable
                    # only: a --runtime enable evaporates on reboot, so it
                    # neither stamps was-enabled nor clears the admin's
                    # opt-out — dropping the disabled-marker here would
                    # become a permanent re-enable after the next reboot.
                    if [ "$_isen" = "enabled" ]; then
                        rm -f "$_drivedb_marker" 2>/dev/null || true
                        [ -d "$_drivedb_dir" ] || \
                            install -d -m 0755 "$_drivedb_dir" 2>/dev/null || true
                        touch "$_drivedb_was_enabled" 2>/dev/null || true
                    fi
                elif [ -f "$_drivedb_marker" ]; then
                    :  # admin disabled via the app — honored while off
                else
                    case "$_isen" in
                        masked*)
                            ;;  # admin masked the unit — hands off
                        disabled)
                            [ -f "$_drivedb_was_enabled" ] || _enable_timer=1
                            ;;
                        *)
                            _enable_timer=1  # static/unknown — try to enable
                            ;;
                    esac
                fi
            fi
            if [ "$_enable_timer" = "1" ]; then
                # Create the state dir only if absent — do not reset the
                # mode of an existing /var/lib/diskmanager.
                [ -d "$_drivedb_dir" ] || \
                    install -d -m 0755 "$_drivedb_dir" 2>/dev/null || true
                rm -f "$_drivedb_marker" 2>/dev/null || true
                systemctl enable --now diskmanager-drivedb-update.timer \
                    >/dev/null 2>&1 || true
                # Record the achieved state, not the command rc:
                # enable --now can fail in chroot/containers while the
                # enabled bit is still set.
                if [ "$(systemctl is-enabled \
                        diskmanager-drivedb-update.timer 2>/dev/null)" \
                        = "enabled" ]; then
                    touch "$_drivedb_was_enabled" 2>/dev/null || true
                fi
            fi
        fi

        if command -v python3 >/dev/null 2>&1; then
            python3 -m compileall -q /opt/diskmanager >/dev/null 2>&1 || true
        fi
        ;;
esac

exit 0
