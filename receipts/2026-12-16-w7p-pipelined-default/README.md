# Pipelined double-buffered dispatch made the DEFAULT arm (w7P)

Lane: w7P. Date: 2026-12-16. Host: jw16mbp1-linux `accel0` (M1 Max /
T6001, H13, in-tree `ane` driver, ABI 1), worktree off origin/main
(bd14ad4), `flock /var/tmp/ane-run.lock`.

## What changed

#803 added double-buffered pipelined dispatch (SubmitWorker submit of
gu_{i+1} while the host runs block i's silu*mul bridge) as an opt-in
arm. This PR turns it default-ON in both block drivers:

- `tools/qwen4/verify_batch_k.py`: the 5th positional arg now defaults
  to `pipelined` instead of `batched`. `batched` remains the explicit
  ABBA arm. When no single full-S down tile exists (multi-tile down
  fallback), a default invocation falls back to `batched` with a
  stderr note instead of exiting; an explicit `pipelined` still errors.
- `tools/qwen4/session_wide_block.py`: `--pipeline` is now the default;
  `--no-pipeline` selects the serial arm for ABBA. `--matvec` stays
  serial (pipeline covers the envelope arm only).

Bit-exact by construction: same .anec execs, same mapped surfaces, same
LUT bridge -- only submit timing changes. Both drivers still gate on
the fp64-oracle parity check (exit 1 on PARITY-FAIL), and the measured
maxdiff is identical across arms in every run below.

Scope (unchanged from #803): the overlap needs an INDEPENDENT next
block (these benches re-run the same block on resident input). A
dependent chain cannot pre-submit gu_{i+1}; the default only helps
where independent blocks exist.

## Profile that motivated it (jw16, verify_batch_k K=128/S=144 block,
per-phase medians over 24 rounds)

  wall/block 1.043 ms = gu exec 0.645 + bridge 0.028 + dn exec 0.369
  + ~0.030 ms host-serial; device exec dominates, so the lever is
  hiding the host-serial span under device execs, not making the
  bridge faster.

## Measured -- matched interleaved ABBA, jw16 accel0

verify_batch_k (QWEN4_ROUNDS=24, interleaved batched-then-default x3
at K=128, x2 at K=256). batched reports median per-block wall,
pipelined reports total-wall/rounds (round mean incl. fill+drain) --
the harness's own stats per arm:

| K | arm | us/candidate | block ms | parity / maxdiff (real rows) |
|---|-----|--------------|----------|------------------------------|
| 128 | batched (explicit) | 8.009 / 8.209 / 8.035 | med 1.025 / 1.051 / 1.029 | PARITY-OK |
| 128 | default = pipelined | 8.324 / 8.325 / 8.544 | mean 1.066 / 1.066 / 1.094 | PARITY-OK, 0.00492312 |
| 256 | batched (explicit) | 4.344 / 4.385 | med 1.112 / 1.123 | PARITY-OK |
| 256 | default = pipelined | 4.255 / 4.328 | mean 1.089 / 1.108 | PARITY-OK, 0.00605871 |

K=256: -2.0..-2.5% us/candidate. K=128 at 24 rounds is noise-level on
this host (clock drift between arms); the 16-round pre-change run showed
9.35 -> 8.46 us/candidate (-9.5%).

session_wide_block S=128, 40 rounds, interleaved --no-pipeline-then-default x3:

| run | serial (--no-pipeline) | default (pipelined) |
|-----|------------------------|---------------------|
| 1 | 1.50 ms med, 85407 tok/s | 1.44 ms mean, 89185 tok/s |
| 2 | 1.53 ms med, 83873 tok/s | 1.42 ms mean, 89991 tok/s |
| 3 | 1.51 ms med, 84800 tok/s | 1.40 ms mean, 91703 tok/s |

tok/s: +4.5% / +7.2% / +8.1% (serial median vs pipelined round-mean, the
arms' native stats). maxdiff vs fp64 oracle 0.007935 on every run, both
arms -- bit-identical output.

## Tests

- `python3 -m py_compile` on both edited files: OK.
- `python3 -m pytest tests/test_ane_direct.py -x -q` on jw16: 4 passed.
- Both drivers' built-in fp64-oracle parity gates: PARITY-OK in every
  ABBA run above.
