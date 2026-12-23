#!/usr/bin/env bash
# One registered row (lab entry g3-ane-profile/20261223T1652Z-jw16-first-fast-cluster-pin, third row): the branch's
# session_mlp.py (omarchy-ane g3/m1max-submitter-cluster) with ANE_SESSION_CPUS=2-5 against the same script with the
# variable unset, on the 20-member MLP chain; one leg with ANE_SESSION_CPUS=6-9; one launch with a CPU that does not
# exist, which must stop before any job.
#
# What this row changes on the host: nothing but files in its run directory. It loads no module, writes no register
# and no parameter. The CPU mask is on this row's own session processes.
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
MLP=$W/knob-tools/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
WANT_VERSION=0.5.15.be0e5dc
OUT=$W/knob-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
N0=
SAMPLER=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
cpu_snap() { grep '^cpu[0-9]' /proc/stat | awk '{printf "%s:%s:%s ", $1, $2+$3+$4+$7+$8, $5+$6}'; }
sampler_start() { rm -f "$OUT/sampler.stop"; python3 "$W/g3cpu-sampler.py" "$1" "$OUT/sampler.stop" 0.001 & SAMPLER=$!; }
sampler_stop() { touch "$OUT/sampler.stop"; [ -n "$SAMPLER" ] && wait "$SAMPLER" 2>/dev/null; SAMPLER=; rm -f "$OUT/sampler.stop"; }

leg() { # $1 key  $2 arm label  $3 value of ANE_SESSION_CPUS, or `unset`
  local key="$1" arm="$2" val="$3" rc b0 j0 b1 j1 d
  sampler_start "$OUT/logs/$key.cpu"
  sleep 0.5
  cpu_snap > "$OUT/logs/$key.stat0"
  read -r b0 j0 <<< "$(stats_snap)"
  if [ "$val" = unset ]; then
    env -u ANE_PIN_FAST -u ANE_SESSION_CPUS timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
      --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1
  else
    env -u ANE_PIN_FAST ANE_SESSION_CPUS="$val" timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 200 \
      --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1
  fi
  rc=$?
  cpu_snap > "$OUT/logs/$key.stat1"
  read -r b1 j1 <<< "$(stats_snap)"
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  sampler_stop
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf '%s\t%s\tsampler=1\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tspin=cpus:%s\tload=%s\n' \
    "$key" "$arm" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$val" "$(cut -d' ' -f1-3 /proc/loadavg)" >> "$RES"
  log "leg $key arm=$arm ANE_SESSION_CPUS=$val rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) loadavg: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

finish() {
  local bad=NA
  [ -n "$SAMPLER" ] && sampler_stop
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
  python3 "$W/g3cpu-summary4.py" "$OUT" > "$OUT/summary.txt" 2>&1
  python3 "$W/g3knob-verdict.py" "$OUT" > "$OUT/verdict.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3KNOB-DONE out=$OUT bad_lines=$bad rows_rc0=$(grep -c 'rc=0' "$RES" 2>/dev/null)"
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
for f in "$SESS" "$MLP" "$W/knob-tools/tools/ane_run_lock.py" "$W/knob-tools/tools/ane_session_cpus.py" "$X" \
         "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3knob-verdict.py"; do [ -r "$f" ] || die "missing $f"; done
for d in mm_gate mm_up silu_mul mm_down; do [ -d "$PACKS/$d" ] || die "missing pack $PACKS/$d"; done
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy6/related_cpus)" = "6 7 8 9" ] || die "policy6 is not cpus 6-9"
[ "$(cat /sys/devices/system/cpu/online)" = "0-9" ] || die "online cpus are $(cat /sys/devices/system/cpu/online)"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"

N0=$(sudo -n dmesg | wc -l)
{
  for f in "$SESS" "$MLP" "$W/knob-tools/tools/ane_run_lock.py" "$W/knob-tools/tools/ane_session_cpus.py" "$X" "$W/g3knob.sh" \
           "$W/g3cpu-sampler.py" "$W/g3cpu-summary4.py" "$W/g3knob-verdict.py"; do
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

# ---- a CPU that does not exist: the launch must stop before any job
read -r NB0 NJ0 <<< "$(stats_snap)"
env -u ANE_PIN_FAST ANE_SESSION_CPUS=2,11 timeout 60 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 2 \
  --save-out "$OUT/outs/neg.bin" --stamps "$OUT/logs/neg.json" > "$OUT/logs/neg.out.txt" 2>&1
NRC=$?
read -r NB1 NJ1 <<< "$(stats_snap)"
printf 'neg\trc=%s\tjobs=%s\tmessage=%s\n' "$NRC" "$((NJ1 - NJ0))" "$(grep -c "ANE_SESSION_CPUS: CPUs \[11\] are outside" "$OUT/logs/neg.out.txt")" > "$OUT/negative.tsv"
log "negative control ANE_SESSION_CPUS=2,11: rc=$NRC jobs=$((NJ1 - NJ0)) $(tail -1 "$OUT/logs/neg.out.txt" | cut -c1-160)"

i=0
for arm in N O O N N O O N; do
  i=$((i + 1))
  if [ "$arm" = N ]; then leg "$(printf '%02d' "$i")N" N 2-5; else leg "$(printf '%02d' "$i")O" O unset; fi
done
leg 09F F 6-9
log "done"
