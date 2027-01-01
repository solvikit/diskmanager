#!/usr/bin/env bash
# DiskManager package build entrypoint.
#
#   scripts/build.sh [--stage-only] [--out DIR]
#
# --stage-only : build the staging root at dist/staging/ and stop.
# default      : staging + .deb assembly via dpkg-deb into dist/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="diskmanager"
DIST="$ROOT/dist"
STAGE_ONLY=0
STAGE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --stage-only) STAGE_ONLY=1 ;;
        --out) DIST="$2"; shift ;;
        -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
    shift
done

VERSION="$(sed -n 's/^APP_VERSION *= *"\(.*\)"/\1/p' "$ROOT/core/version.py")"
[ -n "$VERSION" ] || { echo "cannot read APP_VERSION" >&2; exit 1; }

STAGE="$DIST/staging"
rm -rf "$STAGE"
mkdir -p "$STAGE"

OPT="$STAGE/opt/$PKG"
mkdir -p "$OPT/bin" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/libexec" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/metainfo" \
         "$STAGE/usr/share/polkit-1/actions" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" \
         "$STAGE/usr/lib/systemd/system" \
         "$STAGE/etc/logrotate.d" \
         "$STAGE/DEBIAN"

echo "[build] staging application tree -> $OPT"
for item in main.py diskmanager-mcp core ui modules cli resources locales config; do
    [ -e "$ROOT/$item" ] && cp -a "$ROOT/$item" "$OPT/"
done
cp -a "$ROOT/config.ini.example" "$OPT/"
# core/privileged_helper.py и core/recovery_tuning.py грузят контракт отсюда.
install -D -m 0644 "$ROOT/scripts/recovery_profile_contract.py" \
    "$OPT/scripts/recovery_profile_contract.py"

# Свежие .mo из .po, чтобы в пакет не попал устаревший каталог.
# Без gettext оставляем скопированные из репозитория .mo.
if command -v msgfmt >/dev/null; then
    for po in "$OPT"/locales/*/LC_MESSAGES/diskmanager.po; do
        [ -e "$po" ] || continue
        msgfmt --check -o "${po%.po}.mo" "$po"
    done
fi

# Drop developer artefacts that must never ship.
find "$OPT" -type d \( -name '__pycache__' -o -name 'tests' \) -prune -exec rm -rf {} +
find "$OPT" -name '*.pyc' -delete
rm -rf "$OPT/venv" "$OPT/config.ini" 2>/dev/null || true

for cmd in diskmanager-gui diskmanager-mcp diskmanager-cli; do
    install -m 0755 "$ROOT/packaging/$cmd" "$OPT/bin/$cmd"
done
# CLI нужен в PATH — шаблон бага просит вывод `diskmanager-cli status`.
ln -sfn "/opt/$PKG/bin/diskmanager-cli" "$STAGE/usr/bin/diskmanager-cli"

echo "[build] helper + polkit/applications assets"
install -m 0755 "$ROOT/scripts/diskmanager-helper.py" \
    "$STAGE/usr/libexec/diskmanager-helper.py"
install -m 0644 "$ROOT/scripts/recovery_profile_contract.py" \
    "$STAGE/usr/libexec/recovery_profile_contract.py"
ln -sfn diskmanager-helper.py "$STAGE/usr/libexec/diskmanager-helper"
install -m 0644 "$ROOT/packaging/org.diskmanager.smartctl.policy" \
    "$STAGE/usr/share/polkit-1/actions/"
install -m 0644 "$ROOT/packaging/diskmanager.desktop" \
    "$STAGE/usr/share/applications/"
install -m 0644 "$ROOT/packaging/io.github.solvikit.diskmanager.metainfo.xml" \
    "$STAGE/usr/share/metainfo/"
install -m 0644 "$ROOT/resources/diskmanager.svg" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps/diskmanager.svg"
mkdir -p "$STAGE/usr/share/doc/$PKG"
install -m 0644 "$ROOT/packaging/copyright" "$STAGE/usr/share/doc/$PKG/"
install -m 0644 "$ROOT/packaging/apt/diskmanager.sources.example" \
    "$STAGE/usr/share/doc/$PKG/"
install -m 0644 "$ROOT/packaging/legacy-90-diskmanager-smart.rules" \
    "$STAGE/usr/share/doc/$PKG/"
install -m 0644 "$ROOT/packaging/diskmanager-drivedb-update.service" \
    "$STAGE/usr/lib/systemd/system/"
install -m 0644 "$ROOT/packaging/diskmanager-drivedb-update.timer" \
    "$STAGE/usr/lib/systemd/system/"
# Ротация /var/log/diskmanager-helper.log (helper держит файл открытым —
# поэтому copytruncate).
install -m 0644 "$ROOT/packaging/diskmanager.logrotate" \
    "$STAGE/etc/logrotate.d/diskmanager"

echo "[build] verifying staged helper is byte-identical to the audited source"
cmp -s "$ROOT/scripts/diskmanager-helper.py" \
      "$STAGE/usr/libexec/diskmanager-helper.py" \
    || { echo "helper mismatch" >&2; exit 1; }

SIZE_KB="$(du -sk "$STAGE" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<CTRL
Package: $PKG
Version: $VERSION
Architecture: all
Maintainer: EvgeniiFedortsov <150592789+EvgeniiFedortsov@users.noreply.github.com>
Installed-Size: $SIZE_KB
Section: utils
Priority: optional
Depends: python3 (>= 3.11), python3-pyqt6, python3-pyqtgraph, python3-pyudev, python3-yaml, python3-numpy, python3-psutil, smartmontools, polkitd | policykit-1, pkexec | policykit-1, gpg, curl | wget
Recommends: sg3-utils, nvme-cli, gddrescue, fio, f3, testdisk, sleuthkit, libraw-bin, hdparm, libsecret-tools, qt6-translations-l10n, fonts-noto-core, fonts-noto-cjk
Suggests: opensuperclone
Description: Disk health monitor and safe repair assistant (PyQt6)
 GUI stays unprivileged; privileged operations run via the pkexec
 helper allowlist installed in /usr/libexec/.
CTRL
# conffile: правки администратора в logrotate-конфиге переживают обновление.
printf '/etc/logrotate.d/diskmanager\n' > "$STAGE/DEBIAN/conffiles"
install -m 0755 "$ROOT/scripts/postinst.sh" "$STAGE/DEBIAN/postinst"
install -m 0755 "$ROOT/scripts/postrm.sh" "$STAGE/DEBIAN/postrm"
install -m 0755 "$ROOT/scripts/prerm.sh" "$STAGE/DEBIAN/prerm"

echo "[build] layout check"
python3 "$ROOT/scripts/check_deb_layout.py" "$STAGE"

if [ "$STAGE_ONLY" -eq 1 ]; then
    echo "[build] --stage-only: staging root at $STAGE"
    exit 0
fi

mkdir -p "$DIST"
DEB="$DIST/${PKG}_${VERSION}_all.deb"
echo "[build] dpkg-deb -> $DEB"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB"
dpkg-deb -I "$DEB" | sed -n '1,15p'
(cd "$DIST" && sha256sum "$(basename "$DEB")" | tee "$(basename "$DEB").sha256")
echo "[build] done"
