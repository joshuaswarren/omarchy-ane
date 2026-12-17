#!/bin/bash
# Block-pinned links against ane_resident_group, K = 7, 8, 10, 12 programs on one fd.
# The programs are the two Qwen4 S=128 envelope programs (gate-up, then down) cycled to length K, each entry its own
# ane_nn with its own buffers. Per K, three arms in six orders (all permutations of s g b), 2000 calls each:
#   s  round-robin, nothing linked
#   g  round-robin after ane_resident_group()
#   b  round-robin after linking each program to its contiguous block of at most six programs (ane-pin.c)
# so each arm leads twice and every aligned triple of runs holds each arm once. Four repeat runs (no switching) open and
# close the sweep as the floor. Every line carries the driver's busy_ns/jobs, an FNV digest of every output channel, the
# link return code and each program's linked-handle count. The first nonzero rc stops the sweep.
#   usage: SRC=<tree with ane-pin built> ROOT=<output dir> HOSTLABEL=<label to record instead of the host name> run-pin.sh
set -u
SRC=${SRC:?tree containing the built ane-pin binary}
ROOT=${ROOT:?output dir}
HOSTLABEL=${HOSTLABEL:?label recorded in runs.txt in place of the host name}
PACKS=${PACKS:-$HOME/qwen4-ane}
N=${N:-2000}
BIN=$SRC/ane-pin
GU=$PACKS/envpack_guN144/out/program-0.anec
DN=$PACKS/envpack_downK144/out/program-0.anec
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/pin-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
{ echo "head $(cat "$SRC/HEAD" 2>/dev/null)"; echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "host $HOSTLABEL"; echo "n_calls $N"; } > "$RUNS"

progs() { # $1=K
  local k=$1 i out=""
  for ((i = 0; i < k; i++)); do
    if ((i % 2 == 0)); then out="$out $GU"; else out="$out $DN"; fi
  done
  echo "$out"
}

run1() { # $1=K $2=arm label (also the mode letter) $3=run number
  local line rc
  # shellcheck disable=SC2046
  line=$("$BIN" "$N" "$2" $(progs "$1") 2>&1)
  rc=$?
  echo "K=$1 arm=$2 run=$3 rc=$rc | $line" >> "$RUNS"
  return $rc
}

stop() { echo "STOP $*" >> "$RUNS"; echo "STOP $*"; exit 1; }

n=0
for fl in f1 f2; do run1 2 r "$fl" || stop "floor $fl"; done
for k in 7 8 10 12; do
  n=0
  for order in "s g b" "s b g" "g s b" "g b s" "b s g" "b g s"; do
    for arm in $order; do
      n=$((n + 1))
      run1 "$k" "$arm" "$n" || stop "K=$k run=$n arm=$arm"
    done
  done
done
for fl in f3 f4; do run1 2 r "$fl" || stop "floor $fl"; done
echo "DONE n=$(grep -c '^K=' "$RUNS")" >> "$RUNS"
echo "DONE $OUT"
