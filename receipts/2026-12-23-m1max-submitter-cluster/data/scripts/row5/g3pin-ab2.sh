#!/usr/bin/env bash
# One registered row (lab entry g3-ane-profile/20261223T1652Z-jw16-first-fast-cluster-pin, protocol change of
# 17:35Z): the 20-member MLP chain with this morning's ane-session started through a wrapper that confines the
# session, and only the session, to cpus 2-5 (N: the mask the branch applies by default on this chip) against the
# same binary started plainly (O: its own pin, cpus 2-9). Then two legs with memory traffic of this row on cpus 2
# and 3 beside a 4,5 mask, and the Parakeet encoder through ane-run plainly and under the 2-5 mask.
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter. CPU masks are this row's own processes'; the two memory-copy processes are this row's, at most
# 120 s, killed by the exit trap.
#
# Runs as an idle-guard ANE ticket tagged holds-ane-lock: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
set -u
W=/home/joshuawarren/scratch/g3-mem
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
TL=/sys/kernel/debug/ane/ane_timeline
NEW_SESS=$W/ane-session-cpus2-5.sh
OLD_SESS=/home/joshuawarren/src/omarchy-ane-g3d/tools/ane-session
OLD_RUN=/home/joshuawarren/src/omarchy-ane/tools/ane-run
ANEC=/home/joshuawarren/.local/share/coreglass/whole-bundle/program-0.anec
MLP=$W/row3-tools/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/pinab2-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
SAMPLER=
LOADPIDS=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
cpu_snap() { grep '^cpu[0-9]' /proc/stat | awk '{printf "%s:%s:%s ", $1, $2+$3+$4+$7+$8, $5+$6}'; }
sampler_start() { rm -f "$OUT/sampler.stop"; python3 "$W/g3cpu-sampler.py" "$1" "$OUT/sampler.stop" 0.001 & SAMPLER=$!; }
sampler_stop() { touch "$OUT/sampler.stop"; [ -n "$SAMPLER" ] && wait "$SAMPLER" 2>/dev/null; SAMPLER=; rm -f "$OUT/sampler.stop"; }
load_stop() { local p; for p in $LOADPIDS; do kill "$p" 2>/dev/null; done; for p in $LOADPIDS; do wait "$p" 2>/dev/null; done; LOADPIDS=; }

leg() { # $1 key  $2 arm: N | A | O | M
  local key="$1" arm="$2" rc b0 j0 b1 j1 d
  if [ "$arm" = M ]; then
    taskset -c 2 python3 "$W/g3mem-load.py" mem & LOADPIDS=$!
    taskset -c 3 python3 "$W/g3mem-load.py" mem & LOADPIDS="$LOADPIDS $!"
    sleep 1.5
  fi
  sampler_start "$OUT/logs/$key.cpu"
  sleep 0.5
  cpu_snap > "$OUT/logs/$key.stat0"
  read -r b0 j0 <<< "$(stats_snap)"
  case "$arm" in
    N) env -u ANE_PIN_FAST timeout 180 python3 "$MLP" "$NEW_SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
         --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1 ;;
    O) env -u ANE_PIN_FAST timeout 180 python3 "$MLP" "$OLD_SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
         --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1 ;;
    M) env -u ANE_PIN_FAST timeout 180 taskset -c 4,5 python3 "$MLP" "$OLD_SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
         --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1 ;;
    *) die "unknown arm $arm" ;;
  esac
  rc=$?
  cpu_snap > "$OUT/logs/$key.stat1"
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  sampler_stop
  load_stop
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\t%s\tsampler=1\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tspin=none\tload=%s\n' \
    "$key" "$arm" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key arm=$arm rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

enc() { # $1 key  $2 cpu list for taskset, or `default`
  local key="$1" rc b0 j0 b1 j1 med d0 d1 pre=""
  [ "$2" != default ] && pre="taskset -c $2"
  head -c 16777216 /dev/zero > "$OUT/in0.bin"; head -c 16777216 /dev/zero > "$OUT/in1.bin"
  read -r b0 j0 <<< "$(stats_snap)"
  env -u ANE_PIN_FAST timeout 240 $pre "$OLD_RUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
    --tile-shift 9 --time --time-raw "$OUT/logs/$key.raw" --repeat 20 > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  read -r b1 j1 <<< "$(stats_snap)"
  d0=$(sha256sum "$OUT/out0.bin" 2>/dev/null | cut -c1-16); d1=$(sha256sum "$OUT/out1.bin" 2>/dev/null | cut -c1-16)
  med=$(grep -o 'median [0-9.]*' "$OUT/logs/$key.out.txt" | head -1 | awk '{print $2}')
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  printf '%s\trc=%s\t%s-%s\tjobs=%s\tbusy_ns=%s\tmedian_ms=%s\n' "$key" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" "$((b1 - b0))" "${med:-NA}" >> "$OUT/encoder.tsv"
  log "encoder $key rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA}"
  return "$rc"
}

finish() {
  local bad=NA
  [ -n "$SAMPLER" ] && sampler_stop
  load_stop
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError' "$OUT/dmesg-delta.txt")
  fi
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session) leftover load processes: $(pgrep -fc '[g]3mem-load.py')"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3cpu-summary4.py" "$OUT" > "$OUT/summary.txt" 2>&1
  python3 "$W/g3pin-verdict2.py" "$OUT" > "$OUT/verdict.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3PIN-AB2-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- encoder"; cat "$OUT/encoder.tsv" 2>/dev/null
  echo "---- verdict"; cat "$OUT/verdict.txt"
}

mkdir -p "$OUT/logs" "$OUT/outs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$NEW_SESS" "$OLD_SESS" "$OLD_RUN" "$ANEC" "$MLP" "$W/row3-tools/tools/ane_run_lock.py" "$X" \
         "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3pin-verdict2.py" "$W/g3mem-load.py"; do [ -r "$f" ] || die "missing $f"; done
[ -x "$NEW_SESS" ] || die "the wrapper is not executable"
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
tr '\0' '\n' < /proc/device-tree/compatible | grep -qx 'apple,t6001' || die "the device tree does not name apple,t6001"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy6/related_cpus)" = "6 7 8 9" ] || die "policy6 is not cpus 6-9"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
pgrep -f '[g]3mem-load.py' > /dev/null && die "a load process of an earlier run is still alive"

N0=$(sudo -n dmesg | wc -l)
{
  echo "wrapper: $(tr '\n' ';' < "$NEW_SESS")"
  for f in "$NEW_SESS" "$OLD_SESS" "$OLD_RUN" "$MLP" "$W/row3-tools/tools/ane_run_lock.py" "$X" "$W/g3pin-ab2.sh" \
           "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3pin-verdict2.py" "$W/g3mem-load.py"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "anec sha256 $(sha256sum "$ANEC" | cut -d' ' -f1) bytes $(stat -c %s "$ANEC")"
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") governor=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") hw=$(sudo -n cat "$p/cpuinfo_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done
  echo "device tree compatible: $(tr '\0' ' ' < /proc/device-tree/compatible)"
  echo "busiest processes: $(ps -eo psr,pcpu,comm --sort=-pcpu | sed -n 2,6p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

i=0
for arm in N O O N N O O N N O O N N O O N N O O N; do
  i=$((i + 1))
  leg "$(printf '%02d' "$i")$arm" "$arm" || { [ "$i" = 1 ] && die "the first leg failed"; }
done
leg 21M M
leg 22M M
enc enc_default default
enc enc_cpus2-5 2-5
log "done"
