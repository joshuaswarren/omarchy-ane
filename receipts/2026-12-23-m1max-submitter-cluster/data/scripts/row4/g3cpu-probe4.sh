#!/usr/bin/env bash
# Row 4 of lab entry g3-ane-profile/20261223T1616Z-jw16-dcs-fabric-during-encoder: row 3 found the 20-member MLP
# chain fast under masks inside cpus 2-5 and slow under masks inside cpus 6-9. Is that the cluster itself, or another
# busy core in the same cluster? 12 legs of 200 passes under two-core masks, four of them with one spinning process
# of this row on a third core of the same cluster.
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter. The CPU masks are `taskset` on this row's own processes; the spinner is one python process of
# this row, at most 120 s, killed by the exit trap.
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
OUT=$W/row4-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
SAMPLER=
SPIN=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
sampler_start() { rm -f "$OUT/sampler.stop"; python3 "$W/g3cpu-sampler.py" "$1" "$OUT/sampler.stop" 0.001 & SAMPLER=$!; }
sampler_stop() { touch "$OUT/sampler.stop"; [ -n "$SAMPLER" ] && wait "$SAMPLER" 2>/dev/null; SAMPLER=; rm -f "$OUT/sampler.stop"; }

cpu_snap() { grep '^cpu[0-9]' /proc/stat | awk '{printf "%s:%s:%s ", $1, $2+$3+$4+$7+$8, $5+$6}'; }
spin_start() { taskset -c "$1" python3 "$W/g3mem-load.py" spin & SPIN=$!; }
spin_stop() { [ -n "$SPIN" ] && { kill "$SPIN" 2>/dev/null; wait "$SPIN" 2>/dev/null; }; SPIN=; }

leg() { # $1 key  $2 cpu list for taskset, or `default`  $3 sampler: 1 or 0  $4 cpu of a spinner, or `none`
  local key="$1" mask="$2" rc b0 j0 b1 j1 d
  [ "$4" != none ] && spin_start "$4"
  [ "$3" = 1 ] && sampler_start "$OUT/logs/$key.cpu"
  sleep 0.5
  cpu_snap > "$OUT/logs/$key.stat0"
  read -r b0 j0 <<< "$(stats_snap)"
  if [ "$mask" = default ]; then
    timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
      --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out" 2>&1
  else
    timeout 180 taskset -c "$mask" python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
      --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out" 2>&1
  fi
  rc=$?
  cpu_snap > "$OUT/logs/$key.stat1"
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  [ "$3" = 1 ] && sampler_stop
  spin_stop
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\t%s\tsampler=%s\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tspin=%s\tload=%s\n' \
    "$key" "$mask" "$3" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$4" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key mask=$mask spin=$4 sampler=$3 rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

finish() {
  local bad=NA
  [ -n "$SAMPLER" ] && sampler_stop
  spin_stop
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError' "$OUT/dmesg-delta.txt")
  fi
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session) leftover spinners: $(pgrep -fc '[g]3mem-load.py')"
  } > "$OUT/post-state.txt" 2>&1
  python3 "$W/g3cpu-summary4.py" "$OUT" > "$OUT/summary.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3CPU-ROW4-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- summary"; cat "$OUT/summary.txt"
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
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
pgrep -f '[g]3mem-load.py' > /dev/null && die "a load process of an earlier run is still alive"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "$SESS" "$MLP" "$W/row3-tools/tools/ane_run_lock.py" "$X" "$W/g3cpu-probe4.sh" "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3mem-load.py"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version) build-id $(od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id | tr -d ' \n' | tail -c 40)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") governor=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done
  echo "ANE_PIN_FAST=${ANE_PIN_FAST:-unset}"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

leg T45a 4,5 1 none || die "the first leg failed"
leg T89a 8,9 1 none
leg T23a 2,3 1 none
leg T67a 6,7 1 none
leg T45s3a 4,5 1 3
leg T89s7a 8,9 1 7
leg T89s7b 8,9 1 7
leg T45s3b 4,5 1 3
leg T67b 6,7 1 none
leg T23b 2,3 1 none
leg T89b 8,9 1 none
leg T45b 4,5 1 none
log "done"
