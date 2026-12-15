# 2026-12-15 w7R: fused LUT silu·mul bridge (lut_bridge.c)

`tools/qwen4/lut_bridge.c` replaces the three-pass numpy host bridge
(`np.take` fp64 LUT gather → `copyto` u widen → `multiply` strided
store, ~9 MB of traffic per block) with a single-pass NEON C bridge
that computes the identical fp64/fp32 math in registers. The host
silu·mul bridge was the largest remaining block-wall item after #796:
0.636 ms of a ~1.5 ms S=512 block on M1 (41%).

- `lut_swiglu_bridge_f64` — `session_wide_block.py` (fp64 LUT chain)
- `lut_swiglu_bridge_f32` — `verify_batch_k.py` (fp32 LUT chain)
- `QWEN4_BRIDGE=numpy` forces the old path for pinned A/B.
- NaN lanes: hardware `fcvt`/`fmul` canonicalize NaN where numpy
  propagates the first NaN operand's payload and narrows it; the C
  path detects NaN operands and narrows the same operand numpy's
  product would carry.

## Bit-exactness

`bitexact.log`: 0 / 6,651,904 mismatched lanes for each variant on
jwm1 — exhaustive over all 65,536 g bit patterns × special (NaN,
inf, denormal, ±0) and scaled (1e-5..1e5) u values, plus strided
xp layouts (xp_stride 2048) and S ∈ {64, 256, 512}.

`verify_batch_k` K=8/S=512 emits identical `maxdiff_fp64` under both
arms (0.00118642... both), i.e. the block outputs are bit-identical,
not just same-parity.

## ABBA (6-pair pinned, 30 rounds/leg, all legs PARITY-OK)

| host | S | numpy us/tok | C bridge us/tok | win |
|---|---|---|---|---|
| jwm1 (M1) | 512 | 2.63 | 2.08 | -20.8% |
| jwm1 (M1) | 256 | 2.85 | 2.19 | -23.3% |
| jw16 (M1 Max) | 512 | 5.21 | 4.64 | -11.0% |
| jw16 (M1 Max) | 256 | 5.16 | 4.61 | -10.6% |

`verify_batch_k` K=8/S=512 on jwm1: 1.349 -> 1.117 ms/block (-17%).

Logs: `jwm1-abba.log`, `jw16-abba.log` (per-leg medians, device-sum,
PARITY flags).

## Provenance

- Harness: `tools/qwen4/session_wide_block.py`,
  `tools/qwen4/verify_batch_k.py` at this commit; packs
  `envpack_guN{S}` + `envpack_downK{S}` (the #795/#796 picks).
- Bridge build: `cc -O3 -mcpu=native -shared -fPIC` (gcc 16.1.1 on
  jwm1, clang/cc on jw16); runtime self-builds next to the harness
  when the .so is missing or older than the .c, same pattern as
  `swiglu_bridge.c` in `session_prefill.py`.
