#!/usr/bin/env bash
# One registered row (lab entry g3-ane-profile/20261223T1652Z-jw16-first-fast-cluster-pin, second row): the mask A/B
# found the 20-member MLP chain slow under a 4,5 mask when two memory-copy processes of the row ran on cpus 2 and 3.
# Is that memory traffic in the SAME P cluster, or memory traffic anywhere? Legs of 200 passes under two-core masks
# with memory-copy processes of this row in the same cluster, in the other cluster, at half dose, and with none.
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter. CPU masks are this row's own processes'; the memory-copy processes are this row's, at most
# 120 s each, stopped by the exit trap.
#
# Runs as an idle-guard ANE ticket tagged holds-ane-lock: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
set -u
W=/home/joshuawarren/scratch/g3-mem
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
TL=/sys/kernel/debug/ane/ane_timeline
SESS=/home/joshuawarren/src/omarchy-ane-g3d/tools/ane-session
MLP=$W/row3-tools/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/neigh-$(date -u +%Y%m%dT%H%M%SZ)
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

leg() { # $1 key  $2 cpu list for taskset  $3 cpus of the memory-copy processes, comma separated, or `none`
  local key="$1" mask="$2" loads="$3" rc b0 j0 b1 j1 d c alive=0 p
  LOADPIDS=
  if [ "$loads" != none ]; then
    for c in ${loads//,/ }; do taskset -c "$c" python3 "$W/g3mem-load.py" mem & LOADPIDS="$LOADPIDS $!"; done
    sleep 1.5
  fi
  sampler_start "$OUT/logs/$key.cpu"
  sleep 0.5
  cpu_snap > "$OUT/logs/$key.stat0"
  read -r b0 j0 <<< "$(stats_snap)"
  env -u ANE_PIN_FAST timeout 180 taskset -c "$mask" python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
    --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  cpu_snap > "$OUT/logs/$key.stat1"
  for p in $LOADPIDS; do kill -0 "$p" 2>/dev/null && alive=$((alive + 1)); done
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  sampler_stop
  load_stop
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\t%s\tsampler=1\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tspin=mem:%s\tloads_alive=%s\tload=%s\n' \
    "$key" "$mask" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$loads" "$alive" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key mask=$mask mem=$loads (alive at end: $alive) rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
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
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session) leftover load processes: $(pgrep -fc '[g]3mem-load.py')"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3cpu-summary4.py" "$OUT" > "$OUT/summary.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3NEIGH-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- summary"; cut -f1-3,8-15 "$OUT/summary.txt"
}

mkdir -p "$OUT/logs" "$OUT/outs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$SESS" "$MLP" "$W/row3-tools/tools/ane_run_lock.py" "$X" "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3mem-load.py"; do [ -r "$f" ] || die "missing $f"; done
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy6/related_cpus)" = "6 7 8 9" ] || die "policy6 is not cpus 6-9"
[ "$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)" -ge 8 ] || die "less than 8 GiB available"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
pgrep -f '[g]3mem-load.py' > /dev/null && die "a load process of an earlier run is still alive"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "$SESS" "$MLP" "$W/row3-tools/tools/ane_run_lock.py" "$X" "$W/g3neigh.sh" "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3mem-load.py"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") governor=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") hw=$(sudo -n cat "$p/cpuinfo_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done
  echo "busiest processes: $(ps -eo psr,pcpu,rss,comm --sort=-pcpu | sed -n 2,7p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

leg 01-c45-none      4,5 none || die "the first leg failed"
leg 02-c45-mem23     4,5 2,3
leg 03-c45-mem67     4,5 6,7
leg 04-c45-mem2      4,5 2
leg 05-c89-none      8,9 none
leg 06-c89-mem23     8,9 2,3
leg 07-c89-mem67     8,9 6,7
leg 08-c89-mem67     8,9 6,7
leg 09-c89-mem23     8,9 2,3
leg 10-c89-none      8,9 none
leg 11-c45-mem2      4,5 2
leg 12-c45-mem67     4,5 6,7
leg 13-c45-mem23     4,5 2,3
leg 14-c45-none      4,5 none
log "done"
