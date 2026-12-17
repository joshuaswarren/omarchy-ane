#!/bin/bash
# One companion A/B on an ANE host, with CPU governor and frequency logged and a kernel-log diff around it.
# Layout next to this file: tools/ (ane_companion_ab.py, ane_gap_response.py, ane_run_lock.py; qwen4/ane_direct.py for the direct
# backend, or ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py and spec32.json for the resident one).
#   BACKEND=resident MAIN=8 SPIN=10 MEM=9 run-comp.sh                  (M6: sudo run, engine 0 stream, engine 1 companion)
#   BACKEND=direct ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> MAIN=5 SPIN=6 SPINE=2 MEM=7 run-comp.sh   (single-engine chips)
# Optional: CONDS, BLOCKS (default 80), MAXCALLS, SEED, WINDOW_MS (default 25), STREAM (single or dual, resident backend only; the
# earlier rounds predate STREAM and WINDOW_MS and ran single at 25 ms). Fails (exit 1) on a nonzero rc or on any oops, BUG, KASAN,
# "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=comp-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done; }
cpufreq > "$OUT/cpufreq-before.txt" 2>&1
N0=$(sudo -n dmesg | wc -l)
COMMON=(--blocks "${BLOCKS:-80}" --seed "${SEED:-1}" --window-ms "${WINDOW_MS:-25}" ${STREAM:+--stream "$STREAM"} --main-cpu "$MAIN" ${SPIN:+--spin-cpu "$SPIN"} ${SPINE:+--spine-cpu "$SPINE"} ${MEM:+--mem-cpu "$MEM"} ${CONDS:+--conds "$CONDS"})
if [ "${BACKEND:-direct}" = resident ]; then
  sudo -n env PYTHONPATH=tools python3 tools/ane_companion_ab.py --backend resident --spec spec32.json --n 8 --no-lock \
    --max-calls "${MAXCALLS:-45000}" "${COMMON[@]}" --out "$OUT/result.json" > "$OUT/comp.log" 2>&1
else
  python3 tools/ane_companion_ab.py --backend direct --anec "$GU" --anec "$DN" \
    --max-calls "${MAXCALLS:-70000}" "${COMMON[@]}" --out "$OUT/result.json" > "$OUT/comp.log" 2>&1
fi
rc=$?
cpufreq > "$OUT/cpufreq-after.txt" 2>&1
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
