#!/usr/bin/env bash
# refresh-ane-module: build the repo driver from origin/main and load it in
# place of the stale in-tree ane module, with preflight, a sanity call and
# automatic rollback. What receipts/2026-12-23-jw16-repo-driver-mlp-speedup
# measured by hand, as a guarded one-shot tool.
#
# Sudo required. No reboot. The ANE must be idle (refcount 0) and no
# idle-guard ticket may be live; the sanity call takes the ANE lock.
#
#   refresh-ane-module.sh --verify-only [KERNELDIR]
#   refresh-ane-module.sh [KERNELDIR]
#   refresh-ane-module.sh --rollback /path/to/original/ane.ko
set -u

die() { echo "refresh-ane-module: $*" >&2; exit 1; }
log() { echo "refresh-ane-module: $*"; }

ARCH_UNAME=$(uname -r)
ORIG=$(modinfo -F filename ane 2>/dev/null) || die "no loaded ane module to replace"
[ -f "$ORIG" ] || die "loaded ane module file missing: $ORIG"
[ "$(id -u)" = 0 ] || die "run under sudo"

# --rollback dispatches before anything it doesn't need: it takes the module
# path as its first argument and touches neither a kernel tree nor a source
# tree, so the SRC/KERNELDIR resolution below must not run first.
if [ "${1:-}" = "--rollback" ]; then
	[ -n "${2:-}" ] || die "--rollback needs the original module path"
	[ -f "$2" ] || die "rollback module missing: $2"
	log "rolling back to $2"
	rmmod ane && insmod "$2" || die "rollback failed"
	log "rolled back; loaded: $(modinfo -F filename ane)"
	exit 0
fi

KERNELDIR=${KERNELDIR:-/usr/src/linux-aurora}
[ -f "$KERNELDIR/Makefile" ] || die "kernel build tree missing: $KERNELDIR"
[ -f "$KERNELDIR/Module.symvers" ] || die "kernel build tree lacks Module.symvers"

# the source tree: an explicit $2, else the invoking user's checkout (sudo
# makes HOME=/root), else nothing - and the build happens in a private copy
# so root never leaves artifacts in the user's tree.
SRC=${2:-}
if [ -z "$SRC" ]; then
	for d in "$HOME/src/omarchy-ane" "/home/${SUDO_USER:-nobody}/src/omarchy-ane"; do
		[ -d "$d" ] && SRC=$d && break
	done
fi
[ -n "$SRC" ] && [ -d "$SRC" ] || die "no omarchy-ane source tree found (pass one as the first argument)"
[ -f "$SRC/tools/ane-session.c" ] || die "$SRC does not look like an omarchy-ane checkout"

ane_stats_path() { find /sys/devices/platform/soc -maxdepth 2 -name ane_stats 2>/dev/null | head -1; }

# preflight: engine idle, no live guard job, tree builds
JOBS=$(pgrep -fc 'idle-guard-ane-job|bin/fill-run' 2>/dev/null || true)
[ "${JOBS:-0}" = "0" ] || die "an idle-guard ANE job is live ($JOBS); run later"
REFS=$(lsmod | awk '$1=="ane"{print $3}')
[ "${REFS:-0}" = "0" ] || die "ane module in use (refcount $REFS)"

BUILD_TMP=$(mktemp -d /var/tmp/refresh-ane.XXXXXX)
if git -C "$SRC" rev-parse HEAD >/dev/null 2>&1; then
	SRC_REF=$(git -C "$SRC" rev-parse --short HEAD)
	git -C "$SRC" archive HEAD | tar -x -C "$BUILD_TMP"
else
	SRC_REF="dirty-tree"
	cp -a "$SRC/." "$BUILD_TMP/"
fi
log "building from $SRC ($SRC_REF) in $BUILD_TMP"
make KERNELDIR="$KERNELDIR" -C "$BUILD_TMP/ane" modules >/dev/null 2>&1 || { rm -rf "$BUILD_TMP"; die "build failed"; }
NEW="$BUILD_TMP/ane/ane.ko"
[ -f "$NEW" ] || { rm -rf "$BUILD_TMP"; die "build produced no module"; }
make -C "$BUILD_TMP" tools/ane-session >/dev/null 2>&1 || true
VM_NEW=$(modinfo -F vermagic "$NEW")
VM_RUN=$(uname -r)
case "$VM_NEW" in "$VM_RUN"*) ;; *) die "vermagic mismatch: $VM_NEW vs running $VM_RUN" ;; esac
log "build ok ($(stat -c %s "$NEW") bytes, vermagic matches)"

if [ "${1:-}" = "--verify-only" ]; then
	log "verify-only: preflight and build passed; nothing loaded"
	exit 0
fi

STATS_BEFORE=$(ane_stats_path)
[ -n "$STATS_BEFORE" ] || die "ane_stats not found"

log "swapping: rmmod $ORIG"
rmmod ane || die "rmmod failed (module busy?)"
if ! insmod "$NEW"; then
	log "insmod failed; rolling back to $ORIG"
	insmod "$ORIG" || die "ROLLBACK FAILED: the original module did not reload"
	die "new module refused to load; original restored"
fi
sleep 1
# a loaded module's modinfo resolves through /sys/module/<name>, which does
# not carry the insmod path, so compare srcversion against the built file's.
NEW_SRCV=$(modinfo -F srcversion "$NEW" 2>/dev/null || echo unknown)
LOAD_SRCV=$(cat /sys/module/ane/srcversion 2>/dev/null || echo unknown)
if [ "$LOAD_SRCV" != "$NEW_SRCV" ] || [ "$LOAD_SRCV" = "unknown" ]; then
	log "swap verify failed (built $NEW_SRCV, loaded $LOAD_SRCV)"
	"$0" --rollback "$ORIG" || die "swap did not take AND rollback failed - module may be in an unknown state"
	die "swap did not take; original module restored"
fi
log "loaded repo driver (srcversion $LOAD_SRCV)"

# sanity call takes the ANE lock and exercises a real submit: the add
# program (two 32K fp16 inputs, 48K out), zero payload from /dev/zero
SESS="$BUILD_TMP/tools/ane-session"
FIX="$BUILD_TMP/fixtures/h13-anec"
if [ -x "$SESS" ] && [ -f "$FIX/add/program-0.anec" ]; then
	log "sanity call (add program, one submit, 64 KiB zero payload)"
	if { printf 'LOADIDX a %s 0,1 0\nCALL a\n' "$FIX/add/program-0.anec"; head -c 65536 /dev/zero; printf 'QUIT\n'; } |
	     timeout 30 "$SESS" >/dev/null 2>&1; then
		log "sanity call ok; busy_ns now: $(awk '$1=="busy_ns"{print $2}' "$(ane_stats_path)")"
	else
		log "sanity call failed; rolling back"
		"$0" --rollback "$ORIG" || die "sanity call failed AND rollback failed - module may be in an unknown state"
		die "sanity call failed; original module restored"
	fi
else
	log "no sanity assets; loaded module verified by sysfs only"
fi

log "done. original module kept at $ORIG for --rollback"
rm -rf "$BUILD_TMP" 2>/dev/null &
