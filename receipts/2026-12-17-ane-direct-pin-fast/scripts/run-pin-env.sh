#!/bin/bash
# Matched before/after of the thread pin in tools/qwen4/ane_direct.py (default on, ANE_PIN_FAST=0 is the kill switch): eight
# idle-gap runs of the libane direct backend in the order U P P U U P P U (U = ANE_PIN_FAST=0, the before; P = environment
# untouched, the shipped default; no --pin-cpu), each with gaps of 0.5, 3, 0.5 and 3 s and 0.8 s bursts, the CPU of every pass
# recorded. (The first base-M1 run, data/base-m1, was taken before the default flip with the opt-in code: U = untouched, P =
# ANE_PIN_FAST=1; the pin code path is the same.) Per run: governor and frequencies before and after, the
# drivers' ane_stats (busy_ns, jobs) before and after, the result json, and the sha256 of every program's output on fixed inputs
# (tools/ane_direct_digest.py, run under the same environment as the arm). All digest files must be identical (bit-exact parity
# between the arms and across runs) or the script fails.
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, ane_burst_time.py, ane_direct_digest.py, qwen4/ane_direct.py).
#   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> [ORDER="U P P U U P P U"] [GAPS=0.5,3,0.5,3] [PASSES=500] run-pin-env.sh
# Runs as the user; the guard's inherited lock fd is honoured by the tool. Fails (exit 1) on a nonzero tool rc, a digest that
# differs, or any oops, BUG, KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
GAPS=${GAPS:-0.5,3,0.5,3}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=pinenv-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") min=$(cat "$p/scaling_min_freq") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done; }
stats() { for f in /sys/devices/platform/soc/*/ane_stats; do echo "$f"; cat "$f"; done; }
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for arm in ${ORDER:-U P P U U P P U}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$arm")
  cpufreq > "$OUT/$tag.cpufreq-before" 2>&1
  stats > "$OUT/$tag.stats-before" 2>&1
  envarm=()
  [ "$arm" = U ] && envarm=(env ANE_PIN_FAST=0)
  "${envarm[@]}" python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" --record-cpu \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 70000 --out "$OUT/$tag.json" > "$OUT/$tag.log" 2>&1
  trc=$?
  stats > "$OUT/$tag.stats-after" 2>&1
  cpufreq > "$OUT/$tag.cpufreq-after" 2>&1
  "${envarm[@]}" python3 tools/ane_direct_digest.py --anec "$GU" --anec "$DN" > "$OUT/$tag.digest" 2> "$OUT/$tag.digest.err"
  drc=$?
  if [ "$trc" != 0 ] || [ "$drc" != 0 ]; then echo "gap tool rc=$trc digest rc=$drc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
done
first=$(ls "$OUT"/[0-9][0-9]-*.digest 2> /dev/null | head -1)
for d in "$OUT"/[0-9][0-9]-*.digest; do
  if [ -n "$first" ] && ! cmp -s "$first" "$d"; then echo "DIGEST MISMATCH $d against $first" | tee -a "$OUT/summary.txt"; rc=1; fi
done
[ -n "$first" ] && { echo "digests ($(ls "$OUT"/[0-9][0-9]-*.digest | wc -l) files, all must match):"; cat "$first"; } | tee -a "$OUT/summary.txt"
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
python3 tools/ane_burst_time.py --passes "${PASSES:-500}" "$OUT"/[0-9][0-9]-*.json 2>&1 | tee -a "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
