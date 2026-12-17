#!/bin/bash
# wG2: what does a program switch cost on the M1 (ABI 1) in-tree driver? Interleaved, three rounds.
#   r  one program repeating            a  two programs on two fds (job set changes every call)
#   s  two programs on one fd           k  one fd + each job also names the other program's buffers (raw ioctl)
#   g  one fd + libane's ane_resident_group, then plain ane_exec
# tiny = h13 matvec + add fixtures, qwen = envpack gate16 + gu64 (about 200 us of device work each).
# usage: ALT=<ane-alt binary> FIX=<fixtures/h13-anec> PACKS=<qwen4-ane dir> run-switch-cost.sh
set -u
ALT=${ALT:?} FIX=${FIX:?} PACKS=${PACKS:-$HOME/qwen4-ane}
ROOT=${ROOT:-$HOME/scratch/wG2-jwm1}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/switch-$BOOT-$(date -u +%H%M%S).txt
{ echo "kernel $(uname -r) boot $BOOT"; } > "$OUT"
TA=$FIX/matvec/program-0.anec; TB=$FIX/add/program-0.anec
QA=$PACKS/envpack_gate16/out/program-0.anec; QB=$PACKS/envpack_gu64/out/program-0.anec
for round in 1 2 3; do
  for set in tiny qwen; do
    if [ $set = tiny ]; then A=$TA; B=$TB; else A=$QA; B=$QB; fi
    for mode in r a s k g; do
      echo -n "round=$round set=$set " >> "$OUT"
      "$ALT" 2000 $mode "$A" "$B" >> "$OUT" 2>&1 || { echo "ABORT $set $mode" >> "$OUT"; exit 3; }
    done
  done
done
echo "DONE $OUT"
