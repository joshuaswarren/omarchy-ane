# 8-lane f64 bridge unroll + live-row-only bridge skip (default-ON, bit-exact) — RSI-1 #12799 next

Lane: vibe-jw16-ane-next (P0 ANE next speedup). Date: 2026-12-16. Host:
jw16mbp1-linux `accel0` (M1 Max / T6001, H13, in-tree `ane` driver,
ABI 1), worktree off origin/main da6e499 (#810/#811/#812/#813 merged),
`flock /var/tmp/ane-run.lock`. PR: https://github.com/joshuaswarren/omarchy-ane/pull/815

## Profiling first: where the remaining wall-clock ms/block go

S=128 wide-block at the covering lean rung 144 (60-100 rounds, medians):

- gu exec alone 0.566 ms, dn exec alone 0.291 ms, but back-to-back
  gu+dn = 1.013 ms: a ~0.16 ms on-device PROGRAM-SWITCH gap (gu+gu
  back-to-back = 1.122 ms = 2x alone, no gap; the gap appears only when
  the exec'd program changes). Queued alternating gu/dn with zero
  host work = 1.023 ms/block -- queueing does NOT hide it; grouped
  gu,gu,dn,dn = 1.044; gu x4/dn x4 worse (1.19, schedule-stalled).
  Pipelined default wall 1.04 ms is therefore AT the device floor
  (0.857 compute + 0.166 switch). Host staging is negligible
  (gu_in 576 KB stage 0.013 ms; dn_out 512 KB read 0.030 ms; all
  surfaces driver-mapped, zero per-block host memcpy already).
- The one remaining HOST-exposed wall: the serial/dependent-chain arm
  exposes the f64 silu*mul bridge (serial block 1.073 ms = device 1.013 +
  bridge 0.054 + ~0.006 loop overhead) — this is where the ANE idles
  waiting on the host. The bridge also needlessly re-bridges the 16
  zero pad rows of the 144-row rung.

Dead ends re-confirmed (not re-tested per lane instructions): S=128 pack
below the 144-row lean rung, depth-3/4 pipeline overlap, fp32 NEON
bridge. Additionally measured this lane: SUBMIT_BATCH is not implemented
by the running ABI-1 module (ane_exec_batch falls back to sequential
ioctls), and regrouping same-program submits does not hide the switch
gap.

## What changed

- `tools/qwen4/lut_bridge.c`: the aarch64 f64 kernels
  (`lut_swiglu_bridge_f64` / `_f64s`) unroll 8 lanes per row by default
  (four independent `pair_f64` calls — eight LUT-gather loads of ILP).
  Every lane runs the identical per-lane op, only the scheduling
  interleaves, so output is bit-identical; each pair still loads
  exactly 4 bytes at `u+i` (memcpy of a uint32), so no over-wide load
  at row/page ends. `-DQWEN4_BRIDGE_PAIR` keeps the 2-lane loop as the
  ABBA arm; x86 and `-DQWEN4_BRIDGE_SCALAR` keep the previous paths.
- `tools/qwen4/session_wide_block.py`: the bridge (C and numpy
  fallback, serial and pipelined arms) now writes only the S live rows
  on a covering rung (`bridge_rows()`): pad rows are zero end to end
  (x_pad pad rows zero -> gu pad rows carry no live signal; dn_in pad
  rows keep their initial zero; the down envelope matvec is
  row-independent), so the first S output rows are bit-identical.
  `QWEN4_BRIDGE_ROWS=all` restores the full-rung bridge (ABBA arm).
  `QWEN4_BRIDGE=pair` compiles `lut_bridge_pair.so` with
  `-DQWEN4_BRIDGE_PAIR` (ABBA arm for the kernel shape).
- `tests/test_session_wide_block.py`: +pair-env compile-flag test,
  +`bridge_rows` pad-skip unit test, guard-page test now also builds
  the pair variant.

Bit-exact by construction: same LUT contents, same per-lane fp64
multiply and single-round f16 narrow, same zero pad-row handling;
default-ON on aarch64 (no flag needed).

## Measured — TRUE interleaved ABBA x3, jw16 accel0

session_wide_block S=128, 40 rounds per run, A B B A | B A A B |
A B B A = 12 runs per arm per dispatch mode (6 per arm). A =
`QWEN4_BRIDGE=pair QWEN4_BRIDGE_ROWS=all` (legacy 2-lane, full-rung
bridge), B = default (8-lane + S-live-row skip). Same statistic on
both arms: total wall / rounds mean, plus per-round median. Host load
was gated (load1 < 3 before the final run; an earlier run under
load 6 was discarded — device-sum drifted 1.0-1.9 ms/block).

Serial arm (`--no-pipeline`, the dependent-chain case where the bridge
is exposed), mean ms/block:

| runs A (ms) | runs B (ms) | A mean | B mean | delta |
|---|---|---|---|---|
| 1.08 1.06 1.08 1.08 1.08 1.07 | 1.06 1.07 1.07 1.07 1.05 1.07 | 1.075 | 1.065 | -0.9% ms (+1.0% tok/s: ~119,400 -> ~120,600); B wins 6/6 vs A mean |

Pipelined (default) arm: A 1.058 vs B 1.050 ms/block mean (-0.8%),
B wins 5/6 pairs; medians overlap at 1.02-1.08 (bridge mostly hidden
under device work there, as designed). Device-sum stable 1.00-1.03
ms/block on every run; 24/24 runs PARITY-OK (fp64 oracle maxdiff
0.007935).

Arm-to-arm exactness (direct): QWEN4_DUMP_Y on every run; all 24 dumps
bit-identical — 0 mismatches of 3,145,728 elements (128 x 2048 x 24),
max abs diff 0.0.

Bridge micro (real gu_out surface, 300 iters, medians): x8 144 rows
0.056 ms vs pair 144 rows 0.057 ms (unroll is neutral on real data);
128 live rows 0.050 ms vs 144 rows 0.057 ms — the pad-row skip is the
measured bridge cut (~0.006-0.01 ms/block).

## Tests

- `python3 -m pytest tests/test_session_wide_block.py
  tests/test_verify_batch_k.py tests/test_ane_direct.py -q`: 43
  passed, 2 skipped on jw16; full `pytest tests/`: 494 passed, 20
  skipped.
- Guard-page harness cross-built for aarch64 (default neon, -DQWEN4_
  BRIDGE_PAIR, -DQWEN4_BRIDGE_SCALAR) and run under qemu-aarch64-static
  at S=128 and S=144: exit 0, mism=0 vs lane_f64, all three builds
  bit-identical — no over-wide load at the PROT_NONE boundary.
- `python3 -m py_compile tools/qwen4/session_wide_block.py`: OK.
  lut_bridge.c builds clean with `cc -O3 -mcpu=native` with and without
  -DQWEN4_BRIDGE_PAIR / -DQWEN4_BRIDGE_SCALAR on jw16.
- Disk hygiene: work in ~/scratch/omarchy-ane worktree; QWEN4_DUMP_Y
  temp dumps deleted after comparison; jw16mbp1-linux / left at >=16G
  free (18G after cleanup).
