#!/bin/bash
# wG2: libane resident-group scaling on one ANE host. For K = 2..KMAX programs on ONE fd (the two Qwen4 S=128 envelope
# programs, gate-up then down, cycled to length K, every entry its own ane_nn with its own buffers), compare
#   s  round-robin, nothing linked      (the driver remaps the DART on every program switch)
#   g  round-robin after ane_resident_group()   (each program also names its peers' buffers)
# Per K the eight runs go s g g s s g g s, N calls each, so each arm leads equally often and every adjacent pair is
# one s and one g. Two `r` (repeat program 1, no switching) runs open and close the sweep as the no-switch floor.
# Every line carries the driver's own busy_ns/jobs delta, an FNV digest of every output channel, the group's return
# code and each program's linked-handle count, so the frontier where the free tile slots run out shows up as
# group_rc=-28 with short nres counts instead of aborting the run. Any nonzero rc stops the sweep.
#   usage: SRC=<tree with libane/libane.a built and ane-scale next to this script's build> ROOT=<scratch dir> scale.sh
set -u
SRC=${SRC:?tree containing the built ane-scale binary}
ROOT=${ROOT:?scratch dir for the output}
PACKS=${PACKS:-$HOME/qwen4-ane}
N=${N:-2000}
KMAX=${KMAX:-8}
BIN=$SRC/ane-scale
GU=$PACKS/envpack_guN144/out/program-0.anec
DN=$PACKS/envpack_downK144/out/program-0.anec
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/scale-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
{ echo "head $(cat "$SRC/HEAD" 2>/dev/null)"; echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "host $(hostname)"; echo "n_calls $N"; } > "$RUNS"

progs() { # $1=K: gate-up, down, gate-up, ... cycled to K entries
  local k=$1 i out=""
  for ((i = 0; i < k; i++)); do
    if ((i % 2 == 0)); then out="$out $GU"; else out="$out $DN"; fi
  done
  echo "$out"
}

run1() { # $1=K $2=arm $3=run number $4=mode letter
  local line rc
  # shellcheck disable=SC2046
  line=$("$BIN" "$N" "$4" $(progs "$1") 2>&1)
  rc=$?
  echo "K=$1 arm=$2 run=$3 rc=$rc | $line" >> "$RUNS"
  return $rc
}

n=0
for fl in 1 2; do
  n=$((n + 1))
  run1 2 r "f$n" r || { echo "STOP floor rc" >> "$RUNS"; echo "STOP"; exit 1; }
done
for ((k = 2; k <= KMAX; k++)); do
  n=0
  for arm in s g g s s g g s; do
    n=$((n + 1))
    mode=$arm
    run1 "$k" "$arm" "$n" "$mode" || { echo "STOP K=$k run=$n arm=$arm" >> "$RUNS"; echo "STOP"; exit 1; }
  done
done
for fl in 3 4; do
  n=$((n + 1))
  run1 2 r "f$fl" r || { echo "STOP floor rc" >> "$RUNS"; echo "STOP"; exit 1; }
done
echo "DONE $OUT n=$(grep -c '^K=' "$RUNS")" | tee -a "$RUNS"
