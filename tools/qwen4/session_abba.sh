#!/usr/bin/env bash
# session_abba.sh -- matched A/B: per-dispatch ane-run-new (A) vs the
# resident ane-session LOADIDX path (B) on the w7d shared-expert MLP
# chain. ABBA ordering cancels thermal/host drift; each leg reports
# pass-wall medians (12 programs = one MLP pass).
set -u
BASE=/home/joshuawarren/qwen4-ane
TOOLS=/home/joshuawarren/src/omarchy-ane-w7z/tools
ROUNDS=${ROUNDS:-10}
OUT=${OUT:-$BASE/session_abba_receipt.md}
PY=/usr/bin/python3

echo "# w7Z jw16 ANE resident-session ABBA ($(date -u +%Y-%m-%dT%H:%M:%SZ))" > "$OUT"
echo "chain: w7d_gc0-3 + w7d_uc0-3 + w7d_down p0-3 (12 programs/pass), rounds/leg=$ROUNDS" >> "$OUT"
echo "A=ane_loop.py (one ane-run-new subprocess per dispatch)" >> "$OUT"
echo "B=session_chain.py (one ane-session, LOADIDX + CALL)" >> "$OUT"
echo >> "$OUT"

med() { python3 -c "
import json,statistics,sys
s=json.load(open(sys.argv[1]))
w=[p[0] for p in s]; d=[p[1] for p in s]
print(f'{statistics.median(w):.2f} {statistics.median(d):.3f}')" "$1"; }

for leg in A1 B1 B2 A2; do
  case $leg in
    A*) label=A; stamps=$BASE/ane_stamps.json ;;
    B*) label=B; stamps=$BASE/ane_session_stamps.json ;;
  esac
  log=$BASE/abba_${leg}.log
  if [ "$label" = A ]; then
    $PY "$TOOLS/qwen4/ane_loop.py" $ROUNDS > "$log" 2>&1
  else
    $PY "$TOOLS/qwen4/session_chain.py" "$TOOLS/ane-session" "$BASE" \
        --rounds $ROUNDS --stamps "$stamps" > "$log" 2>&1
  fi
  read wall dev < <(med "$stamps" 2>/dev/null || echo "NaN NaN")
  echo "| $leg | $label | wall-median ${wall} ms | device-median ${dev} ms |" >> "$OUT"
  grep -q ANE-LOOP-DONE "$log" || echo "  WARN: $leg missing ANE-LOOP-DONE (see $log)" >> "$OUT"
done

python3 - "$OUT" <<'PYEOF'
import re, sys
rows = [l for l in open(sys.argv[1]) if l.startswith("|")]
def wal(l): return float(re.search(r"wall-median ([0-9.]+)", l).group(1))
def lab(l): return re.search(r"\| \w+ \| (\w) \|", l).group(1)
a = [wal(l) for l in rows if lab(l) == "A"]
b = [wal(l) for l in rows if lab(l) == "B"]
if a and b:
    import statistics
    print(f"A wall median: {statistics.median(a):.2f} ms; B wall median: {statistics.median(b):.2f} ms; ratio {statistics.median(a)/statistics.median(b):.2f}x")
print("ABBA-DONE")
PYEOF
tail -3 "$OUT"
