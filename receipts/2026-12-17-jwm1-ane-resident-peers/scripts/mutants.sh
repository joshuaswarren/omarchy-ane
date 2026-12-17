#!/bin/bash
# usage: mutants.sh <repo root>   (restores libane/ane.c afterwards)
# Each mutant of libane/ane.c must BUILD and make test_libane_ioctl FAIL (rc 1). rc 2 = did not build = invalid.
cd "${1:-.}/libane" || exit 9
cp ane.c /tmp/wG2/ane.c.orig
mut() {
  cp /tmp/wG2/ane.c.orig ane.c
  python3 - "$1" "$2" <<'EOF'
import sys
s = open("ane.c").read()
a, b = sys.argv[1], sys.argv[2]
assert s.count(a) == 1, "anchor count %d for %r" % (s.count(a), a)
open("ane.c", "w").write(s.replace(a, b))
EOF
  [ $? = 0 ] || { echo "MUTANT NOT APPLIED: $1"; return; }
  if ! (cd ../tools && make test_libane_ioctl >/tmp/wG2/mut-build.out 2>&1); then echo "BUILD FAIL (invalid mutant): $1"; return; fi
  (cd ../tools && ./test_libane_ioctl ../fixtures/h14-anec >/tmp/wG2/mut.out 2>&1)
  echo "rc=$? killed-if-1: $1"
}
mut 'for (bdx = 2; bdx < ANE_TILE_COUNT && e < nn->nresident; bdx++) {' 'for (bdx = 1; bdx < ANE_TILE_COUNT && e < nn->nresident; bdx++) {'
mut 'if (ret && errno == EINVAL && e) {' 'if (0) {'
mut 'if (nn == peer || nn->fd != peer->fd) {' 'if (nn == peer) {'
mut 'if ((uint32_t)bdx > resident_free_slots(nn)) {' 'if ((uint32_t)bdx > resident_free_slots(nn) + 99) {'
mut '		if (resident_has(nn, want[i])) {' '		if (resident_has(nn, want[i]) && 0) {'
mut '		nn->nresident = 0;
		ret = ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT, &bare);' '		ret = ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT, &bare);'
cp /tmp/wG2/ane.c.orig ane.c
(cd ../tools && make test_libane_ioctl >/dev/null 2>&1 && ./test_libane_ioctl ../fixtures/h14-anec 2>&1 | tail -1)
