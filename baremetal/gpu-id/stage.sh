#!/usr/bin/env bash
# BMN GPU leg staging: build the gpu-id payload and hand it to the KIS
# RAM-chainload runner on the lab kisd host.
#
# This script STAGES ONLY. The run itself needs Main's same-hour word
# (2026-11-28 boot-change rule); this script prints the staged sha and
# the one line to send Main, and exits before any chainload.
#
#   baremetal/gpu-id/stage.sh
#
# Env:
#   KIS_HOST   ssh target for the kisd host (default: the-16-inch-host)
#   KIS_RUN    chainload runner on KIS_HOST (default: ~/m5-kis-run3.sh)
#   LOAD_ADDR  forwarded to make (default 0x8100000000)
#   UART_BASE  forwarded to make (default 0x235200000)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
cd "$here"

KIS_HOST=${KIS_HOST:-the-16-inch-host}
KIS_RUN=${KIS_RUN:-~/m5-kis-run3.sh}
LOAD_ADDR=${LOAD_ADDR:-0x8100000000}
UART_BASE=${UART_BASE:-0x235200000}

make LOAD_ADDR="$LOAD_ADDR" UART_BASE="$UART_BASE" gpu-id-payload.bin

sha=$(sha256sum < gpu-id-payload.bin | cut -d' ' -f1)
size=$(stat -c%s gpu-id-payload.bin)
echo "built gpu-id-payload.bin size=$size sha256=$sha"
echo "  LOAD_ADDR=$LOAD_ADDR UART_BASE=$UART_BASE"

o=(-o BatchMode=yes -o IdentitiesOnly=yes -o ControlPath=none \
   -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
   -o LogLevel=ERROR)
scp "${o[@]}" gpu-id-payload.bin \
    "$KIS_HOST:/var/tmp/gpu-id-payload-$sha.bin"
ssh "${o[@]}" "$KIS_HOST" \
    "sha256sum < /var/tmp/gpu-id-payload-$sha.bin | cut -d' ' -f1" \
    | grep -qx "$sha" || { echo "staged sha mismatch" >&2; exit 4; }
echo "staged on $KIS_HOST:/var/tmp/gpu-id-payload-$sha.bin"

cat <<EOF2

Staged. Nothing ran - per the boot-change rule the chainload needs
Main's same-hour word for this one start.

When the window opens, the run line on $KIS_HOST is:

  LDR=/var/tmp/gpu-id-payload-$sha.bin LOAD_ADDR=$LOAD_ADDR $KIS_RUN

Expected serial lines (see ACCEPTANCE.md):
  gpu-id: milestone 0 (chainload+uart) reached
  pmgr 0x003d8 word 0x0000000f
  pmgr 0x003f8 word 0x0000000f
  id_version   0x0402xxxx ...
  decode: family 0x04 variant 0x02  cores/cluster 08 clusters 01 dies 1
  GPU_ID_RESULT PASS
EOF2
