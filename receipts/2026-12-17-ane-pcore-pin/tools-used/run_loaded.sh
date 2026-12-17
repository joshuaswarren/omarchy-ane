#!/bin/bash
# runs the two loaded-condition ABBA sweeps sequentially on the host
cd "$HOME/src/omarchy-ane-w7J" || exit 1
for n in 6 8; do
  python3 pin_abba.py "$HOME/src/omarchy-ane-w7J" "$HOME/qwen4-ane" \
    "$HOME/w7J-pin-load$n" --reps=6 --rounds=120 --blocks=8 --load=$n \
    >> "$HOME/w7J-pin-load$n.log" 2>&1
done
echo LOADED-RUNS-DONE >> "$HOME/w7J-pin-loaded.done"
