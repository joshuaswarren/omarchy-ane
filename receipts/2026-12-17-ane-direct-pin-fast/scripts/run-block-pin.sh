#!/bin/bash
# The default-on thread pin against its kill switch on the real consumer: the S=128 Qwen4 MLP block (session_wide_block.py,
# double-buffered pipelined dispatch through SubmitWorker threads, resident linking, lean 144 rung), eight runs in the order
# U P P U U P P U (U = ANE_PIN_FAST=0, P = environment untouched, the shipped default), ROUNDS rounds each. Per run: the driver's
# busy_ns/jobs over the run and the sha256 of the dumped output y; a digest that differs from the first run aborts. The harness
# takes the ANE lock itself, so this script does not.
#   SRC=<tree with libane.so, tools/ane-session, tools/qwen4/ (the changed ane_direct.py)> ROOT=<output dir> [ROUNDS=4000] [ORDER=...] run-block-pin.sh
set -u
SRC=${SRC:?tree with libane.so and tools/}
ROOT=${ROOT:?output dir}
PACKS=${PACKS:-$HOME/qwen4-ane}
ROUNDS=${ROUNDS:-4000}
ORDER=${ORDER:-U P P U U P P U}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/blockpin-$BOOT-$(date -u +%H%M%S)
ST=$(find /sys/devices/platform/soc -name ane_stats -path '*.ane/*' | head -1)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
N0=$(sudo -n dmesg | wc -l)
{ echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "rounds $ROUNDS"; } > "$RUNS"
ref=""
n=0
rc=0
for arm in $ORDER; do
  n=$((n + 1))
  envarm=()
  [ "$arm" = U ] && envarm=(env ANE_PIN_FAST=0)
  b0=$(awk '/busy_ns/{print $2}' "$ST")
  j0=$(awk '/jobs/{print $2}' "$ST")
  (cd "$PACKS" && "${envarm[@]}" env QWEN4_DUMP_Y="$OUT/y$n.npy" \
     python3 "$SRC/tools/qwen4/session_wide_block.py" "$SRC/tools/ane-session" . 128 "$ROUNDS" --weights . \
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
python3 "$SRC/tools/ane_block_pin_ab.py" "$OUT" 2>&1 | tee "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
