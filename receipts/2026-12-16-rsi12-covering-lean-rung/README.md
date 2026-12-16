# Covering-lean-rung pack dispatch made the DEFAULT in session_wide_block (RSI-1 #12799)

Lane: vibe-jw16-ane2 (RSI-1 #12799). Date: 2026-12-16. Host: jw16mbp1-linux
`accel0` (M1 Max / T6001, H13, in-tree `ane` driver, ABI 1), worktree off
origin/main 52e95706, `flock /var/tmp/ane-run.lock`.

## Profiling first: the #1 remaining wall-clock bottleneck

Serial breakdown at S=128 (40 rounds, medians): wall 1.406 ms/block =
gu exec 0.655 + host bridge 0.069 + dn exec 0.670 ms -- 94% of wall is the
two ane_exec spans, and per the wide-block README ~0.6 ms of each envelope
eval is the padded-weight DMA stream, not compute. Depth-3/depth-4
pipelining measured 1.444/1.457 ms vs depth-2 1.405 ms (no gain; submit
0.007-0.009 ms is negligible; bridge 0.07 ms). verify_batch_k K=128
(S=144 lean auto): batched 8.15 us/candidate (median block 1.044 ms)
vs pipelined 9.74 us/candidate (mean 1.247 ms) -- the #808 K=128 pipelined
regression reproduces (+19.5% this run), so the win is NOT more pipeline
depth. The wall is the FAT exact-S packs: S=128 has no lean guN128 rung
(lean starts at 144), so it runs the 16 MB-padded envpack_gu128/
envpack_down128 while envpack_guN144/envpack_downK144 (~6 MB constants)
runs the same block in 1.07 ms.

## What changed

- `tools/qwen4/session_wide_block.py`: default pack selection is now the
  covering lean rung -- exact-S lean pair (envpack_guN{S}/envpack_downK{S})
  when minted, else the smallest lean rung r >= S with r <= max(144, 2*S)
  whose pair exists. The block runs on r rows with zero-padded tail rows;
  the envelope matvec is row-independent per row, so the first S output rows
  are bit-identical to the exact-S pack's. `--exact-pack` forces the
  exact-S packs (the ABBA arm); `--exact-pack --matvec` is an explicit
  error. Printed line gains `[lean rung r, n pad rows]` / `[pack rung S]`;
  the S=.. wall/median statistic format is unchanged. Serial and pipelined
  arms both honor the rung: the ABBA below ran on the pipelined default
  for both arms, and the serial arm honors the rung too after the review
  fix (x_pad is now built before the pipeline split, so --no-pipeline and
  --no-pipeline --exact-pack run the padded rung instead of crashing
  with UnboundLocalError). verify_batch_k.py already auto-picks the
  covering rung (pick_envelope_s) and is unchanged.

Bit-exact by construction: same .anec execs per row, same mapped surfaces,
same LUT bridge -- only the pack (constants layout) and pad rows change,
and pad rows are zero end to end. Both arms still gate on the fp64-oracle
parity check (exit 1 on PARITY-FAIL).

## Measured — TRUE interleaved ABBA x3, jw16 accel0

session_wide_block S=128, 40 rounds per run, A-B-B-A x3 with the starting
arm alternated per repetition (A B B A | B A A B | A B B A = 12 runs, 6 per
arm). A = `--exact-pack` (fat envpack_gu128/envpack_down128, pipelined
default), B = default covering lean rung (envpack_guN144/envpack_downK144,
16 pad rows, pipelined default). SAME statistic both arms: total wall /
rounds mean, plus per-round median:

| run (order) | arm | total wall ms | mean ms (tok/s) | median ms | parity |
|---|---|---|---|---|---|
| r1A1 (A) | exact-128 | 54.45 | 1.36 (94035) | 1.33 | PARITY-OK 0.007935 |
| r1B2 (B) | lean-144 | 41.43 | 1.04 (123594) | 1.01 | PARITY-OK 0.007935 |
| r1B3 (B) | lean-144 | 42.49 | 1.06 (120485) | 1.04 | PARITY-OK 0.007935 |
| r1A4 (A) | exact-128 | 56.17 | 1.40 (91154) | 1.36 | PARITY-OK 0.007935 |
| r2B1 (B) | lean-144 | 41.99 | 1.05 (121920) | 1.03 | PARITY-OK 0.007935 |
| r2A2 (A) | exact-128 | 55.18 | 1.38 (92796) | 1.34 | PARITY-OK 0.007935 |
| r2A3 (A) | exact-128 | 57.15 | 1.43 (89589) | 1.38 | PARITY-OK 0.007935 |
| r2B4 (B) | lean-144 | 42.18 | 1.05 (121381) | 1.02 | PARITY-OK 0.007935 |
| r3A1 (A) | exact-128 | 55.07 | 1.38 (92973) | 1.34 | PARITY-OK 0.007935 |
| r3B2 (B) | lean-144 | 42.61 | 1.07 (120151) | 1.03 | PARITY-OK 0.007935 |
| r3B3 (B) | lean-144 | 42.81 | 1.07 (119602) | 1.03 | PARITY-OK 0.007935 |
| r3A4 (A) | exact-128 | 55.03 | 1.38 (93036) | 1.34 | PARITY-OK 0.007935 |

Same-statistic comparison (total wall / rounds mean, both arms):

- Per ABBA pair (mean of the pair's two runs): A 1.380 vs B 1.050 ms
  (-23.9% ms, +31.4% tok/s); A 1.405 vs B 1.050 ms (-25.3%, +33.8%);
  A 1.380 vs B 1.070 ms (-22.5%, +29.0%). B wins 3 of 3 pairs, and every
  one of the 6 B runs (1.04-1.07) is faster than every one of the 6 A runs
  (1.36-1.43).
- Overall: A 1.3883 ms mean (92,264 mean per-run tok/s) vs B 1.0567 ms
  mean (121,189 mean per-run tok/s) = -23.9% block ms (+31.4% tok/s).
  Median block: A 1.34 ms vs B 1.03 ms (-23.1%).

Arm-to-arm exactness (direct, not just shared oracle maxdiff): each run
dumped its f16 output (QWEN4_DUMP_Y); all 12 dumps are bit-identical to
the first A run -- 0 mismatched elements out of 12 x 128 x 2048 =
3,145,728, max abs diff 0.0. Oracle maxdiff 0.007935 on every run, both
arms.

## Tests

- `python3 -m py_compile` on both edited files: OK.
- `python3 -m pytest tests/test_session_wide_block.py
  tests/test_verify_batch_k.py tests/test_ane_direct.py -q`: 37 passed
  (8 CPU-only tests for the rung selection and --exact-pack flag
  handling, 6 for select_bridge/run_bridge from #810, and 4 new stubbed
  ane_direct smoke tests that execute main() on all four dispatch
  modes -- default pipelined, --exact-pack pipelined, --no-pipeline,
  --no-pipeline --exact-pack -- verifying zero errors and the exact
  [:S] output slice; the stub would have caught the serial-arm x_pad
  UnboundLocalError fixed in this head).
- The driver's built-in fp64-oracle parity gate: PARITY-OK in every ABBA
  run above.
