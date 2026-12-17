#!/bin/bash
# The default-on thread pin of tools/qwen4/ane_direct.py against its kill switch on a second real consumer: the shared-expert
# prefill (tools/qwen4/session_prefill.py, envelope fast path). Its main thread warms every program (so it pins), a two-thread
# pool then does the host bridge and, with more than one block, the pipelined layers, so the pool threads inherit the one-CPU mask.
# Eight runs in the order U P P U U P P U (U = ANE_PIN_FAST=0, P = environment untouched, the shipped default), ROWS rows,
# LAYERS layers, ROUNDS rounds each. Per run: the driver's busy_ns/jobs and the sha256 of the saved product (--save-out); a digest
# that differs from the first run aborts. session_prefill takes the ANE lock itself, so this script does not.
#   SRC=<tree with libane.so, tools/ane-session, tools/qwen4/> ROOT=<output dir> [ROWS=288] [LAYERS=6] [ROUNDS=6] [ORDER=...] run-prefill-pin.sh
set -u
SRC=${SRC:?tree with libane.so and tools/}
ROOT=${ROOT:?output dir}
PACKS=${PACKS:-$HOME/qwen4-ane}
ROWS=${ROWS:-288}
LAYERS=${LAYERS:-6}
ROUNDS=${ROUNDS:-6}
ORDER=${ORDER:-U P P U U P P U}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/prefillpin-$BOOT-$(date -u +%H%M%S)
ST=$(find /sys/devices/platform/soc -name ane_stats -path '*.ane/*' | head -1)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
N0=$(sudo -n dmesg | wc -l)
{ echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "rows $ROWS"; echo "layers $LAYERS"; echo "rounds $ROUNDS"; } > "$RUNS"
python3 -c "
import numpy as np, sys
rng = np.random.default_rng(7)
np.save(sys.argv[1], (rng.standard_normal((int(sys.argv[2]), 2048)) * 0.5).astype(np.float16))
" "$OUT/x.npy" "$ROWS"
ref=""
n=0
rc=0
for arm in $ORDER; do
  n=$((n + 1))
  envarm=()
  [ "$arm" = U ] && envarm=(env ANE_PIN_FAST=0)
  b0=$(awk '/busy_ns/{print $2}' "$ST")
  j0=$(awk '/jobs/{print $2}' "$ST")
  (cd "$PACKS" && "${envarm[@]}" python3 "$SRC/tools/qwen4/session_prefill.py" "$SRC/tools/ane-session" . "$OUT/x.npy" \
     --rows "$ROWS" --layers "$LAYERS" --rounds "$ROUNDS" --pack-base "$PACKS" --save-out "$OUT/y$n.npy" \
     > "$OUT/run$n-$arm.txt" 2>&1)
  trc=$?
  b1=$(awk '/busy_ns/{print $2}' "$ST")
  j1=$(awk '/jobs/{print $2}' "$ST")
  echo "run $n arm=$arm rc=$trc busy_ns=$((b1 - b0)) jobs=$((j1 - j0))" >> "$RUNS"
  if [ "$trc" != 0 ]; then echo "ABORT run $n rc=$trc" | tee -a "$RUNS"; rc=1; break; fi
  d=$(sha256sum "$OUT/y$n.npy" | cut -d' ' -f1)
  echo "run $n y_sha256=$d" >> "$RUNS"
  if [ -z "$ref" ]; then ref=$d; elif [ "$d" != "$ref" ]; then echo "PARITY FAIL run $n" | tee -a "$RUNS"; rc=1; break; fi
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
python3 "$SRC/tools/ane_block_pin_ab.py" --prefill "$OUT" 2>&1 | tee "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
