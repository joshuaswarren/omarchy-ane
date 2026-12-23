#!/usr/bin/env bash
# Build row (class=build): the omarchy-ane-modules-aurora-egpu-6.2 package (packaging/arch, #886) from a checkout of
# origin/main at the named commit. makepkg only: nothing is installed or loaded.
#   g3pkg-build.sh <full commit sha>
set -euo pipefail
WANT=${1:?commit sha}
W=/home/joshuawarren/scratch/g3-spin
SRC=$W/omarchy-ane-main
KREL=7.3.0-6-2-egpu-ARCH
PKGVER=0.5.15.${WANT:0:7}

[ "$(hostname)" = jw16-linux ] || { echo "REFUSED: host is $(hostname)"; exit 2; }
[ "$(uname -r)" = "$KREL" ] || { echo "REFUSED: kernel is $(uname -r)"; exit 2; }
HEAD=$(git -C "$SRC" rev-parse HEAD)
[ "$HEAD" = "$WANT" ] || { echo "REFUSED: checkout is $HEAD, want $WANT"; exit 2; }
[ -z "$(git -C "$SRC" status --porcelain --untracked-files=no)" ] || { echo "REFUSED: checkout has local changes"; exit 2; }

cd "$SRC/packaging/arch/omarchy-ane-modules-aurora-egpu-6.2"
OMARCHY_ANE_KBUILD=/usr/src/linux-aurora OMARCHY_ANE_PKGVER=$PKGVER MAKEFLAGS=-j2 makepkg -f
PKG=$PWD/omarchy-ane-modules-aurora-egpu-6.2-$PKGVER-1-aarch64.pkg.tar.xz
[ -f "$PKG" ] || PKG=$(ls "$PWD"/omarchy-ane-modules-aurora-egpu-6.2-"$PKGVER"-1-aarch64.pkg.tar.* | head -1)
[ -f "$PKG" ] || { echo "FAILED: no package file"; exit 3; }
tar -tf "$PKG" | grep -qx "usr/lib/modules/$KREL/updates/ane.ko" || { echo "FAILED: package has no updates/ane.ko"; exit 3; }
modinfo -F vermagic src/ane/ane.ko | grep -q "^$KREL " || { echo "FAILED: vermagic"; exit 3; }
ln -sfn "$PKG" "$W/egpu-6.2.pkg"
{
  echo "commit $HEAD"
  echo "package $PKG sha256 $(sha256sum "$PKG" | cut -d' ' -f1)"
  echo "ane.ko build-id $(readelf -n src/ane/ane.ko | awk '/Build ID:/{print $3; exit}') version $(modinfo -F version src/ane/ane.ko) sha256 $(sha256sum src/ane/ane.ko | cut -d' ' -f1)"
} | tee "$W/pkg-identity.txt"
echo "G3PKG-BUILD-OK"
