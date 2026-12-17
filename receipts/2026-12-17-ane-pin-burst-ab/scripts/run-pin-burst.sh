#!/bin/bash
# Pinned against unpinned idle-gap runs, interleaved: eight runs of the libane direct backend in the order U P P U U P P U
# (U = submitter unpinned, P = pinned to the first CPU of the fastest cpufreq policy), each with gaps of 0.5, 3, 0.5 and 3 s and
# 0.8 s bursts. The analysis (tools/ane_burst_time.py) turns every burst into the time to finish its first N passes and pairs each
# P run with the neighbouring U runs. Per run: governor and frequencies before and after, the result json (digests checked by the tool).
# Layout next to this file: tools/ (ane_gap_response.py, ane_run_lock.py, ane_burst_time.py, qwen4/ane_direct.py).
#   ANE_LIBANE=<libane.so> GU=<anec> DN=<anec> [ORDER="U P P U U P P U"] [GAPS=0.5,3,0.5,3] [PASSES=500] run-pin-burst.sh
# Runs as the user; the guard's inherited lock fd is honoured by the tool. Fails (exit 1) on a nonzero tool rc or any oops, BUG,
# KASAN, "Unable to handle", panic or slab line in the kernel log delta.
set -u
cd "$(dirname "$0")" || exit 2
GAPS=${GAPS:-0.5,3,0.5,3}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=pinburst-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
cpufreq() { for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(basename "$p") cpus=$(cat "$p/related_cpus") gov=$(cat "$p/scaling_governor") min=$(cat "$p/scaling_min_freq") cur=$(cat "$p/scaling_cur_freq") max=$(cat "$p/cpuinfo_max_freq")"; done; }
# the first CPU of the policy with the highest cpuinfo_max_freq
PIN=$(for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$(cat "$p/cpuinfo_max_freq") $(cut -d' ' -f1 "$p/related_cpus")"; done | sort -rn | head -1 | cut -d' ' -f2)
echo "pin cpu $PIN" | tee "$OUT/summary.txt"
N0=$(sudo -n dmesg | wc -l)
rc=0
i=0
for arm in ${ORDER:-U P P U U P P U}; do
  i=$((i + 1))
  tag=$(printf '%02d-%s' "$i" "$arm")
  cpufreq > "$OUT/$tag.cpufreq-before" 2>&1
  pinarg=()
  [ "$arm" = P ] && pinarg=(--pin-cpu "$PIN")
  python3 tools/ane_gap_response.py --backend direct --anec "$GU" --anec "$DN" "${pinarg[@]}" \
    --gaps "$GAPS" --burst-s 0.8 --max-calls 70000 --out "$OUT/$tag.json" > "$OUT/$tag.log" 2>&1
  trc=$?
  cpufreq > "$OUT/$tag.cpufreq-after" 2>&1
  if [ "$trc" != 0 ]; then echo "gap tool rc=$trc at $tag" | tee -a "$OUT/summary.txt"; rc=1; break; fi
done
sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|slab' "$OUT/dmesg-delta.txt")
python3 tools/ane_burst_time.py --passes "${PASSES:-500}" "$OUT"/[0-9][0-9]-*.json 2>&1 | tee -a "$OUT/summary.txt"
echo "rc=$rc dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad out=$OUT" | tee -a "$OUT/summary.txt"
[ "$rc" = 0 ] && [ "$bad" = 0 ]
