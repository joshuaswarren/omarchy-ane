# jwm1 (T8103) live accel0 verification of the #810/#811/#812 default stack — clears the jwm1 idle debt for RSI-1 #12799

Lane: vibe-jwm1-live. Date: 2026-12-16. Host: jwm1 = Apple MacBook Pro
13-inch M1 2020 (T8103, 16 GB) running Asahi Arch 7.3.0-6-1-ARCH, stock
in-tree `ane` driver, live `/dev/accel0` (accel minor 0, ABI 1).
Worktree off origin/main adab1ba8 (#812 single-flush/0-alloc
ane-session head), deployed to jwm1 as `~/qwen4-ane/src-live` and built
there (`libane/libane.so`, `tools/ane-session`, aarch64); benchmark
scripts from origin/main copied to `~/qwen4-ane`. All runs under
`flock /var/tmp/ane-run.lock`. Zero CoreSight/pmgr access anywhere.

## Profiling: the #1 wall-clock bottleneck on base M1 ANE

Serial split at S=128 on the default covering lean rung (envpack_guN144 /
envpack_downK144, 144 rows, 16 pad rows), 60-round medians on jwm1 accel0:

    gu exec 0.236 ms | host silu*mul bridge 0.090 ms | dn exec 0.174 ms
    -> serial block wall 0.504 ms; device-sum 0.41 ms = 81% of wall

The single largest span is the gu envelope exec (constants stream +
compute at 144 rows; guN144 .anec carries 4.2 MB constants vs the fat
envpack_gu128's 8.4 MB). The lean rung is already the default (#811) and
beats the fat exact-128 pack on jwm1 (below). The envelope matvec table
floor is 144 rows (mil-hwxc H13 `apple-parity-matvec` covers S in
{144..512}; minting guN128 falls back to a 7168-artifact enumeration, so a
lean-128 rung is not available). Bridge cost is hidden under device work
by the default double-buffered pipeline (#808): skipping the bridge
entirely in the pipelined arm moves wall only within noise (0.39-0.47 vs
0.46-0.48 ms).

Negative results measured on jwm1 (all bit-exactness-preserving
candidates rejected):

- fp32 NEON bridge for the wide block: NOT bit-exact vs the fp64 LUT
  chain -- exhaustive CPU enumeration of all 2^32 (gate,up) fp16 pairs
  gives 264,700 mismatching lanes. The f64 LUT bridge stays.
- depth-3 pipeline (3 gu + 3 dn workers) vs the default depth-2: ABBA x3
  at S=128, +17% wall (0.54 vs 0.46 ms mean) -- depth-2 confirmed optimal
  on T8103 as on T6001.
- multithreaded f64 bridge on jwm1: 8 threads 0.63 ms vs 1 thread
  0.104 ms per 144x1024 pass (box under load) -- no gain.
- verify_batch_k K=128 pipelined arm: +19% us/candidate vs batched on
  jwm1 (4.45 vs 3.74), same regression as jw16 #808 -- stays opt-in.

## Measured — TRUE interleaved ABBA x3 on jwm1 accel0, S=128

`session_wide_block.py ... 128 40 --weights .`, pipelined default both
arms; A B B A | B A A B | A B B A (12 runs, 6 per arm), same statistic
both arms (total wall / rounds mean). A = `--exact-pack` (fat
envpack_gu128/envpack_down128, 8.4 MB constants each), B = default
covering lean rung (envpack_guN144/envpack_downK144). Full log:
`jwm1-s128-pipelined-abba.log`.

| run | arm | mean ms | median ms |
|---|---|---|---|
| r1A1 | exact-128 | 0.97 | 0.72 |
| r1B2 | lean-144 | 0.61 | 0.46 |
| r1B3 | lean-144 | 0.83 | 0.54 |
| r1A4 | exact-128 | 0.79 | 0.74 |
| r2B1 | lean-144 | 0.59 | 0.45 |
| r2A2 | exact-128 | 0.74 | 0.73 |
| r2A3 | exact-128 | 0.72 | 0.67 |
| r2B4 | lean-144 | 0.62 | 0.48 |
| r3A1 | exact-128 | 0.76 | 0.76 |
| r3B2 | lean-144 | 0.52 | 0.50 |
| r3B3 | lean-144 | 0.45 | 0.39 |
| r3A4 | exact-128 | 0.72 | 0.72 |

- Pipelined: A 0.783 ms vs B 0.603 ms mean = **-23.0% block ms
  (+29.9% tok/s)**; B wins 5/6 runs outright. All 12 runs PARITY-OK
  (maxdiff 0.007935). Arm-to-arm bit-exactness: 6x6 final-y dump pairs,
  **0 mismatching lanes**.

Serial arm (paired TRUE serial ABBA: A = `--exact-pack --no-pipeline`,
B = `--no-pipeline`, 60 rounds, re-run 2026-12-16 after the first serial
log was found mixed [arm A missing --no-pipeline]), full log
`jwm1-s128-serial-abba.log`:

- A 0.795 ms vs B 0.582 ms mean = **-26.8% block ms (+36.7% tok/s)**;
  B wins 6/6; device-sum A 0.62-0.78 ms vs B 0.40-0.55 ms per block.
  0 mismatching lanes (6x6 dump pairs), all 12 runs PARITY-OK
  (maxdiff 0.007935).

verify_batch_k K=128 S=auto(144) on jwm1 accel0: batched 3.74 us/candidate
(median block 0.41-0.58 ms, PARITY-OK) vs pipelined 4.45
(`jwm1-vbk-abba.log`) -- batched stays the default arm.

## What changed in this PR

- `tools/qwen4/test_session_wide_block_rung.py` (new): CPU-only unit
  tests for the covering-lean-rung dispatch (`pick_pack_rung`) and the
  bridge width safety guards (`select_bridge`) -- exact-lean preference,
  rung bounds [S, max(144, 2S)] (lower-bound: never r < S), fat
  fallback, QWEN4_DOWN_PACK override + missing-pack errors, and the
  bridge width guards (==1024 non-strided f64, >1024 strided f64s,
  <1024 numpy fallback -- the C kernels always read 1024 lanes/row).
  No device, no libane build (ane_direct stubbed). All pass.
- This receipt: the jwm1 accel0 hardware evidence for the already
  default-ON #810/#811/#812 stack (RSI-1 #12799 debt cleared on real
  T8103 hardware: covering-lean-rung -23%/-27% vs exact-pack, bit-exact).

No dispatch default is changed: profiling shows the merged defaults are
already at the jwm1 wall-clock floor for the S=128 wide block (device-
bound at the 144-row envelope minimum; bridge hidden by the pipelined
default), and every measured alternative is slower or not bit-exact
(above).
