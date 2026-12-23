#!/bin/bash
# Dual-ANE throughput sweep over programs-per-engine on m6.
# usage: ane-n-sweep.sh ROOT [N...]      (ROOT holds tools/ane_wavefront_bench.py and spec32.json)
# env:   REPS (default 5), OUTDIR (default ROOT/sweep-m6-BOOT-HHMMSS)
# Each point runs the resident wavefront bench (serial single arm vs dual arm) and records the
# kernel-log delta, the count of engine firmware event-address warnings, and RX 7600 busy percent
# before and after, so a contended or noisy point is visible.
# A nonzero bench rc or any oops/BUG/KASAN/"Unable to handle"/panic/slab line is recorded and makes
# the script exit nonzero; the summary is printed either way.
set -u
ROOT=${1:?usage: ane-n-sweep.sh ROOT [N...]}
shift
NLIST=${*:-"4 6 8 10 12 14 16"}
REPS=${REPS:-5}
cd "$ROOT" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=${OUTDIR:-$ROOT/sweep-m6-$BOOT-$(date -u +%H%M%S)}
mkdir -p "$OUT"
SUMMARY="$OUT/summary.tsv"
printf 'n\trep\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n' > "$SUMMARY"
fail=0
for N in $NLIST; do
  for REP in $(seq 1 "$REPS"); do
    GB=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    N0=$(sudo -n dmesg | wc -l)
    sudo -n python3 tools/ane_wavefront_bench.py --spec spec32.json --engines 0,1 --n "$N" --pairs 6 \
      --json "$OUT/n${N}-r${REP}.json" > "$OUT/n${N}-r${REP}.log" 2>&1
    rc=$?
    GA=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/n${N}-r${REP}.dmesg"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/n${N}-r${REP}.dmesg")
    fw=$(grep -ci 'not in a buffer the firmware was given' "$OUT/n${N}-r${REP}.dmesg")
    line=$(grep -E 'dual med' "$OUT/n${N}-r${REP}.log" | head -1)
    dual=$(echo "$line" | sed -n 's/.*dual med: \([0-9]*\)us.*/\1/p')
    single=$(echo "$line" | sed -n 's/.*vs single \([0-9]*\)us.*/\1/p')
    ratio=$(echo "$line" | sed -n 's/.*ratio=\([0-9.]*\).*/\1/p')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$N" "$REP" "${dual:-NA}" "${single:-NA}" "${ratio:-NA}" "$GB" "$GA" "$rc" "$bad" "$fw" >> "$SUMMARY"
    if [ "$rc" != 0 ] || [ "$bad" != 0 ]; then
      echo "FAIL at n=$N rep=$REP rc=$rc bad=$bad"
      fail=1
    fi
  done
done
cat "$SUMMARY"
echo "DONE $OUT"
[ "$fail" = 0 ]
