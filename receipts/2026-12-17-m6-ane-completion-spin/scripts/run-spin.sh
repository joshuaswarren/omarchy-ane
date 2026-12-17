#!/bin/bash
# call_spin_us sweep on the M6: twelve blocks of the dual-engine wavefront bench in the order 512 0 64 64 0 512, twice,
# each block at its own setting of the loaded module's call_spin_us (a 0644 module parameter; no reload).
# Per block: the readback of the parameter, ane_stats (busy_ns, jobs) of both engines before and after, and the bench json
# (per-pair single and dual time plus the per-engine digest check). The parameter goes back to its starting value on exit.
# Fails (exit 1) on a nonzero bench rc, a parameter that does not read back, or any oops, BUG, KASAN, "Unable to handle",
# panic or slab line in the kernel log delta.
# Layout next to this file: tools/ (ane_chain.py, ane_wavefront.py, ane_wavefront_bench.py, ane_spin_ab.py) and spec32.json.
set -u
cd "$(dirname "$0")" || exit 2
P=/sys/module/ane_h18/parameters/call_spin_us
S0=/sys/devices/platform/soc/419600000.ane/ane_stats
S1=/sys/devices/platform/soc/481600000.ane/ane_stats
ORIG=$(cat $P)
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=spin-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
restore() { echo "$ORIG" | sudo -n tee $P > /dev/null; echo "restored call_spin_us=$(cat $P) (was $ORIG)" | tee -a "$OUT/summary.txt"; }
trap restore EXIT
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for spin in ${SPINS:-512 0 64 64 0 512 512 0 64 64 0 512}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$spin")
  echo "$spin" | sudo -n tee $P > /dev/null
  rb=$(cat $P)
  if [ "$rb" != "$spin" ]; then echo "readback $rb != $spin" | tee -a "$OUT/summary.txt"; rc=1; break; fi
  { echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/$tag.stats-before"
  sudo -n python3 tools/ane_wavefront_bench.py --spec spec32.json --engines 0,1 --n 16 --pairs "${PAIRS:-24}" --json "$OUT/$tag.raw" > "$OUT/$tag.log" 2>&1
  brc=$?
  { echo "eng0 $(cat $S0)"; echo "eng1 $(cat $S1)"; } > "$OUT/$tag.stats-after"
  if [ "$brc" != 0 ]; then echo "bench rc=$brc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
  python3 - "$OUT/$tag.raw" "$spin" "$OUT/$tag.json" << 'PY'
import json, sys
d = json.load(open(sys.argv[1]))
d["spin"] = int(sys.argv[2])
json.dump(d, open(sys.argv[3], "w"))
PY
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
python3 tools/ane_spin_ab.py --baseline 512 "$OUT"/[0-9][0-9]-*.json 2>&1 | tee -a "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
