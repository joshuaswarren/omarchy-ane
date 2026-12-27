#!/usr/bin/env bash
# One registered row (lab entry a1-ane-sprint/20261223T1938Z-jw16-chain-list-segments): the 20-member MLP chain
# through tools/ane-session built from the branch (arm N: a chain longer than 16 members is posted as consecutive
# lists) against the same file built from origin/main b57b3a20 (arm O: such a chain runs as serial submits).
# Both binaries are cross-built on omp-studio-local with one compiler; nothing is built here.
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter.
#
# Runs as an idle-guard ANE ticket tagged holds-ane-lock: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
set -u
W=/home/joshuawarren/scratch/a1-chain
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
TL=/sys/kernel/debug/ane/ane_timeline
MLP=$W/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/run-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
INPUTS=("$W/O/ane-session" "$W/N/ane-session" "$MLP" "$W/tools/ane_run_lock.py" "$W/tools/ane_session_cpus.py" "$X"
        "$W/a1chain.sh" "$W/a1chain-verdict.py")

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }

leg() { # $1 key  $2 arm (N or O)  $3 blocks  $4 rounds
  local key="$1" arm="$2" blocks="$3" rounds="$4" rc b0 j0 b1 j1 d
  read -r b0 j0 <<< "$(stats_snap)"
  env -u ANE_PIN_FAST -u ANE_SESSION_CPUS -u ANE_SESSION_CHAIN_SERIAL timeout 180 python3 "$MLP" "$W/$arm/ane-session" \
    "$PACKS" "$X" --blocks "$blocks" --rounds "$rounds" --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" \
    > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" 2>/dev/null | gzip > "$OUT/logs/$key.timeline.gz"
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -d' ' -f1)
  printf '%s\t%s\tblocks=%s\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tload=%s\n' \
    "$key" "$arm" "$blocks" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key arm=$arm blocks=$blocks rc=$rc digest=${d:0:16} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

finish() {
  local bad=NA
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError' "$OUT/dmesg-delta.txt")
  fi
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session)"
    echo "bad dmesg lines: $bad"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/a1chain-verdict.py" "$OUT" > "$OUT/verdict.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -maxdepth 2 -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "A1CHAIN-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- verdict"; cat "$OUT/verdict.txt"
}

mkdir -p "$OUT/logs" "$OUT/outs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "${INPUTS[@]}"; do [ -r "$f" ] || die "missing $f"; done
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
grep -q 'apple,t6001' /proc/device-tree/compatible || die "the device tree does not name apple,t6001"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "${INPUTS[@]}"; do echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"; done
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  echo "boot_id $(cat /proc/sys/kernel/random/boot_id)"
  echo "busiest processes: $(ps -eo psr,pcpu,rss,comm --sort=-pcpu | sed -n 2,7p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

i=0
for arm in N O O N N O O N N O O N N O O N N O O N; do
  i=$((i + 1))
  leg "$(printf '%02d' "$i")$arm" "$arm" 1 200
done
for arm in N O O N; do
  i=$((i + 1))
  leg "$(printf '%02d' "$i")${arm}8" "$arm" 8 40
done
log "done"
