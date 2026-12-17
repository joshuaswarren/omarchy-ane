#!/bin/bash
# Retain one program set per engine on the M6 (two ANE engines), call it once, and free it, one engine after the other (S) against
# both engines at once, one thread per engine (D), in the order S D D S repeated three times (12 cycles of 16 programs per engine).
# The retain wall and the free wall are timed apart; every call's digest must equal the first cycle's, so a program retained after a
# concurrent free must answer as before. ane_stats of both engines are read around the run.
# Fails (exit 1) on a nonzero tool rc (a retain refused, a digest that changes between cycles) or on any oops, BUG, KASAN,
# "Unable to handle", panic or slab line in the kernel log delta.
# Layout next to this file: tools/ (ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py, ane_retain_ab.py) and spec32.json.
set -u
cd "$(dirname "$0")" || exit 2
S0=/sys/devices/platform/soc/419600000.ane/ane_stats
S1=/sys/devices/platform/soc/481600000.ane/ane_stats
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=free-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
N0=$(sudo -n dmesg | wc -l)
{ echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/stats-before"
sudo -n python3 tools/ane_retain_ab.py --spec spec32.json --n 16 --cycles "${CYCLES:-12}" --json "$OUT/retain.json" > "$OUT/retain.log" 2>&1
rc=$?
{ echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/stats-after"
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
cat "$OUT/retain.log" | tee "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
