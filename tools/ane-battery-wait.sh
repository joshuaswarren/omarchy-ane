#!/usr/bin/env bash
# R99: the packaged-share battery whenever the ANE slot frees; done at 3+ runs.
SHARE=/usr/share/mlx-omarchy/parakeet-1
LOG=~/omarchy-ane-r100/receipts/2026-12-01-ane-warm-cold-load/battery-wait.log
for i in $(seq 1 1080); do
  if ! pgrep -f idle-guard-anejob >/dev/null 2>&1 && ! pgrep -f ane-run >/dev/null 2>&1; then
    cd ~/omarchy-ane-r100/tools
    timeout 500 python3 ane_cold_start.py --out ~/omarchy-ane-r100/receipts/2026-12-01-ane-warm-cold-load/data --label jw16-t6010-warm-cold-r5-packaged --worker ~/.local/share/coreglass/build/work/mlx/build/lib.linux-aarch64-cpython-314/mlx/bin/mlx-omarchy-ane-worker --libane $SHARE/libane/libane-strict.so --share $SHARE --whole $SHARE/bundles/parakeet-encoder-whole --runs 10 2>&1 | tail -6
    runs=$(wc -l < ~/omarchy-ane-r100/receipts/2026-12-01-ane-warm-cold-load/data/jw16-t6010-warm-cold-r5-packaged/results.jsonl 2>/dev/null || echo 0)
    if [ "${runs:-0}" -ge 3 ]; then echo battery-ok; exit 0; fi
  fi
  sleep 20
done
echo window-ended
