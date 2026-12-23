#!/usr/bin/env bash
# Build row (class=build): ane.ko from the omarchy-ane checkout at the named commit, against the prepared tree of the
# running kernel, plus libane, ane-run and ane-session. Writes only under /home/joshuawarren/scratch/g3-spin. Loads nothing.
#   g3spin-build.sh <full commit sha>
set -euo pipefail
WANT=${1:?commit sha}
W=/home/joshuawarren/scratch/g3-spin
SRC=$W/omarchy-ane
KB=$W/kbuild
KDIR=/usr/src/linux-aurora
KREL=7.3.0-6-2-egpu-ARCH

[ "$(hostname)" = jw16-linux ] || { echo "REFUSED: host is $(hostname)"; exit 2; }
[ "$(uname -r)" = "$KREL" ] || { echo "REFUSED: kernel is $(uname -r)"; exit 2; }
HEAD=$(git -C "$SRC" rev-parse HEAD)
[ "$HEAD" = "$WANT" ] || { echo "REFUSED: checkout is $HEAD, want $WANT"; exit 2; }
[ -z "$(git -C "$SRC" status --porcelain --untracked-files=no)" ] || { echo "REFUSED: checkout has local changes"; exit 2; }
TREE_REL=$(sed -n 's/^#define UTS_RELEASE "\(.*\)"/\1/p' "$KDIR/include/generated/utsrelease.h")
[ "$TREE_REL" = "$KREL" ] || { echo "REFUSED: $KDIR is prepared for $TREE_REL"; exit 2; }

mkdir -p "$KB/ane"
cp -r "$SRC/ane/Makefile" "$SRC/ane/src" "$SRC/ane/include" "$SRC/ane/ane_stats_show.c" "$KB/ane/"
make -C "$KDIR" M="$KB/ane" ANE_VERSION="g3spin.${HEAD:0:8}" modules -j2
modinfo -F vermagic "$KB/ane/ane.ko" | grep -q "^$KREL " || { echo "FAILED: ane.ko vermagic is not $KREL"; exit 3; }
modinfo -p "$KB/ane/ane.ko" | grep -q '^poll_spin_us:' || { echo "FAILED: ane.ko has no poll_spin_us parameter"; exit 3; }

make -C "$SRC" libane
make -C "$SRC/tools" ane-run ane-session

{
  echo "commit $HEAD"
  echo "kernel $KREL"
  echo "gcc $(gcc --version | head -1)"
  echo "ane.ko srcversion $(modinfo -F srcversion "$KB/ane/ane.ko") version $(modinfo -F version "$KB/ane/ane.ko")"
  sha256sum "$KB/ane/ane.ko" "$SRC/tools/ane-run" "$SRC/tools/ane-session"
} | tee "$W/build-identity.txt"
echo "G3SPIN-BUILD-OK"
