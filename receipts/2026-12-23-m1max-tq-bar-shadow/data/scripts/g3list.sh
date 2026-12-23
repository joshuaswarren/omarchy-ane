#!/usr/bin/env bash
# One registered row (lab entry g3-ane-profile/20261223T1935Z-jw16-chain-list-20): the 20-member MLP chain through
# ane-session built from omarchy-ane origin/main b57b3a20 (arm S: the session's list path stops at 16 members, so the
# chain is 20 SUBMIT ioctls) against ane-session built from g3/session-list-cap 1385ec62 (arm L: one SUBMIT_BATCH of
# 20), and the patched binary with ANE_SESSION_CHAIN_SERIAL=1 (arm C, control: must look like S). Block A (16 legs)
# and block C (4 legs) run with ANE_SESSION_CPUS=2-5 in every arm, block B (8 legs) with the variable unset.
#
# What this row changes on the host: nothing but files in its run directory and the two build trees under
# /home/joshuawarren/scratch/g3-list. It loads no module, writes no register and no parameter. The two builds are
# userspace only (make -C tools ane-session).
#
# Runs as an idle-guard ANE ticket tagged holds-ane-lock: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
set -u
W=/home/joshuawarren/scratch/g3-list
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
TL=/sys/kernel/debug/ane/ane_timeline
BASE=$W/base
PATCH=$W/patch
MLP=$BASE/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
ROUNDS=200
OUT=$W/list-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
mono_ns() { python3 -c 'import time; print(time.monotonic_ns())'; }

leg() { # $1 key  $2 arm (S, L or C)  $3 block (A, B or C)  $4 ANE_SESSION_CPUS value, or `unset`
  local key="$1" arm="$2" block="$3" cpus="$4" sess rc b0 j0 b1 j1 d t0
  local -a envs=(-u ANE_PIN_FAST)
  case "$arm" in
    S) sess=$BASE/tools/ane-session ;;
    L|C) sess=$PATCH/tools/ane-session ;;
    *) die "arm $arm" ;;
  esac
  if [ "$cpus" = unset ]; then envs+=(-u ANE_SESSION_CPUS); else envs+=("ANE_SESSION_CPUS=$cpus"); fi
  if [ "$arm" = C ]; then envs+=(ANE_SESSION_CHAIN_SERIAL=1); else envs+=(-u ANE_SESSION_CHAIN_SERIAL); fi
  read -r b0 j0 <<< "$(stats_snap)"
  t0=$(mono_ns)
  env "${envs[@]}" timeout 180 python3 "$MLP" "$sess" "$PACKS" "$X" \
    --blocks 1 --rounds "$ROUNDS" --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\t%s\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tt0_ns=%s\tblock=%s\tcpus=%s\tload=%s\n' \
    "$key" "$arm" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$t0" "$block" "$cpus" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key arm=$arm block=$block ANE_SESSION_CPUS=$cpus rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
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
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3list-verdict.py" "$OUT" > "$OUT/verdict.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3LIST-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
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
for f in "$BASE/tools/ane-session.c" "$PATCH/tools/ane-session.c" "$MLP" "$BASE/tools/ane_run_lock.py" \
         "$BASE/tools/ane_session_cpus.py" "$X" "$W/g3list-verdict.py"; do [ -r "$f" ] || die "missing $f"; done
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
# The two trees differ in exactly the four files of the commit.
diff -rq "$BASE" "$PATCH" > "$OUT/tree-diff.txt" 2>&1
[ "$(grep -c '^Files ' "$OUT/tree-diff.txt")" = 4 ] && [ "$(grep -vc '^Files ' "$OUT/tree-diff.txt")" = 0 ] || die "the two source trees do not differ in exactly four files: $(tr '\n' ';' < "$OUT/tree-diff.txt" | cut -c1-300)"

# ---- the two userspace builds, same compiler and flags
for t in "$BASE" "$PATCH"; do
  ( cd "$t/tools" && nice -n 5 make ane-session ) > "$OUT/build-$(basename "$t").log" 2>&1 || die "build failed in $t: $(tail -3 "$OUT/build-$(basename "$t").log" | tr '\n' ' ' | cut -c1-300)"
  [ -x "$t/tools/ane-session" ] || die "no ane-session in $t"
done
log "built: base $(sha256sum "$BASE/tools/ane-session" | cut -c1-16) patch $(sha256sum "$PATCH/tools/ane-session" | cut -c1-16)"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "$BASE/tools/ane-session" "$PATCH/tools/ane-session" "$BASE/tools/ane-session.c" "$PATCH/tools/ane-session.c" \
           "$BASE/libane/ane.c" "$PATCH/libane/ane.c" "$MLP" "$X" "$W/g3list.sh" "$W/g3list-verdict.py"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "cc: $(cc --version | head -1)"
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") governor=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq")"; done
  echo "busiest processes: $(ps -eo psr,pcpu,rss,comm --sort=-pcpu | sed -n 2,7p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
i=0
run_block() { # $1 block  $2 ANE_SESSION_CPUS value  $3.. arms
  local block="$1" cpus="$2" arm; shift 2
  for arm in "$@"; do
    i=$((i + 1))
    leg "$(printf '%02d' "$i")$arm" "$arm" "$block" "$cpus" || log "leg $i arm $arm returned nonzero"
  done
}
run_block A 2-5 S L L S S L L S S L L S S L L S
run_block B unset S L L S S L L S
run_block C 2-5 C L L C
log "done"
