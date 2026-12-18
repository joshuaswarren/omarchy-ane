#!/bin/bash
# Per-call level of an M6 ANE stream against every slow sensor: four runs of engine 0's plain-call stream (8 programs of the 32-program
# spec, main process on CPU 8), in the order ON OFF OFF ON. ON = a sampler process on CPU 1 reads every macsmc_hwmon temperature, the fan,
# both cpufreq policies, the ANE runtime-PM state and ane_stats once a second; OFF = no sampler. Read-only: sysfs reads and plain debugfs
# calls, no module parameter is written, no ioctl_multi, no callm.
# Fails (exit 1) on a nonzero record rc or any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
# Layout next to this file: tools/ (ane_level_trace.py and the modules it imports) and spec32.json. --no-lock: under sudo the guard's
# inherited lock fd is closed and the guard already holds the device lock for the whole row.
set -u
cd "$(dirname "$0")" || exit 2
SECS=${SECS:-100}
MAXC=${MAXC:-300000}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=level-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for arm in ${ARMS:-ON OFF OFF ON}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$arm")
  SP=""
  if [ "$arm" = ON ]; then
    python3 tools/ane_level_trace.py sample --out "$OUT/$tag.samples" --period 1 --cpu 1 --stop-after $((SECS + 60)) &
    SP=$!
    sleep 3
  fi
  sudo -n env PYTHONPATH=tools python3 tools/ane_level_trace.py record --spec spec32.json --n 8 --seconds "$SECS" --main-cpu 8 --no-lock --max-calls "$MAXC" --out "$OUT/$tag.trace" > "$OUT/$tag.log" 2>&1
  brc=$?
  if [ -n "$SP" ]; then kill "$SP" 2> /dev/null; wait "$SP" 2> /dev/null; fi
  if [ "$brc" != 0 ]; then echo "record rc=$brc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
  sleep 10
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
for t in "$OUT"/[0-9][0-9]-*.trace; do
  [ -f "$t" ] || continue
  b=${t%.trace}
  if [ -f "$b.samples" ]; then S="--samples $b.samples"; else S=""; fi
  echo "== $(basename "$b")" | tee -a "$OUT/summary.txt"
  python3 tools/ane_level_trace.py analyze --trace "$t" $S --out "$b.analysis.json" 2>&1 | tee -a "$OUT/summary.txt"
done
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
