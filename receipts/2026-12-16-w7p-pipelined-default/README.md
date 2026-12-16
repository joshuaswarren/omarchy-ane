# Pipelined double-buffered dispatch made the DEFAULT arm (w7P) — session_wide_block only

Lane: w7P. Date: 2026-12-16. Host: jw16mbp1-linux `accel0` (M1 Max /
T6001, H13, in-tree `ane` driver, ABI 1), worktree off
w7p/pipelined-dispatch-default, `flock /var/tmp/ane-run.lock`.

## What changed

#803 added double-buffered pipelined dispatch (SubmitWorker submit of
gu_{i+1} while the host runs block i's silu*mul bridge) as an opt-in
arm. This PR turns it default-ON in the session-wide block driver only:

- `tools/qwen4/session_wide_block.py`: `--pipeline` is the DEFAULT on
  the envelope arm; `--no-pipeline` selects the serial ABBA arm.
  `--pipeline` is still accepted explicitly, and an explicit
  `--pipeline --matvec` is an error again (pipelined covers the
  envelope arm only); `--matvec` alone stays serial. Both arms now
  print the SAME statistic — total wall / rounds (round mean) plus the
  per-round median — so ABBA compares like with like.
- `tools/qwen4/verify_batch_k.py`: REVERTED to defaulting to `batched`
  (its pre-PR state). The pipelined default regressed K=128 in 3 of 3
  interleaved pairs (+3.9% mean us/candidate, see below), so this PR
  ships only the verified session_wide_block S=128 win and zero
  regressions. `pipelined` remains available as the explicit 5th
  arg.

Bit-exact by construction: same .anec execs, same mapped surfaces, same
LUT bridge -- only submit timing changes. Both drivers still gate on
the fp64-oracle parity check (exit 1 on PARITY-FAIL).

Scope (unchanged from #803): the overlap needs an INDEPENDENT next
block (these benches re-run the same block on resident input). A
dependent chain cannot pre-submit gu_{i+1}; the default only helps
where independent blocks exist.

## Why verify_batch_k stays batched (w71 review finding)

The first revision of this PR defaulted both drivers to pipelined. Its
own interleaved ABBA (batched-then-default x3 at K=128, QWEN4_ROUNDS=24)
showed the pipelined default SLOWER at K=128 in 3 of 3 pairs:
8.009 -> 8.324 (+3.9%), 8.209 -> 8.325 (+1.4%), 8.035 -> 8.544 (+6.3%)
us/candidate, mean +3.9% (block-ms column agrees: +4.0 / +1.4 / +6.3%).
The K=256 rows (-2.0% / -1.3%, mean -1.7%) did not offset that, so the
verify_batch_k default was reverted to `batched` and the K=128
regression does not ship.

## Measured — TRUE interleaved ABBA, jw16 accel0

session_wide_block S=128, 40 rounds per run, A-B-B-A x3 with the
starting arm alternated per repetition (A B B A | B A A B | A B B A =
12 runs, 6 per arm). A = serial (`--no-pipeline`), B = default
(pipelined). SAME statistic on both arms: total wall / rounds mean
(the script now prints it on both arms), plus per-round median:

| run (order) | arm | total wall ms | mean ms (tok/s) | median ms | parity |
|---|---|---|---|---|---|
| r1a  (A) | serial | 59.62 | 1.49 (85884) | 1.49 | PARITY-OK 0.007935 |
| r1b1 (B) | pipelined | 56.50 | 1.41 (90626) | 1.38 | PARITY-OK 0.007935 |
| r1b2 (B) | pipelined | 55.15 | 1.38 (92838) | 1.35 | PARITY-OK 0.007935 |
| r1a2 (A) | serial | 60.43 | 1.51 (84725) | 1.51 | PARITY-OK 0.007935 |
| r2b  (B) | pipelined | 55.56 | 1.39 (92154) | 1.35 | PARITY-OK 0.007935 |
| r2a1 (A) | serial | 60.46 | 1.51 (84684) | 1.51 | PARITY-OK 0.007935 |
| r2a2 (A) | serial | 61.75 | 1.54 (82915) | 1.54 | PARITY-OK 0.007935 |
| r2b2 (B) | pipelined | 56.08 | 1.40 (91300) | 1.35 | PARITY-OK 0.007935 |
| r3a  (A) | serial | 61.24 | 1.53 (83599) | 1.52 | PARITY-OK 0.007935 |
| r3b1 (B) | pipelined | 55.81 | 1.40 (91743) | 1.37 | PARITY-OK 0.007935 |
| r3b2 (B) | pipelined | 55.51 | 1.39 (92228) | 1.35 | PARITY-OK 0.007935 |
| r3a2 (A) | serial | 62.50 | 1.56 (81914) | 1.55 | PARITY-OK 0.007935 |

Same-statistic comparison (total wall / rounds mean, both arms):

- Per ABBA pair (mean of the pair's two runs): +7.53% / +9.46% /
  +11.15% tok/s — pipelined wins 3 of 3 pairs, and every one of the
  6 B runs is faster than every one of the 6 A runs.
- Overall: A 1.523 ms mean (83,954 tok/s) vs B 1.395 ms mean
  (91,815 tok/s) = +9.36% tok/s (+9.20% lower ms). Median block:
  A 1.520 ms vs B 1.358 ms (-11.9% ms).

Arm-to-arm exactness (direct, not just shared oracle maxdiff): each
run dumped its f16 output (QWEN4_DUMP_Y); all 12 dumps are
bit-identical to the first serial run — np.array_equal True, 0
mismatched elements out of 12 x 128 x 2048 = 3,145,728, max abs diff
0.0. Oracle maxdiff 0.007935 on every run, both arms.

## Tests

- `python3 -m py_compile` on both edited files: OK.
- `python3 -m pytest tests/test_session_wide_block.py
  tests/test_verify_batch_k.py tests/test_ane_direct.py -q`: 15 passed
  (7 new CPU-only dispatch-flag tests: --pipeline default,
  --no-pipeline opt-out, explicit --pipeline, --matvec serial
  fallback, explicit --pipeline --matvec SystemExit, --pipeline
  --no-pipeline conflict SystemExit, --no-pipeline --matvec serial).
- Both drivers' built-in fp64-oracle parity gates: PARITY-OK in every
  ABBA run above.
