# NEON f64 silu-LUT bridge (default-ON, bit-exact) — RSI-1 #12799 follow-up

Lane: vibe-jw16-ane3 (P0 ANE next speedup). Date: 2026-12-16. Host:
jw16mbp1-linux `accel0` (M1 Max / T6001, H13, in-tree `ane` driver,
ABI 1), worktree off origin/main adab1ba8 (#810/#811/#812 merged),
`flock /var/tmp/ane-run.lock`. NOTE: another lane's MLX profile jobs
were resident on jw16 during the ABBA (lto1 at 100% CPU); numbers use
interleaved ABBA x3 with the same statistic on both arms and medians.

## Profiling first: the #1 remaining wall-clock bottleneck

Post-#811 wide-block S=128 (pipelined default, lean rung 144): 1.03-1.08
ms mean wall. Serial breakdown at lean rung 144 (40-100 rounds, medians):

gu exec 0.558 ms + dn exec 0.295 ms = 0.853 ms, but back-to-back gu+dn
= 1.011 ms -- a ~0.16 ms per-program-switch gap on ABI-1 that queueing
cannot hide (queued alternating gu/dn with zero host work: 1.027
ms/block). Queued pipelined wall 1.03-1.06 = device floor, so the #1
remaining wall is DEVICE exec time (gu alone 54% of block), dominated by
the ~4 MB gu-constant DMA stream -- not addressable bit-exactly:

- chain gu+dn on-device / fuse the silu*mul into a MIL graph: rejected,
  on-device activation rounding != the fp64-LUT-then-round chain, not
  bit-exact.
- smaller lean rungs for S=32/64: rejected -- apple-parity-matvec
  engages only at rows >= 144 (mil-hwxc envelope floor, receipt
  2026-12-15-w7s-jw16-s144-envelope-rung); S=32/64/128 all run the
  144-row rung and beat the fat exact-S packs (S=64 fat 1.44 ms vs
  lean-144 1.07 ms measured here).
- deeper pipelining / Python-loop trimming between pipelined submits:
  rejected -- pipelined wall is already at the 1.027 ms queued device
  floor (exposed host <= 0.03 ms).
- verify_batch_k K=128 (S=144 lean): batched 8.22 vs pipelined 8.32
  us/candidate (K=256: 4.33 vs 4.60) -- the #808 K=128 pipelined
  regression is gone on lean rungs; batched (the default) is already the
  better arm, nothing to change.

The one remaining HOST-addressable wall: the exposed f64 silu*mul bridge
in the serial / dependent-chain arm (multi-layer chaining cannot
pre-submit gu_{i+1}): serial wall 1.09-1.10 ms = device 1.014 + bridge
0.077 ms (C f64 scalar bridge at 144 rows, vs numpy LUT chain 0.143 ms).

## What changed

- `tools/qwen4/lut_bridge.c`: the f64 bridge kernels
  (`lut_swiglu_bridge_f64` / `_f64s`) get an aarch64 NEON path
  (`pair_f64`, 2 lanes/iter): LUT gather stays scalar (data-dependent),
  up f16->f64 widens via FCVTL f16->f32->f64 (exact both steps), the
  fp64 multiply is vmulq_f64 (IEEE, same as scalar), the store is a
  per-lane scalar FCVT (AArch64 has no vector f64->f16 narrowing;
  round-to-nearest-even, same as before). Any pair containing a NaN
  falls back to the per-lane scalar op so NaN payload narrowing stays
  bit-identical. GCC's arm_neon.h lacks the f16<->f64 intrinsics, so
  the FCVTLs are emitted as inline asm on 128-bit containers. Guarded by
  `__aarch64__ && !QWEN4_BRIDGE_SCALAR`; x86 and the scalar build keep
  the exact previous code path. Bridge micro-bench on jw16 (144 rows,
  60 iters): NEON 0.0535 ms median vs scalar 0.0792 ms = 1.48x.
- `tools/qwen4/session_wide_block.py`: `QWEN4_BRIDGE=scalar` compiles a
  separate `lut_bridge_scalar.so` with `-DQWEN4_BRIDGE_SCALAR` (the ABBA
  arm); default and `QWEN4_BRIDGE=numpy` behavior unchanged.
- `tests/test_session_wide_block.py`: +f64 non-strided and strided
  C-bridge-vs-numpy-chain bit-exactness test (random + NaN/inf/denormal
  lanes, 0 mismatches; exercises the NEON path on aarch64), a
  scalar-env compile-flag test, and the stubbed main() smoke now also
  runs the pipelined and --no-pipeline arms under QWEN4_BRIDGE=scalar.

Bit-exact by construction: same LUT contents, same per-lane fp64
multiply and single-round f16 narrow, NaN lanes via the identical scalar
op. Default-ON on aarch64 (no flag needed).

## Measured — TRUE interleaved ABBA x3, jw16 accel0

session_wide_block S=128, A = QWEN4_BRIDGE=scalar (old scalar C
bridge), B = default (NEON f64 bridge). A B B A | B A A B | A B B A = 12
runs per arm (6 per arm), two ABBA sets (40 then 60 rounds). Same
statistic both arms: total wall / rounds mean, plus per-round median.

Set 2 (60 rounds), mean ms/block:

| arm | A (scalar) runs | B (NEON) runs | A mean | B mean | delta |
|---|---|---|---|---|---|
| --no-pipeline (serial) | 1.10 1.08 1.09 1.10 1.10 1.10 | 1.06 1.07 1.07 1.08 1.08 1.08 | 1.095 | 1.073 | -2.0% ms (+2.0% tok/s: 116,895 -> 119,255); B wins 6/6 vs A mean; median block A 1.09-1.10 vs B 1.06-1.08 |
| pipelined (default) | 1.07 1.05 1.05 1.06 1.05 1.03 | 1.03 1.02 1.07 1.06 1.02 1.03 | 1.052 | 1.038 | -1.3% ms (+1.3% tok/s: 121,712 -> 123,274); B wins 4/6 vs A mean; median block A 1.02-1.05 vs B 1.00-1.05 |

Set 1 (40 rounds, noisier — concurrent lane compile jobs) pointed the
same way (serial medians A 1.10-1.17 vs B 1.09-1.15; pipe A 1.00-1.04
vs B 1.01-1.18).

Pipelined-arm caveat: the -1.3%/+1.3% pipelined numbers are a 0.014 ms
mean delta on ~1.04 ms blocks — at the 0.01 ms reporting resolution
and inside the per-run spread (A runs span 1.03-1.07, B runs 1.02-1.07,
medians overlap at 1.02-1.05). Treat the pipelined delta as rounding
noise, not a measured gain; the supported result is the serial arm's
-2.0% ms (+2.0% tok/s) with B winning 6/6 vs the A mean.

Arm-to-arm exactness (direct): QWEN4_DUMP_Y on every run; all 36 dumps
bit-identical -- 0 mismatches of 36 x 128 x 2048 = 9,437,184 elements,
max abs diff 0.0. fp64-oracle parity gate: PARITY-OK (maxdiff 0.007935)
on every run, both arms.

## Tests

- `python3 -m pytest tests/test_session_wide_block.py
  tests/test_verify_batch_k.py tests/test_ane_direct.py -q`: 44 passed
  (36 in test_session_wide_block.py, incl. the bit-exactness,
  scalar-env, guard-page, and stubbed main() smoke tests on
  pipelined, --no-pipeline, --exact-pack, and scalar-bridge
  variants). The guard-page test cross-builds
  tests/lut_bridge_guard_harness.c for aarch64 (NEON and
  -DQWEN4_BRIDGE_SCALAR) and runs both under qemu-aarch64 with the
  gu surface ending at a PROT_NONE page at S=128 and S=144: exit 0,
  0 mismatched lanes vs lane_f64, NEON==scalar bit-exact (the
  pre-fix vld1_u16 build SIGSEGVs there).
- `python3 -m py_compile tools/qwen4/session_wide_block.py`: OK.
- lut_bridge.c builds clean with `cc -O3 -mcpu=native` on jw16
  (aarch64 gcc 16) with and without -DQWEN4_BRIDGE_SCALAR.
