#!/usr/bin/env bash
# session_chain_abba.sh -- matched A/B of dispatch batching inside
# one resident ane-session on the real Qwen4 shared-expert block
# packs (mm_gate, mm_up, mm_down on jw16/M1, ABI-1).
#
#   A = --link:  one CALL round-trip per program per pass; LINKed
#       edges are device-carried (the #646 state).
#   B = --chain: the whole pass is one CHAIN round-trip; every
#       program runs in order inside the session, intermediates
#       never touch the pipe.
#
# ABBA ordering cancels drift. Each leg reports per-pass wall and
# device medians over ROUNDS block passes per pack.
set -u
BASE=/home/joshuawarren/qwen4-ane
TOOLS=/home/joshuawarren/src/omarchy-ane-w7z/tools
ROUNDS=${ROUNDS:-30}
OUT=${OUT:-$BASE/session_chain_abba_receipt.md}
PY=/usr/bin/python3
PACKS="mm_gate mm_up mm_down"

echo "# w7Z jw16 ANE batched CHAIN ABBA ($(date -u +%Y-%m-%dT%H:%M:%SZ))" > "$OUT"
echo "packs: $PACKS, rounds/leg=$ROUNDS" >> "$OUT"
echo "A=session_block.py --link (one CALL round-trip per program)" >> "$OUT"
echo "B=session_block.py --chain (one CHAIN round-trip per pass)" >> "$OUT"
echo >> "$OUT"

leg() { # $1=A|B
  local mode=--link
  [ "$1" = B ] && mode=--chain
  for p in $PACKS; do
    $PY "$TOOLS/qwen4/session_block.py" "$TOOLS/ane-session" \
        "$BASE/$p" "$BASE/x.npy" --rounds "$ROUNDS" $mode \
        --stamps "/tmp/sca_${p}_$1.json" >/dev/null 2>&1
  done
}

med() { python3 -c "
import json,statistics,sys
w=[]; d=[]
for p in sys.argv[2:]:
    s=json.load(open('/tmp/sca_%s_%s.json' % (p, sys.argv[1])))['stamps']
    w += [a for a,_ in s]; d += [b for _,b in s]
print(f'{statistics.median(w):.3f} {statistics.median(d):.3f}')" "$@"; }

for l in A1 B1 B2 A2; do
  k=${l%1}
  leg "$k"
  read w d < <(med "$k" $PACKS)
  echo "| $l | $w | $d |" >> "$OUT"
done

python3 - >> "$OUT" <<'EOF'
import json, statistics
def med(k, p):
    s = json.load(open('/tmp/sca_%s_%s.json' % (p, k)))['stamps']
    return statistics.median([a for a, _ in s]), \
           statistics.median([b for _, b in s])
print()
print('wall medians (ms/pass):')
for p in 'mm_gate mm_up mm_down'.split():
    print(f'  {p}: A(link)={med("A", p)[0]:.3f} '
          f'B(chain)={med("B", p)[0]:.3f} '
          f'ratio={med("A", p)[0] / med("B", p)[0]:.2f}x '
          f'dev A={med("A", p)[1]:.3f} B={med("B", p)[1]:.3f}')
print('ABBA-DONE')
EOF
echo "receipt -> $OUT"
