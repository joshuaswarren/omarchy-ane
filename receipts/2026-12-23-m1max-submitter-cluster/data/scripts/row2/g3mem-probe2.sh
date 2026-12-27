#!/usr/bin/env bash
# Second registered row of lab entry g3-ane-profile/20261223T1616Z-jw16-dcs-fabric-during-encoder: the same read-only
# p-state sampling, at about 1 ms, during 12 legs of the 20-member MLP chain (does the fabric p-state differ between
# the fast and the slow leg group?) and during one encoder run (dwell times of the 13/9 cycle).
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter.
#
# Runs as an idle-guard ANE ticket tagged holds-ane-lock: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
set -u
W=/home/joshuawarren/scratch/g3-mem
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
DBG=/sys/kernel/debug/apple-pmgr-misc-28e20c000.power-management
TL=/sys/kernel/debug/ane/ane_timeline
ANERUN=/home/joshuawarren/src/omarchy-ane/tools/ane-run
ANEC=/home/joshuawarren/.local/share/coreglass/whole-bundle/program-0.anec
SESS=/home/joshuawarren/src/omarchy-ane-g3d/tools/ane-session
MLP=$W/main-tools/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/row2-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
SAMPLER=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
mono() { python3 -c 'import time; print(time.monotonic_ns())'; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
sampler_start() { rm -f "$OUT/sampler.stop"; sudo -n python3 "$W/g3mem-sampler.py" "$DBG" "$DEV/perf_state" "$1" "$OUT/sampler.stop" "$2" & SAMPLER=$!; }
sampler_stop() { touch "$OUT/sampler.stop"; [ -n "$SAMPLER" ] && wait "$SAMPLER" 2>/dev/null; SAMPLER=; }

mlp_leg() { # $1 leg index
  local key="mlp_$1" rc b0 j0 b1 j1 d t0 t1
  sampler_start "$OUT/logs/$key.ps" 0.001
  sleep 1
  read -r b0 j0 <<< "$(stats_snap)"
  t0=$(mono)
  timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
    --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out" 2>&1
  rc=$?
  t1=$(mono)
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  sleep 0.5
  sampler_stop
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\tmlp\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tt0=%s\tt1=%s\tload=%s\n' \
    "$key" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$t0" "$t1" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

enc_arm() { # $1 arm name
  local key="$1" rc b0 j0 b1 j1 med d0 d1 t0 t1
  head -c 16777216 /dev/zero > "$OUT/in0.bin"; head -c 16777216 /dev/zero > "$OUT/in1.bin"
  sampler_start "$OUT/logs/$key.ps" 0.0005
  sleep 1
  read -r b0 j0 <<< "$(stats_snap)"
  t0=$(mono)
  timeout 240 "$ANERUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
    --tile-shift 9 --time --time-raw "$OUT/logs/$key.raw" --repeat 20 > "$OUT/logs/$key.out" 2>&1
  rc=$?
  t1=$(mono)
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  sleep 0.5
  sampler_stop
  d0=$(sha256sum "$OUT/out0.bin" 2>/dev/null | cut -c1-16); d1=$(sha256sum "$OUT/out1.bin" 2>/dev/null | cut -c1-16)
  med=$(grep -o 'median [0-9.]*' "$OUT/logs/$key.out" | head -1 | awk '{print $2}')
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  printf '%s\tenc\trc=%s\t%s-%s\tjobs=%s\tbusy_ns=%s\tmedian_ms=%s\tt0=%s\tt1=%s\tload=%s\n' \
    "$key" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" "$((b1 - b0))" "${med:-NA}" "$t0" "$t1" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "arm $key rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA} loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

finish() {
  local bad=NA
  [ -n "$SAMPLER" ] && sampler_stop
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError' "$OUT/dmesg-delta.txt")
  fi
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin" "$OUT/sampler.stop"
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "dcs_ps=$(sudo -n cat "$DBG/dcs_ps" 2>&1) fabric_ps=$(sudo -n cat "$DBG/fabric_ps" 2>&1)"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3mem-summary2.py" "$OUT" > "$OUT/summary.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3MEM-ROW2-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- summary"; cat "$OUT/summary.txt"
}

mkdir -p "$OUT/logs" "$OUT/outs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions (nothing is changed before these pass)
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$ANERUN" "$ANEC" "$SESS" "$MLP" "$W/main-tools/tools/ane_run_lock.py" "$X" "$W/g3mem-sampler.py" "$W/g3mem-summary2.py"; do [ -r "$f" ] || die "missing $f"; done
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
sudo -n test -r "$DBG/dcs_ps" && sudo -n test -r "$DBG/fabric_ps" && sudo -n test -r "$TL" || die "debugfs files missing"
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "$ANERUN" "$SESS" "$MLP" "$W/main-tools/tools/ane_run_lock.py" "$X" "$W/g3mem-probe2.sh" "$W/g3mem-sampler.py" "$W/g3mem-summary2.py"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "anec sha256 $(sha256sum "$ANEC" | cut -d' ' -f1) bytes $(stat -c %s "$ANEC")"
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  echo "governors: $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor | tr '\n' ' ')"
  echo "idle dcs_ps=$(sudo -n cat "$DBG/dcs_ps") fabric_ps=$(sudo -n cat "$DBG/fabric_ps")"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

mlp_leg 1 || die "the first MLP leg failed"
for i in 2 3 4 5 6; do mlp_leg "$i"; done
enc_arm encF
for i in 7 8 9 10 11 12; do mlp_leg "$i"; done
log "done"
