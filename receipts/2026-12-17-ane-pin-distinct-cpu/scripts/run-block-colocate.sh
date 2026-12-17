#!/bin/bash
# Placements of the submitting threads on the S=128 Qwen4 MLP block (session_wide_block.py, double-buffered pipelined dispatch through three
# submitting threads, resident linking, lean 144 rung), ROUNDS rounds per run, runs in ORDER:
#   C  environment untouched  the shipped default: every submitting thread gets the whole fast cluster
#   S  taskset -c $SCPU       every thread of the process on ONE CPU of the fast cluster (what the one-CPU pin of #852 did); the
#                             in-process pin leaves a mask someone already narrowed alone, so taskset alone is the whole treatment
# Per run: the drivers' busy_ns/jobs, the sha256 of the dumped output y (a digest that differs from the first run aborts), and a
# snapshot of every thread's Cpus_allowed_list taken while the run is alive (the evidence of where the threads were). The harness
# takes the ANE lock itself, so this script does not.
#   SRC=<tree with libane.so, tools/ane-session, tools/qwen4/> SCPU=<one CPU of the fast cluster> ROOT=<output dir> [ROUNDS=4000] [ORDER=...] run-block-colocate.sh
set -u
SRC=${SRC:?tree with libane.so and tools/}
SCPU=${SCPU:?one CPU of the fast cluster}
ROOT=${ROOT:?output dir}
PACKS=${PACKS:-$HOME/qwen4-ane}
ROUNDS=${ROUNDS:-4000}
ORDER=${ORDER:-C S S C C S S C C S S C}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/colocate-$BOOT-$(date -u +%H%M%S)
ST=$(find /sys/devices/platform/soc -name ane_stats -path '*.ane/*' | head -1)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
N0=$(sudo -n dmesg | wc -l)
{ echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "rounds $ROUNDS"; } > "$RUNS"

# One line per thread of process $1: its name and Cpus_allowed_list.
snapshot() {
  local t
  for t in /proc/"$1"/task/*; do
    printf '%s %s\n' "$(cat "$t/comm" 2>/dev/null)" "$(awk '/Cpus_allowed_list/{print $2}' "$t/status" 2>/dev/null)"
  done
}

ref=""
n=0
rc=0
for arm in $ORDER; do
  n=$((n + 1))
  envarm=(env)
  [ "$arm" = S ] && envarm=(taskset -c "$SCPU" env)
  b0=$(awk '/busy_ns/{print $2}' "$ST")
  j0=$(awk '/jobs/{print $2}' "$ST")
  (cd "$PACKS" && exec "${envarm[@]}" QWEN4_DUMP_Y="$OUT/y$n.npy" \
     python3 "$SRC/tools/qwen4/session_wide_block.py" "$SRC/tools/ane-session" . 128 "$ROUNDS" --weights . \
     > "$OUT/run$n-$arm.txt" 2>&1) &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    snapshot "$pid" > "$OUT/threads$n-$arm.tmp" 2>/dev/null
    [ -s "$OUT/threads$n-$arm.tmp" ] && cp "$OUT/threads$n-$arm.tmp" "$OUT/threads$n-$arm.txt"
    sleep 0.25
  done
  wait "$pid"
  trc=$?
  rm -f "$OUT/threads$n-$arm.tmp"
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
echo "--- S against C" | tee -a "$OUT/summary.txt"
python3 "$SRC/tools/ane_block_pin_ab.py" "$OUT" --base C --test S 2>&1 | tee -a "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
