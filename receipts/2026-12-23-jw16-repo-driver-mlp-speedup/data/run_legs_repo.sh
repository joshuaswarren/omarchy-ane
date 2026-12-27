#!/usr/bin/env bash
# G3e runner: 20-member MLP chain on the repo driver (loaded transiently).
# 4 legs default (exec-list/SUBMIT_BATCH), 4 legs serial-forced; busy_ns/jobs
# deltas per leg; digests compared across arms AND against the in-tree run.
set -u
A=~/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups
S=/sys/devices/platform/soc/285c04000.ane/ane_stats
R=~/src/omarchy-ane-g3d
cd "$R" || exit 9
touch "$A/results3.tsv"

stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$S"; }

run_leg() { # $1=serial? $2=index
  local ser=$1 idx=$2 key t0 b0 j0 b1 j1 d bpj nj wm
  key="b1r_${idx}$1"
  t0=$(date -u +%FT%TZ)
  read -r b0 j0 <<< "$(stats_snap)"
  if [ "$ser" = S ]; then export ANE_SESSION_CHAIN_SERIAL=1; else unset ANE_SESSION_CHAIN_SERIAL; fi
  timeout 120 python3 tools/qwen4/session_mlp.py "$R/tools/ane-session" ~/qwen4-ane \
    "$A/input/x.npy" --blocks 1 --rounds 40 \
    --save-out "$A/outs/$key.bin" --stamps "$A/stamps/$key.json" 2>&1 |
    tee "$A/stamps/$key.out" >/dev/null
  local rc=${PIPESTATUS[0]}
  read -r b1 j1 <<< "$(stats_snap)"
  d=$(sha256sum "$A/outs/$key.bin" 2>/dev/null | cut -c1-16)
  nj=$((j1-j0)); bpj=$(awk -v b=$((b1-b0)) -v j=$nj 'BEGIN{printf "%.3f", (j>0)? b/j/1000000.0 : -1}')
  wm=$(grep -o "wall [0-9.]* ms" "$A/stamps/$key.out" | awk '{s+=$2; n++} END {if(n) printf "%.3f", s/n}')
  printf "repo\t%s\t%s\t%s\trc=%s\t%s\tjobs=%s\tbusyperjob_ms=%s\twallmean=%s\n" \
    "$idx" "$ser" "$t0" "$rc" "$d" "$nj" "$bpj" "${wm:-NA}" | tee -a "$A/results3.tsv" >/dev/null
}

i=0
for arm in D S S D D S S D; do
  i=$((i+1)); run_leg "$arm" "$i"
done
unset ANE_SESSION_CHAIN_SERIAL
cat "$A/results3.tsv"
