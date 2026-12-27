#!/usr/bin/env bash
# G3b runner: same ABBA design as the 0700Z entry, plus ane_stats busy/jobs deltas per leg.
set -u
A=~/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups
S=/sys/devices/platform/soc/285c04000.ane/ane_stats
cd ~/src/omarchy-ane-g3prof || exit 9
touch "$A/results2.tsv"

stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$S"; }

run_leg() { # $1=blocks $2=index $3=arm $4=timeout_s
  local blk=$1 idx=$2 arm=$3 tmo=$4 key t0 b0 j0 b1 j1 d bpj dm wm
  key="b${blk}_${idx}${arm}"
  t0=$(date -u +%FT%TZ)
  read -r b0 j0 <<< "$(stats_snap)"
  if [ "$arm" = P ]; then export G3_PIN_CPU=4; else unset G3_PIN_CPU; fi
  timeout "$tmo" python3 tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane \
    "$A/input/x.npy" --blocks "$blk" --rounds 40 \
    --save-out "$A/outs/$key.bin" --stamps "$A/stamps/$key.json" 2>&1 |
    tee "$A/stamps/$key.out" >/dev/null
  local rc=${PIPESTATUS[0]}
  read -r b1 j1 <<< "$(stats_snap)"
  d=$(sha256sum "$A/outs/$key.bin" 2>/dev/null | cut -c1-16)
  bpj=$(awk -v b=$((b1-b0)) -v j=$((j1-j0)) 'BEGIN{printf "%.3f", (j>0)? b/j/1000000.0 : -1}')
  nj=$((j1-j0))
  dm=$(grep -o "device [0-9.]*" "$A/stamps/$key.out" | awk '{s+=$2; n++} END {if(n) printf "%.3f", s/n}')
  wm=$(grep -o "wall [0-9.]* ms" "$A/stamps/$key.out" | awk '{s+=$2; n++} END {if(n) printf "%.3f", s/n}')
  printf "b%s\t%s\t%s\t%s\trc=%s\t%s\tjobs=%s\tbusyperjob_ms=%s\tdevmean=%s\twallmean=%s\n" \
    "$blk" "$idx" "$arm" "$t0" "$rc" "$d" "$nj" "$bpj" "${dm:-NA}" "${wm:-NA}" |
    tee -a "$A/results2.tsv" >/dev/null
}

i=0
for arm in U P P U U P P U U P P U U P P U; do
  i=$((i+1)); run_leg 1 "$i" "$arm" 120
done
i=0
for arm in U P P U U P P U; do
  i=$((i+1)); run_leg 8 "$i" "$arm" 300
done
unset G3_PIN_CPU
cat "$A/results2.tsv"
