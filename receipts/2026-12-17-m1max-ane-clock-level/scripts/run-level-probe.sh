#!/bin/bash
# What clock level is the ANE running at under the loaded driver? One whole Parakeet encoder program (H13, 458,018,816 bytes), one
# ane-run process, 20 timed calls on zero inputs (the device time does not depend on the data), after an idle, with the driver's
# own state recorded before and after: sysfs performance_level, performance_error, memory_vote, ane_stats busy_ns and jobs, the
# module parameter list, and the kernel log lines about the performance controller.
# Compare the median with the level ladder of the repo (receipts 2026-10-30-ane-level5-soak): level 0 438.75, 1 289.68, 2 240.57,
# 3 216.93, 4 206.46, 5 199.04 ms for this program on the M1 Max.
#   ANEC=<program-0.anec> ANERUN=<ane-run binary> [IDLE=<s>] run-level-probe.sh
# Fails (exit 1) on a nonzero rc or on any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=level-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
DEV=$(find /sys/devices/platform/soc -maxdepth 1 -name '*.ane' | head -1)
ST=$DEV/ane_stats
state() {
  echo "performance_level=$(cat "$DEV/performance_level" 2>&1) performance_error=$(cat "$DEV/performance_error" 2>&1) memory_vote=$(cat "$DEV/memory_vote" 2>&1)"
  echo "ane_stats $(tr '\n' ' ' < "$ST")"
  echo "runtime_status=$(cat "$DEV/power/runtime_status")"
}
{ echo "kernel $(uname -r) boot $BOOT"; echo "anec sha256 $(sha256sum "$ANEC" | cut -c1-64) bytes $(stat -c %s "$ANEC")"; echo "ane-run sha256 $(sha256sum "$ANERUN" | cut -c1-64)"
  modinfo -p ane | cut -d: -f1 | tr '\n' ' '; echo; modinfo -F intree ane; } > "$OUT/identity.txt" 2>&1
sudo -n dmesg | grep -i -E 'ane .*(perf|level|dvfs|controller|clock)' > "$OUT/perf-lines.txt" 2>&1
sleep "${IDLE:-20}"
head -c 16777216 /dev/zero > "$OUT/in0.bin"
head -c 16777216 /dev/zero > "$OUT/in1.bin"
state > "$OUT/state-before.txt" 2>&1
N0=$(sudo -n dmesg | wc -l)
"$ANERUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
  --tile-shift 9 --time --repeat 20 > "$OUT/ane-run.log" 2>&1
rc=$?
state > "$OUT/state-after.txt" 2>&1
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
