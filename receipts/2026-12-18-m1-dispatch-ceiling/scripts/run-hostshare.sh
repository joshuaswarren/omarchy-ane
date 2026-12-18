#!/bin/bash
# Host share of a repeated one-program ANE loop on an M1-family chip: what a list submit could remove per call.
# ROUNDS rounds; each round runs both H13 fixtures (add, matvec), in alternating order, RUNS runs of HOPS calls each,
# pinned to the first CPU of the fastest cpufreq cluster (the default-on pin's choice, so the efficiency cores do not
# inflate the host cost). The first call of the first round also asks the driver for a 2-call batched exec and a fenced
# exec (ABI lines). Per run: wall and driver busy per job (tools/ane_hostshare.py reads the lines).
# Layout next to this file: hostshare-probe (built here, see README), fixtures/h13-anec/{add,matvec}/program-0.anec,
# tools/ane_hostshare.py, tools/klog_delta.py.   [HOPS=5000] [RUNS=3] [ROUNDS=4] run-hostshare.sh
# Runs as the user; the probe takes the device lock itself unless the guard's inherited fd names the lock file (never
# wrap it in flock); sudo -n only for the kernel log.
# Fails (exit 1) on a probe failure, an analysis refusal, or any failure line in the kernel log since the mark.
set -u
cd "$(dirname "$0")" || exit 2
HOPS=${HOPS:-5000}
RUNS=${RUNS:-3}
ROUNDS=${ROUNDS:-4}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=hs-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
# exactly one ane_stats node: an Ultra would have two engines and this probe drives one
mapfile -t NODES < <(ls /sys/bus/platform/devices/*.ane/ane_stats 2> /dev/null)
[ "${#NODES[@]}" = 1 ] || { echo "expected one ane_stats node, found ${#NODES[@]}" | tee "$OUT/summary.txt"; exit 2; }
STATS=${NODES[0]}
# first CPU of the cluster with the highest max frequency
CPU=$(for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(cat "$p/cpuinfo_max_freq") $(awk '{print $1}' "$p/related_cpus")"; done | sort -rn | head -1 | cut -d' ' -f2)
[ -n "$CPU" ] || { echo "no cpufreq policy" | tee "$OUT/summary.txt"; exit 2; }
for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done > "$OUT/cpufreq-before.txt"
echo "stats=$STATS cpu=$CPU hops=$HOPS runs=$RUNS rounds=$ROUNDS" | tee "$OUT/summary.txt"
TOKEN=$(sudo -n python3 tools/klog_delta.py mark) || { echo "klog mark failed" | tee -a "$OUT/summary.txt"; exit 2; }
rc=0
for round in $(seq 1 "$ROUNDS"); do
  if [ $((round % 2)) = 1 ]; then order="add matvec"; else order="matvec add"; fi
  for fx in $order; do
    abi=""
    [ "$round" = 1 ] && [ "$fx" = add ] && abi=abi
    taskset -c "$CPU" ./hostshare-probe "$fx" "fixtures/h13-anec/$fx/program-0.anec" "$STATS" "$HOPS" "$RUNS" $abi >> "$OUT/runs.txt" 2>> "$OUT/err.txt"
    prc=$?
    if [ "$prc" != 0 ]; then echo "probe rc=$prc at round $round $fx" | tee -a "$OUT/summary.txt"; rc=1; break 2; fi
  done
done
for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done > "$OUT/cpufreq-after.txt"
python3 tools/ane_hostshare.py --summarize "$OUT/runs.txt" 2>&1 | tee -a "$OUT/summary.txt"
[ "${PIPESTATUS[0]}" = 0 ] || rc=1
sudo -n python3 tools/klog_delta.py delta "$TOKEN" > "$OUT/klog-delta.txt" 2>&1
sudo -n python3 tools/klog_delta.py bad "$TOKEN" > "$OUT/klog-bad.txt" 2>&1
bad=$(wc -l < "$OUT/klog-bad.txt")
echo "rc=$rc klog_delta_lines=$(wc -l < "$OUT/klog-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
