#!/bin/bash
# wG2: S=128 Qwen4 MLP block on a base M1 (T8103), in-process direct arm (the pipelined default of
# tools/qwen4/session_wide_block.py): two gu + two down copies of the envelope programs, submit order
# gu0 gu1 dn0 gu2 dn1 ...
#   arm O  QWEN4_ANE_RESIDENT=0  old: one fd per program, the driver remaps the DART on every program switch
#   arm R  QWEN4_ANE_RESIDENT=1  new: one fd, every program also names its peers' buffers
# Twelve runs, O R R O O R R O R O O R (each arm leads equally often), 400 rounds each. Every run dumps y; a
# digest that differs from the first run aborts. busy_ns/jobs come from the driver's own ane_stats around
# each run (device work must not change between arms).
#   usage: SRC=<tree built from the PR head> PACKS=<dir with envpack_guN144 / envpack_downK144 + weights> wide-abba.sh
set -u
SRC=${SRC:?tree with libane/libane.so and tools/qwen4}
PACKS=${PACKS:-$HOME/qwen4-ane}
ROOT=${ROOT:-$HOME/scratch/wG2-jwm1}
ROUNDS=${ROUNDS:-400}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/wide-$BOOT-$(date -u +%H%M%S)
ST=$(find /sys/devices/platform/soc -name ane_stats -path '*.ane/*' | head -1)
mkdir -p "$OUT"
{ echo "head $(cat "$SRC/HEAD" 2>/dev/null)"; echo "kernel $(uname -r)"; echo "boot $BOOT"; } > "$OUT/runs.txt"
ref=""
n=0
for arm in O R R O O R R O R O O R; do
  n=$((n+1))
  val=1; [ "$arm" = O ] && val=0
  b0=$(awk '/busy_ns/{print $2}' "$ST"); j0=$(awk '/jobs/{print $2}' "$ST")
  (cd "$PACKS" && QWEN4_ANE_RESIDENT=$val QWEN4_DUMP_Y="$OUT/y$n.npy" \
     python3 "$SRC/tools/qwen4/session_wide_block.py" "$SRC/tools/ane-session" . 128 "$ROUNDS" --weights . \
     > "$OUT/run$n-$arm.txt" 2>&1)
  rc=$?
  b1=$(awk '/busy_ns/{print $2}' "$ST"); j1=$(awk '/jobs/{print $2}' "$ST")
  echo "run $n arm=$arm rc=$rc busy_ns=$((b1-b0)) jobs=$((j1-j0))" >> "$OUT/runs.txt"
  if [ "$rc" != 0 ]; then echo "ABORT run $n rc=$rc" | tee -a "$OUT/runs.txt"; exit 3; fi
  d=$(sha256sum "$OUT/y$n.npy" | cut -d' ' -f1)
  echo "run $n y_sha256=$d" >> "$OUT/runs.txt"
  if [ -z "$ref" ]; then ref=$d; elif [ "$d" != "$ref" ]; then echo "PARITY FAIL run $n" | tee -a "$OUT/runs.txt"; exit 4; fi
done
echo "DONE $OUT n=$n" | tee -a "$OUT/runs.txt"
