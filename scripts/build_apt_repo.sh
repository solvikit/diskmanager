#!/usr/bin/env bash
# Build a signed APT repository index for DiskManager .deb artifacts.
#
#   DISKMANAGER_REPO_KEY=<keyid> scripts/build_apt_repo.sh [repo_dir]
#
# repo_dir defaults to dist/apt/. .deb files are taken from dist/.
# Requires: reprepro, gpg. The signing key comes from the environment
# (CI secret), never from this repository.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${1:-$ROOT/dist/apt}"
DIST_DIR="$ROOT/dist"

command -v reprepro >/dev/null 2>&1 || {
    echo "reprepro not installed (apt install reprepro)" >&2; exit 1; }
[ -n "${DISKMANAGER_REPO_KEY:-}" ] || {
    echo "DISKMANAGER_REPO_KEY (GPG key id) is not set" >&2; exit 1; }

mkdir -p "$REPO/conf"
cp "$ROOT/packaging/apt/distributions" "$REPO/conf/distributions"

shopt -s nullglob
debs=("$DIST_DIR"/diskmanager_*_all.deb)
[ "${#debs[@]}" -gt 0 ] || { echo "no .deb in $DIST_DIR — run scripts/build.sh first" >&2; exit 1; }

for deb in "${debs[@]}"; do
    echo "[repo] includedeb $deb"
    reprepro -b "$REPO" includedeb stable "$deb"
done

echo "[repo] repository at $REPO"
echo "[repo] publish $REPO as-is (static hosting); clients use packaging/apt/diskmanager.sources"
