#!/bin/sh
# Verify -DANE_STNP_FILL selects the non-temporal store path on AArch64.
set -eu
cd "$(dirname "$0")"
CC="${AARCH64_CC:-aarch64-linux-gnu-gcc}"
if ! command -v "$CC" >/dev/null 2>&1; then
	echo "skip: no $CC (ANE_STNP_FILL asm gate)"
	exit 0
fi
"$CC" -O3 -std=gnu99 -I. -fno-inline -DANE_STNP_FILL -S \
	-o /tmp/ane_stream_stnp_on.s test_ane_stream_fill_stnp_emit.c
grep -Eq '^\s*stnp ' /tmp/ane_stream_stnp_on.s || { echo "ANE_STNP_FILL build did not emit stnp"; exit 1; }
grep -Eq '^\s*dsb ' /tmp/ane_stream_stnp_on.s || { echo "ANE_STNP_FILL build did not emit dsb st"; exit 1; }
"$CC" -O3 -std=gnu99 -I. -fno-inline -S \
	-o /tmp/ane_stream_stnp_off.s test_ane_stream_fill_stnp_emit.c
if grep -Eq '^\s*stnp ' /tmp/ane_stream_stnp_off.s; then
	echo "default build must not emit stnp"
	exit 1
fi
echo "ok"
