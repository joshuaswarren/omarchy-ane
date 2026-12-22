#!/bin/bash
# Dual-ANE program-diversity A/B: disjoint engine halves vs identical halves.
# Both arms run n=16 programs per engine at the same pair count, so the dual
# wall times are matched; only which programs engine 1 runs differs.
# usage: ane-diversity-ab.sh OUT SPEC_DISJOINT SPEC_IDENTICAL [REPS] [N] [PAIRS]
# Runs with cwd = the directory holding tools/ and the specs (as the other sweeps do).
set -u
OUT="$1"; SPEC_D="$2"; SPEC_I="$3"
REPS="${4:-5}"; N="${5:-16}"; PAIRS="${6:-6}"
mkdir -p "$OUT"
SUM="$OUT/summary.tsv"
printf 'arm\trep\tn\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n' > "$SUM"
fail=0

for r in $(seq 1 "$REPS"); do
  # alternate arm order by rep parity so drift cannot favour one arm
  if [ $((r % 2)) -eq 1 ]; then order="disjoint identical"; else order="identical disjoint"; fi
  for arm in $order; do
    if [ "$arm" = disjoint ]; then SPEC="$SPEC_D"; else SPEC="$SPEC_I"; fi
    tag="$arm-r$r"
    N0=$(sudo -n dmesg | wc -l)
    GB=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    sudo -n python3 tools/ane_wavefront_bench.py --spec "$SPEC" --engines 0,1 \
      --n "$N" --pairs "$PAIRS" --json "$OUT/$tag.json" > "$OUT/$tag.log" 2>&1
    rc=$?
    GA=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/$tag.dmesg"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab|slot HELD|no answer within' "$OUT/$tag.dmesg")
    fw=$(grep -ci 'not in a buffer the firmware was given' "$OUT/$tag.dmesg")
    line=$(grep -E 'dual med' "$OUT/$tag.log" | head -1)
    dual=$(echo "$line" | sed -n 's/.*dual med: \([0-9]*\)us.*/\1/p')
    single=$(echo "$line" | sed -n 's/.*vs single \([0-9]*\)us.*/\1/p')
    ratio=$(echo "$line" | sed -n 's/.*ratio=\([0-9.]*\).*/\1/p')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$arm" "$r" "$N" "${dual:-NA}" "${single:-NA}" "${ratio:-NA}" "$GB" "$GA" "$rc" "$bad" "$fw" >> "$SUM"
    if [ "$bad" != 0 ]; then
      echo "STOP at arm=$arm rep=$r: kernel-log delta carries a bad or wedge line"
      fail=1
      break 2
    fi
    if [ "$rc" != 0 ]; then
      echo "FAIL at arm=$arm rep=$r rc=$rc"
      fail=1
    fi
  done
done
cat "$SUM"
echo "DONE $OUT"
[ "$fail" = 0 ]
