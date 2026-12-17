#!/bin/bash
# boost_idle_ms sweep on the base M1: eight idle-gap runs (libane direct backend, process NOT pinned, CPU of every pass
# recorded), each at its own setting of the loaded ane module's boost_idle_ms (a 0644 module parameter; no reload), in the
# order 100 1000 1000 100 100 1000 1000 100. The module holds every CPU cluster's minimum frequency at its top while a submit
# runs and this long after the last one completes. Per run: the parameter readback, the CPU governor and frequencies before and
# after, the result json (per-pass times, digests checked by the tool, CPU of every pass). The parameter goes back to its
# starting value on exit.
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, qwen4/ane_direct.py).
#   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> [BOOSTS="100 1000 ..."] [GAPS=0.2,0.5,3,...] run-boost.sh
# Runs as the user; the guard's inherited lock fd is honoured by the tool. Fails (exit 1) on a nonzero tool rc, a parameter that
# does not read back, or any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
P=/sys/module/ane/parameters/boost_idle_ms
GAPS=${GAPS:-0.2,0.5,3,0.2,0.5,3}
ORIG=$(cat $P)
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=boost-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") min=$(cat "$p/scaling_min_freq") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done; }
restore() { echo "$ORIG" | sudo -n tee $P > /dev/null; echo "restored boost_idle_ms=$(cat $P) (was $ORIG)" | tee -a "$OUT/summary.txt"; }
trap restore EXIT
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for b in ${BOOSTS:-100 1000 1000 100 100 1000 1000 100}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$b")
  echo "$b" | sudo -n tee $P > /dev/null
  rb=$(cat $P)
  if [ "$rb" != "$b" ]; then echo "readback $rb != $b" | tee -a "$OUT/summary.txt"; rc=1; break; fi
  cpufreq > "$OUT/$tag.cpufreq-before" 2>&1
  python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" --record-cpu \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 70000 --out "$OUT/$tag.json" > "$OUT/$tag.log" 2>&1
  trc=$?
  cpufreq > "$OUT/$tag.cpufreq-after" 2>&1
  if [ "$trc" != 0 ]; then echo "gap tool rc=$trc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
