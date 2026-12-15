# NEON fast path in the silu*mul LUT bridge (f32)

Lane: w7P. Date: 2026-12-15. Host: jw16 accel0 (H13/T6001),
tools/qwen4/lut_bridge.c + verify_batch_k.py batched arm,
flock /var/tmp/ane-run.lock.

## What this adds

- lut_swiglu_bridge_f32: 4-lane NEON path on aarch64. The lut gather
  stays scalar (data-dependent indices); up-half f16->f32 and product
  f32->f16 convert as vcvt pairs and the multiply vectorizes. Any quad
  containing a NaN operand or NaN product falls back to the shared
  scalar lane op, so NaN payload narrowing is unchanged. Non-aarch64
  keeps the same scalar op.
- tools/qwen4/test_lut_bridge.c: bit-exactness harness -- the NEON
  path vs the scalar oracle over 128 rows x 1024 lanes covering every
  f16 bit pattern as a LUT index plus injected NaN/inf/denormal in
  both lut values and up halves. PASS: 0 mismatches / 131072 lanes.

## Why

The batched arm profiled at wall 1.178 ms/block vs device-sum
1.047 ms/block on jw16; the bridge alone measured 0.130 ms/call --
the entire host overhead. NEON bridge: 0.057 ms/call (2.27x).

## Measured -- verify_batch_k K=256 S=256 batched, interleaved, PARITY-OK

| arm | median block ms |
|---|---|
| scalar .so | 1.204, 1.233, 1.225, 1.234, 1.260 (med ~1.23) |
| NEON .so   | 1.124, 1.128, 1.141, 1.167, 1.119 (med ~1.14) |

Delta ~ -7% per block; identical maxdiff (0.00606, fp64 oracle).
Pipelined arm unchanged (bridge already hidden under execs): 1.108,
PARITY-OK.

## Reproduce

cc -O3 -mcpu=native -shared -fPIC -o lut_bridge.so lut_bridge.c
cc -O3 -mcpu=native -o /tmp/test_lut test_lut_bridge.c -L. -l:lut_bridge.so -Wl,-rpath,. && /tmp/test_lut
ANE_LIBANE=<libane.so> QWEN4_ROUNDS=24 python3 verify_batch_k.py 256 <packs> <packs> auto batched
