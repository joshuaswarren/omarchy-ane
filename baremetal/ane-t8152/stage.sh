#!/bin/sh
# Stage the ane-t8152 payload on the KIS debug host. Nothing boots.
set -eu
KIS_HOST=${KIS_HOST:-the-16-inch-host}
KIS_RUN=${KIS_RUN:-kis-run}
LOAD_ADDR=${LOAD_ADDR:-0x830000000}
make LOAD_ADDR=$LOAD_ADDR UART_BASE=${UART_BASE:-0}
sha=$(sha256sum ane-t8152-payload.bin | cut -c1-12)
scp -q ane-t8152-payload.bin "$KIS_HOST:/var/tmp/ane-t8152-payload-$sha.bin"
echo "staged on $KIS_HOST:/var/tmp/ane-t8152-payload-$sha.bin"

cat <<TXT

Staged. Nothing ran — per the boot-change rule the chainload needs
Main's same-hour word for this one start.

When the window opens, the run line on $KIS_HOST is:

  LDR=/var/tmp/ane-t8152-payload-$sha.bin LOAD_ADDR=$LOAD_ADDR $KIS_RUN

Expected serial/log lines (see ACCEPTANCE.md):
  ane-t8152 payload: BMN first step, rungs 0-3
  rung0: ...   rung1: PASS   rung2: PASS   rung3: PASS
  ANE_T8152_RESULT PASS
TXT
