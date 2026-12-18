#!/bin/bash
# ane-run serial exec (S) against batched exec (B, --batch K) on the H13 add fixture, run-paired, with output parity, for
# each K in KS. Per K: ORDER runs of REPEAT calls each, pinned to the first CPU of the fastest cpufreq cluster. Every run
# uses the same inputs (deterministic fp16 values, padding zero) and --check add, so a wrong output fails the run; every
# output file must also have the same sha256. Per run: the driver's ane_stats jobs and busy_ns deltas. The driver counts one
# job per submit, so a batched run with jobs = calls/K took the batch ioctl and one with jobs = calls fell back to single
# submits (libane returns 0 either way). Afterwards one 16-call run of each arm under strace -e ioctl.
# Layout next to this file: ane-run (built here), fixtures/h13-anec/add/program-0.anec, tools/ane_batch_ab.py,
# tools/ane_block_pin_ab.py, tools/klog_delta.py.   [KS="2 4 8 16"] [REPEAT=4000] [ORDER="S B B S S B B S S B B S"] run-batch-ab.sh
# Runs as the user; ane-run takes the device lock itself unless the guard's fd names it (never wrap it in flock);
# sudo -n only for the kernel log. Fails (exit 1) on a run rc, a parity or analysis refusal, or a failure line in the log.
set -u
cd "$(dirname "$0")" || exit 2
KS=${KS:-2 4 8 16}
REPEAT=${REPEAT:-4000}
ORDER=${ORDER:-S B B S S B B S S B B S}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
ROOT=ab-$BOOT-$(date -u +%H%M%S)
mkdir -p "$ROOT"
mapfile -t NODES < <(ls /sys/bus/platform/devices/*.ane/ane_stats 2> /dev/null)
[ "${#NODES[@]}" = 1 ] || { echo "expected one ane_stats node, found ${#NODES[@]}" | tee "$ROOT/summary.txt"; exit 2; }
STATS=${NODES[0]}
CPU=$(for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(cat "$p/cpuinfo_max_freq") $(awk '{print $1}' "$p/related_cpus")"; done | sort -rn | head -1 | cut -d' ' -f2)
[ -n "$CPU" ] || { echo "no cpufreq policy" | tee "$ROOT/summary.txt"; exit 2; }
# one fp16 per 64-byte plane in the first 64 planes of a 16384-byte tile, padding zero
python3 - "$ROOT" << 'EOF'
import struct
import sys
out = sys.argv[1]
for name, f in (("a", lambda k: (k + 1) / 16.0), ("b", lambda k: ((7 * k) % 13 + 1) / 8.0)):
    buf = bytearray(16384)
    for k in range(64):
        buf[64 * k:64 * k + 2] = struct.pack("<e", f(k))
    open(f"{out}/{name}.bin", "wb").write(buf)
EOF
echo "stats=$STATS cpu=$CPU ks=$KS repeat=$REPEAT order=$ORDER" | tee "$ROOT/summary.txt"
TOKEN=$(sudo -n python3 tools/klog_delta.py mark) || { echo "klog mark failed" | tee -a "$ROOT/summary.txt"; exit 2; }
fx=fixtures/h13-anec/add/program-0.anec
snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{print b, j}' "$STATS"; }
rc=0
for K in $KS; do
  OUT=$ROOT/k$K
  mkdir -p "$OUT"
  n=0
  for arm in $ORDER; do
    n=$((n + 1))
    bflag=()
    batch=1
    if [ "$arm" = B ]; then bflag=(--batch "$K"); batch=$K; fi
    read -r b0 j0 < <(snap)
    taskset -c "$CPU" ./ane-run --anec "$fx" --in 0="$ROOT/a.bin" --in 1="$ROOT/b.bin" --out 0="$OUT/y-$n.bin" \
      --repeat "$REPEAT" --time --check add "${bflag[@]}" > "$OUT/run-$n.txt" 2>&1
    trc=$?
    read -r b1 j1 < <(snap)
    sha=$(sha256sum "$OUT/y-$n.bin" 2> /dev/null | cut -c1-16)
    echo "run $n arm=$arm rc=$trc repeat=$REPEAT batch=$batch jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) y_sha256=${sha:-none}" >> "$OUT/runs.txt"
    if [ "$trc" != 0 ]; then echo "k=$K: ane-run rc=$trc at run $n ($arm)" | tee -a "$ROOT/summary.txt"; rc=1; break; fi
  done
  for arm in S B; do
    bflag=()
    [ "$arm" = B ] && bflag=(--batch "$K")
    taskset -c "$CPU" strace -f -e trace=ioctl -o "$OUT/strace-$arm.txt" ./ane-run --anec "$fx" --in 0="$ROOT/a.bin" --in 1="$ROOT/b.bin" \
      --repeat 16 "${bflag[@]}" > "$OUT/strace-$arm.out" 2>&1
  done
  echo "== batch K=$K" | tee -a "$ROOT/summary.txt"
  python3 tools/ane_batch_ab.py "$OUT" 2>&1 | tee -a "$ROOT/summary.txt"
  [ "${PIPESTATUS[0]}" = 0 ] || rc=1
done
sudo -n python3 tools/klog_delta.py delta "$TOKEN" > "$ROOT/klog-delta.txt" 2>&1
sudo -n python3 tools/klog_delta.py bad "$TOKEN" > "$ROOT/klog-bad.txt" 2>&1
brc=$?
echo "rc=$rc klog_delta_lines=$(wc -l < "$ROOT/klog-delta.txt") klog_bad_rc=$brc out=$ROOT" | tee -a "$ROOT/summary.txt"
[ "$rc" = 0 ] && [ "$brc" = 0 ]
