#!/usr/bin/env bash
# One long ane_wavefront_bench run over both engines, sampled while it runs:
# do the short-burst dual numbers hold when the engines never cool?
# usage: ane-sustain-probe.sh ROOT OUTDIR [PAIRS]
#   ROOT holds spec32.json, tools/ane_wavefront_bench.py and
#   sustain-analyze.py. OUTDIR must exist. Needs sudo -n for the device.
# Engine 1 idles through each pair's serial arm, so it runs at about a third
# duty; engine 0 is busy almost throughout.
# shortcut: one pair count, one n and a 2 s sample cadence, enough for a
# first sustained point; add a second pair count if drift ever shows up.
set -u
ROOT=$1; OUT=$2; PAIRS=${3:-7200}; N=16
STATS0=${ANE_STATS0:-/sys/class/accel/accel0/device/ane_stats}
STATS1=${ANE_STATS1:-/sys/class/accel/accel1/device/ane_stats}
GPUB=${GPU_BUSY:-/sys/class/drm/card3/device/gpu_busy_percent}
TEMPS=${TEMP_GLOB:-'/sys/class/thermal/thermal_zone*/temp'}
WEDGE_RE='slot HELD|engine broken|recovery failed|no answer within'
BAD_RE='Oops|BUG:|KASAN|slab|slot HELD|engine broken|recovery failed'

field() { awk -v k="$2" '$1==k{v=$2} END{print v+0}' "$1" 2>/dev/null || echo 0; }
temp() { cat $TEMPS 2>/dev/null | sort -n | tail -1; }
snap() { echo "$(cut -d. -f1 /proc/uptime) $(temp) $(field "$STATS0" busy_ns) $(field "$STATS1" busy_ns) $(cat "$GPUB" 2>/dev/null || echo NA)"; }
dmesg_count() { sudo -n dmesg 2>/dev/null | grep -c -E "$1"; }

J0A=$(field "$STATS0" jobs); J1A=$(field "$STATS1" jobs)
DM0=$(dmesg_count "$BAD_RE"); FW0=$(dmesg_count 'event address')
echo "pre boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) pairs=$PAIRS n=$N up_s=$(cut -d. -f1 /proc/uptime)"
echo "pre $(snap)"
# maxtemp_mc is the raw sysfs value: millidegrees Celsius
echo "mono_s maxtemp_mc eng0_busy_ns eng1_busy_ns gpu_busy_pct" > "$OUT/samples.tsv"
( while sleep 2; do snap; done ) >> "$OUT/samples.tsv" 2>/dev/null &
SAMPLER=$!
T0=$(date +%s)
sudo -n python3 "$ROOT/tools/ane_wavefront_bench.py" --spec "$ROOT/spec32.json" \
    --n "$N" --pairs "$PAIRS" --json "$OUT/result.json" > "$OUT/bench.log" 2>&1
RC=$?
T1=$(date +%s)
kill "$SAMPLER" 2>/dev/null; wait "$SAMPLER" 2>/dev/null
echo "bench rc=$RC seconds=$((T1-T0)) log_lines=$(wc -l < "$OUT/bench.log")"
echo "post $(snap)"
J0B=$(field "$STATS0" jobs); J1B=$(field "$STATS1" jobs)
echo "jobs0_added=$((J0B-J0A)) jobs1_added=$((J1B-J1A)) expect0=$((3*PAIRS*N)) expect1=$((PAIRS*N))"
DM1=$(dmesg_count "$BAD_RE"); FW1=$(dmesg_count 'event address')
KB=$((DM1-DM0)); [ "$KB" -lt 0 ] && KB=0
FWD=$((FW1-FW0)); [ "$FWD" -lt 0 ] && FWD=0
WB=$(grep -c -E "$WEDGE_RE" "$OUT/bench.log")
echo "kernel_bad_added=$KB fw_warn_added=$FWD bench_wedge_lines=$WB chain_error_lines=$(grep -c ChainError "$OUT/bench.log")"
if [ "$KB" -ne 0 ] || [ "$WB" -ne 0 ]; then
    echo "STOP: unrecoverable engine state"
    exit 3
fi
ARC=99
if [ "$RC" -eq 0 ] && [ -s "$OUT/result.json" ]; then
    python3 "$ROOT/sustain-analyze.py" "$OUT/result.json" \
        --samples "$OUT/samples.tsv" --bins 10 > "$OUT/analysis.txt" 2>&1
    ARC=$?
    cat "$OUT/analysis.txt"
else
    tail -n 5 "$OUT/bench.log"
fi
echo "done rc=$RC analysis_rc=$ARC"
exit "$RC"
