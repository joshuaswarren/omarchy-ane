#!/bin/bash
# Where does the wall time of the S=128 Qwen4 MLP block go on one ANE host, with the current defaults
# (resident linking on, the lean 144-row rung, the NEON LUT bridge)?
#   arm P  the default: double-buffered, pipelined dispatch (gu_{i+1} is submitted while the host runs block i's bridge)
#   arm S  --no-pipeline: the same execs, surfaces and bridge in strict series
# Eight runs in the order P S S P P S S P by default (ORDER overrides it; RESIDENT=0 turns resident linking off in both arms), 400 rounds each. After every run the kernel timeline ring (the last 256 calls, so about
# 128 blocks) is decoded with tools/ane_tl.py: device busy per call split by task count, the driver share, and the host gap
# between calls. Each run also records the driver's busy_ns/jobs over the run and the sha256 of the dumped output; a digest that
# differs from the first run aborts. The harness takes the ANE lock itself, so this script does not.
#   usage: SRC=<tree with libane.so, tools/ane-session, tools/qwen4/, tools/ane_tl.py> ROOT=<output dir> HOSTLABEL=<label> [ORDER="P S S P ..."] profile-block.sh
set -u
SRC=${SRC:?tree with libane.so and tools/}
ROOT=${ROOT:?output dir}
HOSTLABEL=${HOSTLABEL:?label recorded in place of the host name}
PACKS=${PACKS:-$HOME/qwen4-ane}
ROUNDS=${ROUNDS:-400}
ORDER=${ORDER:-P S S P P S S P}
RESIDENT=${RESIDENT:-1}   # 1 = resident linking on (the default), 0 = off in both arms
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/profile-$BOOT-$(date -u +%H%M%S)
ST=$(find /sys/devices/platform/soc -name ane_stats -path '*.ane/*' | head -1)
mkdir -p "$OUT"
RUNS=$OUT/runs.txt
{ echo "head $(cat "$SRC/HEAD" 2>/dev/null)"; echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "host $HOSTLABEL"; echo "rounds $ROUNDS"; echo "resident $RESIDENT"; } > "$RUNS"
ref=""
n=0
for arm in $ORDER; do
  n=$((n + 1))
  flag=""
  [ "$arm" = S ] && flag="--no-pipeline"
  b0=$(awk '/busy_ns/{print $2}' "$ST")
  j0=$(awk '/jobs/{print $2}' "$ST")
  (cd "$PACKS" && QWEN4_ANE_RESIDENT=$RESIDENT QWEN4_DUMP_Y="$OUT/y$n.npy" \
     python3 "$SRC/tools/qwen4/session_wide_block.py" "$SRC/tools/ane-session" . 128 "$ROUNDS" --weights . $flag \
     > "$OUT/run$n-$arm.txt" 2>&1)
  rc=$?
  b1=$(awk '/busy_ns/{print $2}' "$ST")
  j1=$(awk '/jobs/{print $2}' "$ST")
  echo "run $n arm=$arm rc=$rc busy_ns=$((b1 - b0)) jobs=$((j1 - j0))" >> "$RUNS"
  if [ "$rc" != 0 ]; then echo "ABORT run $n rc=$rc" | tee -a "$RUNS"; exit 3; fi
  sudo -n python3 "$SRC/tools/ane_tl.py" --last 256 --by-tasks > "$OUT/ring$n-$arm.txt" 2>&1
  d=$(sha256sum "$OUT/y$n.npy" | cut -d' ' -f1)
  echo "run $n y_sha256=$d" >> "$RUNS"
  if [ -z "$ref" ]; then ref=$d; elif [ "$d" != "$ref" ]; then echo "PARITY FAIL run $n" | tee -a "$RUNS"; exit 4; fi
done
echo "DONE n=$n" >> "$RUNS"
echo "DONE $OUT"
