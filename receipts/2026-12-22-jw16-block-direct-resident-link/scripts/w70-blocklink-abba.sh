#!/bin/bash
# Matched ABBA: block_direct.py linked (default) vs unlinked (QWEN4_ANE_RESIDENT=0)
# on jw16 accel0. Each leg = one process run of ROUNDS timed blocks.
set -u
Q=~/scratch/w70-blocklink
export ANE_LIBANE=$Q/libane/libane.so
cd $Q/qwen4
PY=/usr/bin/python3
S_LIST="128 256"
ROUNDS=40
LEGS=6          # per arm, interleaved A B B A B A A B B A ...
order=(A B B A A B B A A B B A)
mkdir -p $Q/out
for S in $S_LIST; do
  i=0
  for arm in "${order[@]}"; do
    i=$((i+1))
    if [ "$arm" = A ]; then
      QWEN4_ANE_RESIDENT=0 $PY block_direct.py $S $ROUNDS \
        --weights ~/qwen4-ane --pack-base ~/qwen4-ane \
        > $Q/out/S${S}-${arm}${i}.log 2>&1
    else
      $PY block_direct.py $S $ROUNDS \
        --weights ~/qwen4-ane --pack-base ~/qwen4-ane \
        > $Q/out/S${S}-${arm}${i}.log 2>&1
    fi
    echo "S=$S leg=$arm$i rc=$? $(grep -E 'median|PARITY' $Q/out/S${S}-${arm}${i}.log | tr '\n' ' ')"
  done
done
echo DONE
