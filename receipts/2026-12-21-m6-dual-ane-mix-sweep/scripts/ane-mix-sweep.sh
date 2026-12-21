#!/bin/bash
# Mix-controlled Dual-ANE batch-size sweep on m6.
# usage: ane-mix-sweep.sh ROOT LABEL:SPEC:N [LABEL:SPEC:N ...]
# env:   REPS (default 5), OUTDIR (default ROOT/mix-m6-BOOT-HHMMSS)
# Every rep runs each entry once, in an order rotated by one position per rep, so a spec's position
# changes from rep to rep and a position effect can be told apart from a spec effect.
# Each invocation records its kernel-log delta, the count of engine firmware event-address warnings
# and RX 7600 busy percent before and after, so a contended or noisy invocation is visible.
# A nonzero bench rc or any oops/BUG/KASAN/"Unable to handle"/panic/slab line is recorded and makes
# the script exit nonzero; the summary is printed either way.
set -u
ROOT=${1:?usage: ane-mix-sweep.sh ROOT LABEL:SPEC:N ...}
shift
[ "$#" -ge 1 ] || { echo "need at least one LABEL:SPEC:N entry" >&2; exit 2; }
ENTRIES=("$@")
NENT=${#ENTRIES[@]}
REPS=${REPS:-5}
cd "$ROOT" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=${OUTDIR:-$ROOT/mix-m6-$BOOT-$(date -u +%H%M%S)}
mkdir -p "$OUT"
SUMMARY="$OUT/summary.tsv"
printf 'rep\tpos\tlabel\tn\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n' > "$SUMMARY"
fail=0
for REP in $(seq 1 "$REPS"); do
  for IDX in $(seq 0 $((NENT - 1))); do
    POS=$(( (IDX + REP - 1) % NENT + 1 ))
    ENTRY=${ENTRIES[$((POS - 1))]}
    LABEL=${ENTRY%%:*}
    REST=${ENTRY#*:}
    SPEC=${REST%%:*}
    N=${REST##*:}
    TAG="r${REP}-p${POS}-${LABEL}"
    GB=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    N0=$(sudo -n dmesg | wc -l)
    sudo -n python3 tools/ane_wavefront_bench.py --spec "$SPEC" --engines 0,1 --n "$N" --pairs 6 \
      --json "$OUT/$TAG.json" > "$OUT/$TAG.log" 2>&1
    rc=$?
    GA=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/$TAG.dmesg"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/$TAG.dmesg")
    fw=$(grep -ci 'not in a buffer the firmware was given' "$OUT/$TAG.dmesg")
    line=$(grep -E 'dual med' "$OUT/$TAG.log" | head -1)
    dual=$(echo "$line" | sed -n 's/.*dual med: \([0-9]*\)us.*/\1/p')
    single=$(echo "$line" | sed -n 's/.*vs single \([0-9]*\)us.*/\1/p')
    ratio=$(echo "$line" | sed -n 's/.*ratio=\([0-9.]*\).*/\1/p')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$REP" "$POS" "$LABEL" "$N" "${dual:-NA}" "${single:-NA}" "${ratio:-NA}" \
      "$GB" "$GA" "$rc" "$bad" "$fw" >> "$SUMMARY"
    if [ "$rc" != 0 ] || [ "$bad" != 0 ]; then
      echo "FAIL at rep=$REP pos=$POS label=$LABEL rc=$rc bad=$bad"
      fail=1
    fi
  done
done
cat "$SUMMARY"
echo "DONE $OUT"
[ "$fail" = 0 ]
