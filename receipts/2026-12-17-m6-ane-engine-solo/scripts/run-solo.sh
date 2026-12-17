#!/bin/bash
# Engine-solo A/B on the M6 (two ANE engines): the same 16 programs retained on each engine, run serially one engine at a time in
# the order 0 1 1 0 repeated four times (16 blocks of 24 passes), with ane_stats (busy_ns, jobs) of both engines around the run.
# Fails (exit 1) on a nonzero tool rc (a retain refused, a digest that differs between engines) or on any oops, BUG, KASAN,
# "Unable to handle", panic or slab line in the kernel log delta.
# Layout next to this file: tools/ (ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py, ane_engine_solo_ab.py) and spec32.json.
set -u
cd "$(dirname "$0")" || exit 2
S0=/sys/devices/platform/soc/419600000.ane/ane_stats
S1=/sys/devices/platform/soc/481600000.ane/ane_stats
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=solo-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
N0=$(sudo -n dmesg | wc -l)
{ echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/stats-before"
sudo -n python3 tools/ane_engine_solo_ab.py --spec spec32.json --n 16 --passes "${PASSES:-24}" --blocks "${BLOCKS:-16}" --json "$OUT/solo.json" > "$OUT/solo.log" 2>&1
rc=$?
{ echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/stats-after"
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
cat "$OUT/solo.log" | tee "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
