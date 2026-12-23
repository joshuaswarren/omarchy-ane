#!/bin/bash
# Dual-ANE throughput sweep over pair count on m6, with programs-per-engine held at 16.
# usage: ane-pairs-sweep.sh ROOT [PAIRS...]      (ROOT holds tools/ane_wavefront_bench.py and spec32.json)
# env:   REPS (default 5), N (default 16), OUTDIR (default ROOT/pairs-m6-BOOT-HHMMSS)
# The bench reports medians over per-pair wall times, so the pair count sets how many samples
# each median draws. This sweep asks whether the dual/single ratio depends on that count: a
# first-pair wake-up cost would make a short run look worse than a long one.
# Each point records the kernel-log delta, the count of engine firmware event-address warnings,
# and RX 7600 busy percent before and after, so a contended or noisy point is visible.
# A nonzero bench rc or any oops/BUG/KASAN/"Unable to handle"/panic/slab line is recorded and makes
# the script exit nonzero; the summary is printed either way.
set -u
ROOT=${1:?usage: ane-pairs-sweep.sh ROOT [PAIRS...]}
shift
PLIST=${*:-"1 2 4 8 16"}
REPS=${REPS:-5}
N=${N:-16}
cd "$ROOT" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=${OUTDIR:-$ROOT/pairs-m6-$BOOT-$(date -u +%H%M%S)}
mkdir -p "$OUT"
SUMMARY="$OUT/summary.tsv"
printf 'pairs\trep\tn\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n' > "$SUMMARY"
fail=0
for P in $PLIST; do
  for REP in $(seq 1 "$REPS"); do
    GB=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    N0=$(sudo -n dmesg | wc -l)
    sudo -n python3 tools/ane_wavefront_bench.py --spec spec32.json --engines 0,1 --n "$N" --pairs "$P" \
      --json "$OUT/p${P}-r${REP}.json" > "$OUT/p${P}-r${REP}.log" 2>&1
    rc=$?
    GA=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/p${P}-r${REP}.dmesg"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/p${P}-r${REP}.dmesg")
    fw=$(grep -ci 'not in a buffer the firmware was given' "$OUT/p${P}-r${REP}.dmesg")
    line=$(grep -E 'dual med' "$OUT/p${P}-r${REP}.log" | head -1)
    dual=$(echo "$line" | sed -n 's/.*dual med: \([0-9]*\)us.*/\1/p')
    single=$(echo "$line" | sed -n 's/.*vs single \([0-9]*\)us.*/\1/p')
    ratio=$(echo "$line" | sed -n 's/.*ratio=\([0-9.]*\).*/\1/p')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$P" "$REP" "$N" "${dual:-NA}" "${single:-NA}" "${ratio:-NA}" "$GB" "$GA" "$rc" "$bad" "$fw" >> "$SUMMARY"
    if [ "$rc" != 0 ] || [ "$bad" != 0 ]; then
      echo "FAIL at pairs=$P rep=$REP rc=$rc bad=$bad"
      fail=1
    fi
  done
done
cat "$SUMMARY"
echo "DONE $OUT"
[ "$fail" = 0 ]
