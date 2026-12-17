#!/bin/bash
# One dual-engine host-versus-device profile on a two-engine M6, with a kernel-log diff around it.
# Layout next to this file: tools/ (ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py from the tree under test),
# spec32.json, profile-dual.py. Fails (exit 1) on a nonzero rc or on any oops, BUG, KASAN, "Unable to handle", panic or slab
# line that appears in the kernel log while it runs.
set -u
cd "$(dirname "$0")" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=prof-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
N0=$(sudo -n dmesg | wc -l)
sudo -n env PYTHONPATH=tools python3 profile-dual.py --spec spec32.json --n 16 --blocks 40 --out "$OUT/result.json" > "$OUT/profile.log" 2>&1
rc=$?
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
