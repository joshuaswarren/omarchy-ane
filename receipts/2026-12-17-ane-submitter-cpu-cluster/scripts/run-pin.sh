#!/bin/bash
# One submitter-CPU pin A/B on the two-cluster M6, with the kernel-log diff around it.
# Layout next to this file: tools/ (ane_cpu_pin_ab.py, ane_gap_response.py, ane_run_lock.py, ane_chain.py, ane_wavefront.py,
# ane_wavefront_bench.py) and spec32.json. Eight blocks of F S S F (0.25 s each, pinned to a CPU of the 4788 MHz cluster, F, or of
# the 2940 MHz cluster, S), after one free arm of 1.5 s with the CPU recorded per pass.
# Fails (exit 1) on a nonzero rc or on any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=pin-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done > "$OUT/cpufreq.txt" 2>&1
N0=$(sudo -n dmesg | wc -l)
sudo -n env PYTHONPATH=tools python3 tools/ane_cpu_pin_ab.py --backend resident --spec spec32.json --n 8 --no-lock \
  --fast-cpus 8,10 --slow-cpus 2,5 --blocks 8 --arm-s 0.25 --free-s 1.5 --max-calls 45000 --out "$OUT/result.json" > "$OUT/pin.log" 2>&1
rc=$?
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
