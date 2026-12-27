#!/bin/bash
# Does the same total Dual-ANE work run faster as four 4-program batches than as one 16-program batch?
# usage: ane-batch-ab.sh ROOT SPEC_FULL SPEC_A SPEC_B SPEC_C SPEC_D
# env:   REPS (default 5), OUTDIR (default ROOT/batchab-m6-BOOT-HHMMSS)
# Both arms cover the same 32 programs over 6 pairs, 16 per engine. The one-batch arm is a single
# bench run at n=16 against the full spec; the four-batch arm is four bench runs at n=4 against
# 8-program subsets that keep the same program-to-engine mapping, each with its own open, load and
# teardown, so per-batch cost is inside the measured sum. The bench gives engine 0 the first n
# programs of a spec and engine 1 the next n, and refuses a spec with fewer than 2n programs.
# Records the kernel-log delta, engine firmware warning count and RX 7600 busy percent per rep.
# Exits nonzero if any bench rc is nonzero or any bad kernel line appears.
set -u
ROOT=${1:?usage: ane-batch-ab.sh ROOT SPEC_FULL SPEC_A SPEC_B SPEC_C SPEC_D}
SPEC_FULL=${2:?missing SPEC_FULL}
SPEC_A=${3:?missing SPEC_A}
SPEC_B=${4:?missing SPEC_B}
SPEC_C=${5:?missing SPEC_C}
SPEC_D=${6:?missing SPEC_D}
REPS=${REPS:-5}
cd "$ROOT" || exit 2
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=${OUTDIR:-$ROOT/batchab-m6-$BOOT-$(date -u +%H%M%S)}
mkdir -p "$OUT"
SUMMARY="$OUT/summary.tsv"
printf 'rep\tone_batch_us\tone_ratio\tfour_batch_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n' > "$SUMMARY"
fail=0

dual_of() { sed -n 's/.*dual med: \([0-9]*\)us.*/\1/p' "$1" | head -1; }

for REP in $(seq 1 "$REPS"); do
  GB=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
  N0=$(sudo -n dmesg | wc -l)
  rc=0
  sudo -n python3 tools/ane_wavefront_bench.py --spec "$SPEC_FULL" --engines 0,1 --n 16 --pairs 6 \
    --json "$OUT/r${REP}-one.json" > "$OUT/r${REP}-one.log" 2>&1 || rc=1
  one=$(dual_of "$OUT/r${REP}-one.log")
  one_ratio=$(sed -n 's/.*ratio=\([0-9.]*\).*/\1/p' "$OUT/r${REP}-one.log" | head -1)
  four=0
  for tag in A B C D; do
    case $tag in
      A) spec=$SPEC_A ;; B) spec=$SPEC_B ;; C) spec=$SPEC_C ;; D) spec=$SPEC_D ;;
    esac
    sudo -n python3 tools/ane_wavefront_bench.py --spec "$spec" --engines 0,1 --n 4 --pairs 6 \
      --json "$OUT/r${REP}-$tag.json" > "$OUT/r${REP}-$tag.log" 2>&1 || rc=1
    part=$(dual_of "$OUT/r${REP}-$tag.log")
    if [ -z "$part" ]; then rc=1; else four=$((four + part)); fi
  done
  GA=$(cat /sys/class/drm/card3/device/gpu_busy_percent 2>/dev/null || echo -1)
  sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/r${REP}.dmesg"
  bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/r${REP}.dmesg")
  fw=$(grep -ci 'not in a buffer the firmware was given' "$OUT/r${REP}.dmesg")
  if [ -n "$one" ] && [ "$four" -gt 0 ]; then
    ratio=$(python3 -c "print('%.3f' % ($one / $four))")
  else
    ratio=NA
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$REP" "${one:-NA}" "${one_ratio:-NA}" "$four" "$ratio" "$GB" "$GA" "$rc" "$bad" "$fw" >> "$SUMMARY"
  if [ "$rc" != 0 ] || [ "$bad" != 0 ]; then
    echo "FAIL at rep=$REP rc=$rc bad=$bad"
    fail=1
  fi
done
cat "$SUMMARY"
echo "DONE $OUT"
[ "$fail" = 0 ]
