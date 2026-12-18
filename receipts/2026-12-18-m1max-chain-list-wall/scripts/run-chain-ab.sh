#!/bin/bash
# Wall-clock A/B of a two-program hetero chain on one M1-family ANE host: serial members against one SUBMIT_BATCH list, in four
# configurations (CHAIN, CHAIN+LINK, CHAINR, CHAINR+LINK; see tools/ane_chain_list_ab.py). The driver already loaded is measured
# as it is: nothing is loaded, unloaded or written to a module parameter. What was loaded is recorded with the run (the module
# line, every parameter and its value, the taint word), because the driver build decides what the list path is worth.
# The kernel log is marked before and checked after; a failure line fails the run.
#   usage: SRC=<tree with tools/ane-session and fixtures/> ROOT=<output dir> HOSTLABEL=<label> [REPEATS=100] [ROUNDS=3] run-chain-ab.sh
set -u
SRC=${SRC:?tree with tools/ane-session, tools/ane_chain_list_ab.py and fixtures/}
ROOT=${ROOT:?output dir}
HOSTLABEL=${HOSTLABEL:?label recorded in place of the host name}
REPEATS=${REPEATS:-100}
ROUNDS=${ROUNDS:-3}
PROC_MODULES=${PROC_MODULES:-/proc/modules}
PARAMDIR=${PARAMDIR:-/sys/module/ane/parameters}
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
OUT=$ROOT/chainab-$BOOT-$(date -u +%H%M%S)
mkdir -p "$OUT"
log() { echo "$*" | tee -a "$OUT/steps.txt"; }
{
  echo "head $(cat "$SRC/HEAD" 2>/dev/null)"; echo "kernel $(uname -r)"; echo "boot $BOOT"; echo "host $HOSTLABEL"
  echo "repeats $REPEATS rounds $ROUNDS"
  echo "loaded: $(grep '^ane ' "$PROC_MODULES")"
  for p in "$PARAMDIR"/*; do echo "param $(basename "$p")=$(cat "$p" 2>/dev/null)"; done
  echo "taint: $(cat "$(dirname "$PARAMDIR")/taint" 2>/dev/null)"
} > "$OUT/module-identity.txt"
grep -q '^ane ' "$PROC_MODULES" || { log "ABORT: no ane module loaded"; exit 1; }
TOKEN=$(sudo -n python3 "$SRC/tools/klog_delta.py" mark) || { log "ABORT: kernel log not markable"; exit 1; }
log "start $(date -u +%H:%M:%SZ) boot $BOOT"
python3 "$SRC/tools/ane_chain_list_ab.py" --session "$SRC/tools/ane-session" --repeats "$REPEATS" --rounds "$ROUNDS" --out "$OUT/result.json" | tee "$OUT/summary.txt"
rc=${PIPESTATUS[0]}
log "bench rc=$rc"
sudo -n python3 "$SRC/tools/klog_delta.py" delta "$TOKEN" > "$OUT/klog-delta.txt"
if sudo -n python3 "$SRC/tools/klog_delta.py" bad "$TOKEN" > "$OUT/klog-bad.txt"; then log "kernel log: no failure lines"; else log "kernel log: FAILURE LINES"; rc=1; fi
log "kernel log lines added: $(wc -l < "$OUT/klog-delta.txt")"
log "done rc=$rc"
exit "$rc"
