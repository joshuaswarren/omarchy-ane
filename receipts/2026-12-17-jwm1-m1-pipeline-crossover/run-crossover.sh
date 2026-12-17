#!/bin/bash
# wG2: pipe3 / pipeline / zero-copy / classic on a base M1 (jwm1, T8103) for the two micro-exec
# H13 fixtures. Balanced interleaved orders: z and d each lead equally; stops on the first failure
# (ane-stream exits nonzero on parity mismatch or a stuck output surface).
set -u
ROOT=/home/joshuawarren/scratch/wG2-jwm1
BIN=$ROOT/src/tools/ane-stream
FIX=$ROOT/src/fixtures/h13-anec
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/out-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
n=0
for prog in matvec add; do
  for seed in 42 1337; do
    for order in zdc dzc czd dcz zdp dzp pzd pdz; do
      n=$((n+1))
      f="$OUT/$prog-s$seed-$order.txt"
      "$BIN" "$FIX/$prog/program-0.anec" 2000 "$seed" "$order" > "$f" 2>&1
      rc=$?
      echo "run $n $prog seed=$seed order=$order rc=$rc" >> "$OUT/runs.txt"
      if [ "$rc" != 0 ]; then
        echo "ABORT run $n rc=$rc" | tee -a "$OUT/runs.txt"
        exit 3
      fi
    done
  done
done
echo "DONE $OUT n=$n" | tee -a "$OUT/runs.txt"
