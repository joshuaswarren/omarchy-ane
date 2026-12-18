#!/bin/bash
# Three dual-engine host-versus-device profiles on one M6 boot (the merged profile-dual.py, unchanged, same arguments as the
# earlier profile receipt), with what the boot is recorded next to them: the loaded module by build-id, its pinned parameters, the
# kernel command line words that matter, whether amdgpu is loaded and bound, and both cpufreq policies before and after each run.
# Nothing is loaded, unloaded or written to a module parameter, and nothing of amdgpu or the RX 7600 is opened: the module list and
# the pci driver link are read, nothing else of them. The kernel log is marked before the first run and checked after the last;
# a failure line fails the row.
#   usage: EXPECT_BUILD_ID=<40 hex> ROOT=<out> TOOLS=<dir with ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py>
#          SPEC=<spec32.json> PROFILE=<profile-dual.py> KLOG=<klog_delta.py> run-fresh-boot.sh
set -u
EXPECT_BUILD_ID=${EXPECT_BUILD_ID:?build-id of the module the row is pinned to}
ROOT=${ROOT:?output dir}
TOOLS=${TOOLS:?dir with the ane python modules}
SPEC=${SPEC:?spec32.json}
PROFILE=${PROFILE:?profile-dual.py}
KLOG=${KLOG:?klog_delta.py}
SUDO=${SUDO-sudo -n}
NOTES=${NOTES:-/sys/module/ane_h18/notes/.note.gnu.build-id}
PARAMDIR=${PARAMDIR:-/sys/module/ane_h18/parameters}
PROC_MODULES=${PROC_MODULES:-/proc/modules}
CMDLINE=${CMDLINE:-/proc/cmdline}
CPUFREQ=${CPUFREQ:-/sys/devices/system/cpu/cpufreq}
DRIVER_LINK=${DRIVER_LINK:-/sys/bus/pci/devices/0002:05:00.0/driver}
PROBE_ARGS=${PROBE_ARGS---spec $SPEC --n 16 --blocks 40}   # the matched profile's arguments; another probe in the same wrapper replaces them
RUNS=${RUNS:-3}
IDLE_S=${IDLE_S:-5}
BOOT=${BOOT:-$(cut -c1-8 /proc/sys/kernel/random/boot_id)}
OUT=$ROOT/fresh-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
log() { echo "$*" | tee -a "$OUT/steps.txt"; }
freqs() { for p in "$CPUFREQ"/policy*; do echo "$(basename "$p") $(cat "$p/scaling_cur_freq" 2>/dev/null)"; done; }
LOADED_ID=$(od -An -tx1 -v "$NOTES" 2>/dev/null | tr -d ' \n' | tail -c 40)
{
  echo "kernel $(uname -r)"; echo "boot $BOOT"
  echo "loaded build-id: $LOADED_ID"; echo "pinned build-id: $EXPECT_BUILD_ID"
  grep -E '^(ane_h18|ane) ' "$PROC_MODULES"
  grep '^amdgpu ' "$PROC_MODULES" || echo "amdgpu: not loaded"
  echo "rx7600 pci driver: $(basename "$(readlink "$DRIVER_LINK" 2>/dev/null)" 2>/dev/null)"
  for k in pmc_floor call_spin_us engine_mask; do echo "$k=$(cat "$PARAMDIR/$k" 2>/dev/null)"; done
  echo "cmdline words: $(tr ' ' '\n' < "$CMDLINE" | grep -E 'amdgpu|blacklist|slub|panic' | tr '\n' ' ')"
  freqs | sed 's/^/start /'
} > "$OUT/module-identity.txt"
[ "$LOADED_ID" = "$EXPECT_BUILD_ID" ] || { log "ABORT: the loaded module is not the pinned build ($LOADED_ID)"; exit 1; }
TOKEN=$($SUDO python3 "$KLOG" mark) || { log "ABORT: kernel log not markable"; exit 1; }
log "start $(date -u +%H:%M:%SZ) boot $BOOT"
rc=0
for i in $(seq 1 "$RUNS"); do
  d=$OUT/run$i
  mkdir -p "$d"
  freqs > "$d/cpufreq-before.txt"
  # shellcheck disable=SC2086  # PROBE_ARGS is a word list on purpose
  $SUDO env PYTHONPATH="$TOOLS" python3 "$PROFILE" $PROBE_ARGS --out "$d/result.json" > "$d/profile.log" 2>&1
  prc=$?
  freqs > "$d/cpufreq-after.txt"
  log "run $i $(date -u +%H:%M:%SZ) profile rc=$prc"
  if [ "$prc" != 0 ]; then rc=$prc; break; fi
  [ "$i" = "$RUNS" ] || sleep "$IDLE_S"
done
$SUDO python3 "$KLOG" delta "$TOKEN" > "$OUT/klog-delta.txt"
if $SUDO python3 "$KLOG" bad "$TOKEN" > "$OUT/klog-bad.txt"; then log "kernel log: no failure lines"; else log "kernel log: FAILURE LINES"; [ "$rc" != 0 ] || rc=1; fi
log "kernel log lines added: $(wc -l < "$OUT/klog-delta.txt")"
log "done rc=$rc"
exit "$rc"
