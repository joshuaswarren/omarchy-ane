#!/bin/bash
# wG2: per-submit tax on jwm1 (T8103, in-tree ABI-1): wall per call (ane-run --repeat --time) vs the
# driver's own busy_ns/jobs counters over the same run. tax = wall - busy.
# Interleaved: each program is measured 3 times in rotating order; one line per run.
set -u
SRC=${SRC:-/home/joshuawarren/scratch/wG2-jwm1/src}
ROOT=${ROOT:-/home/joshuawarren/scratch/wG2-jwm1}
Q=/home/joshuawarren/qwen4-ane
RUN=$SRC/tools/ane-run
ST=$(ls /sys/devices/platform/soc/*.ane/ane_stats | head -1)
OUT=$ROOT/tax-$(cut -c1-8 /proc/sys/kernel/random/boot_id)-$(date -u +%H%M%S).tsv
N=${N:-1000}
PROGS=${PROGS:-"matvec=$SRC/fixtures/h13-anec/matvec/program-0.anec add=$SRC/fixtures/h13-anec/add/program-0.anec gate16=$Q/envpack_gate16/out/program-0.anec gu64=$Q/envpack_gu64/out/program-0.anec down128=$Q/envpack_down128/out/program-0.anec gu128=$Q/envpack_gu128/out/program-0.anec guN256=$Q/envpack_guN256/out/program-0.anec"}
printf 'prog\trun\tn\twall_mean_ms\tbusy_us_per_job\tjobs\ttax_us\n' > "$OUT"
for rep in 1 2 3; do
  for p in $PROGS; do
    name=${p%%=*}; f=${p#*=}
    b0=$(awk '/busy_ns/{print $2}' "$ST"); j0=$(awk '/jobs/{print $2}' "$ST")
    line=$(timeout 120 "$RUN" --anec "$f" --repeat "$N" --time 2>&1 | grep '^exec ms')
    rc=$?
    b1=$(awk '/busy_ns/{print $2}' "$ST"); j1=$(awk '/jobs/{print $2}' "$ST")
    mean=$(echo "$line" | sed -n 's/.* mean \([0-9.]*\).*/\1/p')
    if [ -z "$mean" ]; then echo "FAIL $name rc=$rc: $line" | tee -a "$OUT"; exit 3; fi
    awk -v n="$name" -v r="$rep" -v N="$N" -v m="$mean" -v b0="$b0" -v b1="$b1" -v j0="$j0" -v j1="$j1" \
      'BEGIN{dj=j1-j0; bu=(b1-b0)/dj/1000; printf "%s\t%d\t%d\t%.4f\t%.2f\t%d\t%.2f\n", n, r, N, m, bu, dj, m*1000-bu}' >> "$OUT"
  done
done
echo "DONE $OUT" 
cat "$OUT"
