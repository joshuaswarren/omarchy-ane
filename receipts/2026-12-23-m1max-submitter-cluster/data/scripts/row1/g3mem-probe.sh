#!/usr/bin/env bash
# One registered run (lab entry g3-ane-profile/20261223T1616Z-jw16-dcs-fabric-during-encoder): read the DRAM
# controller (DCS) and fabric p-state registers through the kernel's own debugfs files while the Parakeet whole
# encoder runs at ANE clock level 5, and check whether CPU or memory activity beside the encoder moves them or the
# encoder time.
#
# What this row changes on the host: the driver's own `dvfs_level` parameter (5 -> 0 -> 5 for one arm; restored and
# checked by the exit trap) and up to two user processes of CPU or memory load, killed by the exit trap. It loads no
# module, writes no register and no file outside its run directory.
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
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/run-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
LOADPIDS=
SAMPLER=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
mono() { python3 -c 'import time; print(time.monotonic_ns())'; }
set_param() { echo "$2" | sudo -n tee "$PARM/$1" > /dev/null && [ "$(cat "$PARM/$1")" = "$2" ]; }
wait_suspended() { local i; for i in $(seq 1 40); do [ "$(cat "$DEV/power/runtime_status")" = suspended ] && return 0; sleep 0.25; done; return 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }

load_start() { # $1 kind: none | spinP | spinE | mem
  LOADPIDS=
  case "$1" in
    none) ;;
    spinP) taskset -c 2 python3 "$W/g3mem-load.py" spin & LOADPIDS=$! ;;
    spinE) taskset -c 0 python3 "$W/g3mem-load.py" spin & LOADPIDS=$! ;;
    mem)   taskset -c 6 python3 "$W/g3mem-load.py" mem & LOADPIDS=$!
           taskset -c 7 python3 "$W/g3mem-load.py" mem & LOADPIDS="$LOADPIDS $!" ;;
    *) die "unknown load $1" ;;
  esac
}
load_stop() { local p; for p in $LOADPIDS; do kill "$p" 2>/dev/null; done; for p in $LOADPIDS; do wait "$p" 2>/dev/null; done; LOADPIDS=; }
sampler_start() { rm -f "$OUT/sampler.stop"; sudo -n python3 "$W/g3mem-sampler.py" "$DBG" "$DEV/perf_state" "$1" "$OUT/sampler.stop" & SAMPLER=$!; }
sampler_stop() { touch "$OUT/sampler.stop"; [ -n "$SAMPLER" ] && wait "$SAMPLER" 2>/dev/null; SAMPLER=; }

arm() { # $1 arm name  $2 load kind  $3 expected level word in perf_state
  local key="$1" rc b0 j0 b1 j1 med d0 d1 t0 t1 p alive=0
  head -c 16777216 /dev/zero > "$OUT/in0.bin"; head -c 16777216 /dev/zero > "$OUT/in1.bin"
  load_start "$2"
  sampler_start "$OUT/logs/$key.ps"
  sleep 2
  read -r b0 j0 <<< "$(stats_snap)"
  t0=$(mono)
  timeout 240 "$ANERUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
    --tile-shift 9 --time --time-raw "$OUT/logs/$key.raw" --repeat 20 > "$OUT/logs/$key.out" 2>&1
  rc=$?
  t1=$(mono)
  for p in $LOADPIDS; do kill -0 "$p" 2>/dev/null && alive=$((alive + 1)); done
  read -r b1 j1 <<< "$(stats_snap)"
  sleep 1
  sampler_stop
  load_stop
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  cat "$DEV/ane_stats" > "$OUT/logs/$key.stats" 2>/dev/null
  d0=$(sha256sum "$OUT/out0.bin" 2>/dev/null | cut -c1-16); d1=$(sha256sum "$OUT/out1.bin" 2>/dev/null | cut -c1-16)
  med=$(grep -o 'median [0-9.]*' "$OUT/logs/$key.out" | head -1 | awk '{print $2}')
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  printf '%s\t%s\trc=%s\t%s-%s\tjobs=%s\tbusy_ns=%s\tmedian_ms=%s\tt0=%s\tt1=%s\tload_alive_at_end=%s\tload=%s\n' \
    "$key" "$2" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" "$((b1 - b0))" "${med:-NA}" "$t0" "$t1" "$alive" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "arm $key load=$2 (alive at end: $alive) rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA} loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

finish() {
  local bad=NA
  [ -n "$SAMPLER" ] && sampler_stop
  load_stop
  if [ "$(cat "$PARM/dvfs_level" 2>/dev/null)" != 5 ]; then
    wait_suspended || log "finish: device not suspended after 10 s"
    set_param dvfs_level 5 || log "finish: could not restore dvfs_level=5"
  fi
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
    echo "governors: $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor | tr '\n' ' ')"
    echo "leftover load processes: $(pgrep -fc '[g]3mem-load.py')"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3mem-summary.py" "$OUT" > "$OUT/summary.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3MEM-PROBE-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- results.tsv"; cat "$RES" 2>/dev/null
  echo "---- summary"; cat "$OUT/summary.txt"
}

mkdir -p "$OUT/logs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions (nothing is changed before these pass)
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$ANERUN" "$ANEC" "$W/g3mem-load.py" "$W/g3mem-sampler.py" "$W/g3mem-summary.py"; do [ -r "$f" ] || die "missing $f"; done
sudo -n test -r "$DBG/dcs_ps" && sudo -n test -r "$DBG/fabric_ps" && sudo -n test -r "$TL" || die "debugfs files missing"
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
[ "$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)" -ge 8 ] || die "less than 8 GiB available"
pgrep -f '[g]3mem-load.py' > /dev/null && die "a load process of an earlier run is still alive"

N0=$(sudo -n dmesg | wc -l)
{
  echo "ane-run $ANERUN sha256 $(sha256sum "$ANERUN" | cut -d' ' -f1)"
  echo "anec sha256 $(sha256sum "$ANEC" | cut -d' ' -f1) bytes $(stat -c %s "$ANEC")"
  for f in g3mem-probe.sh g3mem-load.py g3mem-sampler.py g3mem-summary.py; do echo "$f sha256 $(sha256sum "$W/$f" | cut -d' ' -f1)"; done
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  echo "governors: $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor | tr '\n' ' ')"
  echo "idle dcs_ps=$(sudo -n cat "$DBG/dcs_ps") fabric_ps=$(sudo -n cat "$DBG/fabric_ps")"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

arm L5a none || die "the control arm failed"
arm spinP spinP
arm mem mem
arm L5b none
arm spinE spinE
wait_suspended || die "device not suspended before the level change"
set_param dvfs_level 0 || die "could not set dvfs_level=0"
arm L0 none
wait_suspended || die "device not suspended before the level restore"
set_param dvfs_level 5 || die "could not restore dvfs_level=5"
arm L5c none
log "done"
