#!/bin/bash
# One idle-gap response run on an ANE host, with the CPU governor and frequency logged and a kernel-log diff around it.
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, plus qwen4/ane_direct.py for the direct backend or
# ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py and spec32.json for the resident one).
#   BACKEND=direct   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> run-gap.sh     (user run; the guard's lock fd is inherited)
#   BACKEND=resident run-gap.sh                                                (sudo run; spec32.json, 8 programs, --no-lock)
#   PIN=<cpu>        pins the process to that CPU for the whole run (direct backend only; unset = not pinned)
# Fails (exit 1) on a nonzero rc or on any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
GAPS=${GAPS:-10,0.2,3,30,0.2,3,10}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=gap-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/scaling_max_freq")"; done; }
cpufreq > "$OUT/cpufreq-before.txt" 2>&1
N0=$(sudo -n dmesg | wc -l)
if [ "${BACKEND:-direct}" = resident ]; then
  sudo -n env PYTHONPATH=tools python3 tools/ane_gap_response.py --backend resident --spec spec32.json --n 8 --no-lock \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 24000 --out "$OUT/result.json" > "$OUT/gap.log" 2>&1
else
  python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" ${PIN:+--pin-cpu "$PIN"} \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 60000 --out "$OUT/result.json" > "$OUT/gap.log" 2>&1
fi
rc=$?
cpufreq > "$OUT/cpufreq-after.txt" 2>&1
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
