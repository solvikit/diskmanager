#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SOURCE_HELPER="$(readlink -f "$PROJECT_ROOT/scripts/diskmanager-helper.py")"
SOURCE_RECOVERY_CONTRACT="$(readlink -f "$PROJECT_ROOT/scripts/recovery_profile_contract.py")"
INSTALL_HELPER="/usr/libexec/diskmanager-helper.py"
INSTALL_RECOVERY_CONTRACT="/usr/libexec/recovery_profile_contract.py"
ACTION_FILE="/usr/share/polkit-1/actions/org.diskmanager.smartctl.policy"

echo "[diskmanager] Installing privileged SMART helper..."
echo "[diskmanager] Source helper: $SOURCE_HELPER"

echo "[diskmanager] Installing helper to $INSTALL_HELPER"
sudo install -d -m 0755 /usr/libexec
sudo install -m 0755 "$SOURCE_HELPER" "$INSTALL_HELPER"
sudo install -m 0644 "$SOURCE_RECOVERY_CONTRACT" "$INSTALL_RECOVERY_CONTRACT"
sudo chown root:root "$INSTALL_HELPER"
sudo chown root:root "$INSTALL_RECOVERY_CONTRACT"

echo "[diskmanager] Installing polkit action: $ACTION_FILE"
sudo install -m 0644 "$PROJECT_ROOT/packaging/org.diskmanager.smartctl.policy" "$ACTION_FILE"

echo "[diskmanager] No passwordless rule installed: helper actions require"
echo "  auth_admin."

if command -v systemctl >/dev/null 2>&1; then
    sudo systemctl reload polkit 2>/dev/null || sudo systemctl restart polkit 2>/dev/null || true
fi

echo "[diskmanager] Done."
echo "[diskmanager] Verify helper call with:"
echo "  pkexec $INSTALL_HELPER smart-read --device /dev/sda --device-type ata --timeout 12"
