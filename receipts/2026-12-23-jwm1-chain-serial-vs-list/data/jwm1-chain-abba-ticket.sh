#!/usr/bin/env bash
# jwm1 ANE measuring ticket (idle-guard): chain ABBA serial-vs-list, the
# 2026-12-18 protocol, on the currently loaded module. Appends one record
# per run to the receipt; exits nonzero when the harness fails.
set -u
REC=/var/tmp/w73-jwm1-chain-abba-receipt.txt
{
  echo "== jwm1 chain abba $(date -u +%FT%TZ) boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r)"
  python3 /home/joshuawarren/src/omarchy-ane-g3c/tools/jwm1-chain-abba.py
  rc=$?
  echo "$(date -u +%FT%TZ) rc=$rc"
} >> "$REC" 2>&1
exit $rc
