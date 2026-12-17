#!/bin/bash
# Idle-gap bursts on a two-cluster M1 with the CPU of every pass recorded (libane direct backend, process NOT pinned),
# with the CPU governor and frequency logged and a kernel-log diff around it.
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, qwen4/ane_direct.py).
#   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> [GAPS=<comma list>] run-gap-cpu.sh
# Runs as the user; the guard's inherited lock fd is honoured by the tool. Fails (exit 1) on a nonzero rc or on any oops, BUG,
# KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
GAPS=${GAPS:-10,0.2,3,0.2,10,3,30,0.2,3,10}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=gapcpu-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done; }
cpufreq > "$OUT/cpufreq-before.txt" 2>&1
N0=$(sudo -n dmesg | wc -l)
python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" --record-cpu \
  --gaps "$GAPS" --burst-s 0.8 --max-calls 70000 --out "$OUT/result.json" > "$OUT/gap.log" 2>&1
rc=$?
cpufreq > "$OUT/cpufreq-after.txt" 2>&1
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
