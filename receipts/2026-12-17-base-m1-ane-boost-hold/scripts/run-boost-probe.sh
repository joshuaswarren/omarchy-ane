#!/bin/bash
# Did boost_idle_ms really hold the CPU clusters at their top p-state across the gaps? Four short idle-gap runs (libane direct
# backend, not pinned) at boost_idle_ms 100 1000 1000 100, each with freq-probe.py sampling every cpufreq policy's
# scaling_min_freq / scaling_cur_freq every 10 ms from before the tool starts until 2.5 s after it exits.
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, qwen4/ane_direct.py) and freq-probe.py.
#   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> [BOOSTS="100 1000 1000 100"] [GAPS=0.5,0.5,1.5] run-boost-probe.sh
# The parameter goes back to its starting value on exit. Fails (exit 1) on a nonzero tool rc, a parameter that does not read
# back, or any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
P=/sys/module/ane/parameters/boost_idle_ms
GAPS=${GAPS:-0.5,0.5,1.5}
ORIG=$(cat $P)
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=probe-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
restore() { echo "$ORIG" | sudo -n tee $P > /dev/null; echo "restored boost_idle_ms=$(cat $P) (was $ORIG)" | tee -a "$OUT/summary.txt"; }
trap restore EXIT
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for b in ${BOOSTS:-100 1000 1000 100}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$b")
  echo "$b" | sudo -n tee $P > /dev/null
  rb=$(cat $P)
  if [ "$rb" != "$b" ]; then echo "readback $rb != $b" | tee -a "$OUT/summary.txt"; rc=1; break; fi
  rm -f "$OUT/$tag.stop"
  python3 freq-probe.py sample "$OUT/$tag.freq.tsv" "$OUT/$tag.stop" 0.01 2.5 &
  spid=$!
  sleep 0.3
  python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" --record-cpu \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 70000 --out "$OUT/$tag.json" > "$OUT/$tag.log" 2>&1
  trc=$?
  touch "$OUT/$tag.stop"
  wait $spid
  { echo "boost_idle_ms=$b"; python3 freq-probe.py analyze "$OUT/$tag.freq.tsv"; } | tee "$OUT/$tag.probe.txt" >> "$OUT/summary.txt"
  if [ "$trc" != 0 ]; then echo "gap tool rc=$trc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
