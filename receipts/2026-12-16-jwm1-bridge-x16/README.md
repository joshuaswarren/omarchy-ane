# jwm1 (T8103) post-#815 profile + 16-lane f64 bridge unroll (default-ON, bit-exact) — RSI-1 #12799 next

Lane: vibe-jwm1-ane-next (P0 APPLE M1 jwm1 ANE next measured speedup).
Date: 2026-12-16. Host: jwm1 = MacBook Pro 13" M1 2020 (T8103, 16 GB),
Asahi Arch, in-tree `ane` driver, live `/dev/accel0` (ABI 1). Worktree off
origin/main c5604e1f (#815 merged), deployed to jwm1 as
`~/qwen4-ane-next/src`, built there (`libane/libane.so`,
`tools/ane-session`, aarch64); harness scripts in `~/qwen4-ane-next`,
packs/weights from `~/qwen4-ane`. No outer flock around ane-session /
session_wide_block (it flocks /var/tmp/ane-run.lock internally; an outer
flock deadlocks — learned from #814).

## Profiling first: where the S=128 wide-block wall goes on T8103 after #815

Serial split, covering lean rung 144 (envpack_guN144/envpack_downK144),
60-80 rounds, medians on jwm1 accel0 (host load ~3 from the darkhorse
daemon; medians used):

    gu exec 0.224 ms | host f64 silu*mul bridge 0.055 ms (live 128 rows,
    8-lane) | dn exec 0.162 ms -> serial wall 0.443 ms; device-sum 0.386
    (87% of wall). Host-exposed remainder beyond the bridge: ~0.001 ms.

Pipelined arm (default double-buffered dispatch): wall 0.42-0.51
(load-noisy), mean 0.508/median 0.488 at 80 rounds; with the bridge
removed entirely the same loop floors at 0.404 ms mean — i.e. the
bridge is ~0.02 ms exposed there and the rest is the device/queue floor.
Queued same-program vs alternating submits (2 workers each): gu+gu
0.408 vs gu+dn 0.387 ms per pair — NO program-switch gap on T8103 at this
size (unlike T6001's ~0.16 ms), and queue depth 4 is per-exec slower
(0.243 vs 0.198 at depth 2), so the current depth-2/3 pipeline schedule
is already optimal. ane-session pipe path for comparison (sess_bench,
guN144): per-CALL wall median 0.369 ms vs exec 0.173 ms -> 0.196 ms
host IPC/staging per CALL, which is why the wide block runs in-process
via ane_direct (zero-copy mapped surfaces, no per-block memcpy).

Conclusion: post-#815 the wide block on jwm1 is at its wall-clock floor
(device-bound, gu 0.224 + dn 0.162, bridge ~0.055 exposed only in the
serial/dependent-chain arm). The one remaining host-exposed item is the
bridge kernel itself; its LUT gathers are the throughput bound.

## What changed

- `tools/qwen4/lut_bridge.c`: the default aarch64 f64 kernels
  (`lut_swiglu_bridge_f64` / `_f64s`) unroll 16 lanes per row (eight
  independent `pair_f64` calls — sixteen LUT-gather loads of ILP).
  Every lane runs the identical per-lane op; only the scheduling
  interleaves, so output is bit-identical. Each pair still loads exactly
  4 bytes at u+i (last pair of an iteration reads u+i+14..u+i+15, inside
  the 512-lane up half), so no over-wide access at row/page ends.
  `-DQWEN4_BRIDGE_X8` keeps the 8-lane loop (the ABBA arm),
  `-DQWEN4_BRIDGE_PAIR` the 2-lane loop. x32 measured == x16 (0.050 ms
  best), so 16 is the sweet spot.
- `tools/qwen4/session_wide_block.py`: `QWEN4_BRIDGE=x8` compiles
  `lut_bridge_x8.so` with `-DQWEN4_BRIDGE_X8` as the ABBA arm.
- `tests/test_session_wide_block.py`: +x8 compile-flag assertions; the
  guard-page harness now builds all four variants (neon/scalar/pair/x8).

## Measured on jwm1 accel0

Isolated bridge kernel, 128 live rows, 200 reps, bit-exact vs the
2-lane pair reference (memcmp == 0) in every variant:

    pair  best 0.089-0.114 ms | x8 (prev default) best 0.051-0.065 ms
    x16 (new default) best 0.050 ms, mean 0.053-0.059 | x32 0.050 (no gain)
    -> x16 vs x8: -11..-15% bridge ms isolated.

PROT_NONE guard-page harness (native aarch64 build on jwm1, S=128 and
S=144): all four variants (neon/scalar/pair/x8) exit 0, `mism=0`, and
all four output dumps are md5-identical — no over-wide load at page ends.

TRUE interleaved ABBA x3 (A B B A | B A A B | A B B A), S=128, A =
`QWEN4_BRIDGE=x8`, B = default (x16), identical flags otherwise, dumps of
final y every run:

- serial (--no-pipeline, 100 rounds/run): A mean 0.45/0.50/0.52/0.44 ms
  (mean 0.478) vs B 0.45/0.45/0.55/0.44 (mean 0.473) = -1.0% ms mean
  (within the load-3 noise band; medians 0.443 vs 0.458); 16 A-B dump
  pairs, **0 mismatching lanes**, all PARITY-OK (maxdiff 0.007935).
- serial 60 rounds: A 0.473 vs B 0.628 mean (bimodal load spikes), 0
  mismatching lanes. pipelined (default, 60 rounds): A 0.525 vs B 0.558
  mean, 0 mismatching lanes, all PARITY-OK.
- verify_batch_k K=128 batched (f32 kernel, untouched): PARITY-OK
  (maxdiff 0.0049), median block 0.409 ms — matches #814 (0.41-0.58), no
  regression.

pytest: 529 passed, 30 skipped (aarch64/device-gated) on the CT.

Bit-exact by construction: same LUT contents, same per-lane fp64 multiply
and single-round f16 narrow; only the unroll scheduling changes. Default
ON aarch64; x8/pair/scalar remain as ABBA arms.
