# H13 MLP session: chained vs host-round-trip transport — matched ABBA at 1 and 8 blocks

Date: 2026-12-12. Bench host: 16-inch M1 Max (T6001, H13 die), kernel
`7.3.0-6-2-egpu-ARCH`, python3 + numpy.
Session binary: `tools/ane-session` sha256 `680dff45…` (w7z build, 2026-12-04).
Driver: `tools/qwen4/session_mlp.py` sha256 `ec10e584…`; harness
`session_mlp_abba.sh` sha256 `7cd31015…` (4-leg ABBA, R=25, median of
passes 2..24, bit-exact check on the last four down tiles).
Packs: `mm_gate`/`mm_up`/`silu_mul`/`mm_down` (Qwen4-35B-A3B
shared-expert H13 packs, 20 programs/block). Input `x.npy` sha256
`5b4c6c18…`. ANE device `/dev/accel/accel0` under
`/var/tmp/ane-run.lock`.

## What

One MLP block = 20 ANE programs (gate 7 + up 7 + silu_mul 2 + down 4).
Two transports for the intra-block edges:

- **A `--no-link`** — every intermediate tile round-trips the host pipe.
- **B `--chain`** — all edges device-carried (LINK borrows); the whole
  block is one CHAIN command = one pipe round-trip.

## Results

Blocks=1 (decode shape), 2026-12-12T02:59-06:00:

| leg | mode | wall med ms | device med ms |
|---|---|---:|---:|
| A | no-link | 2.91 | 2.331 |
| B | chain | 2.47 | 2.372 |

Chain saves **15.1% wall**; bit-exact.

Blocks=8 (prefill-depth batched FFN), 2026-12-12T03:02-06:00:

| leg | mode | wall med ms | device med ms | host overhead ms |
|---|---|---:|---:|---:|
| A | no-link | 41.08 | 19.241 | 21.8 (53%) |
| B | chain | 19.03 | 18.694 | 0.34 |

Chain saves **53.7% wall** (2.16x throughput); bit-exact.

## Interpretation

- The host transport tax scales with programs-per-pass: ~0.44 ms at
  20 programs (1 block), ~21.8 ms at 160 programs (8 blocks)
  (~0.14 ms/edge) — all of it removed by CHAIN.
- After chaining, the residual wall is device-side: ~18.7 ms per
  8-block pass = ~2.34 ms/block = ~117 us/program. `cmd_chain` runs
  `call_one` serially (`tools/ane-session.c`), so independent programs
  (the four matvec slices; gate vs up) never overlap. That serialized
  exec + per-program submit latency is the next structural wall.
- Device medians agree within noise across modes (2.331 vs 2.372 at
  b1; 19.241 vs 18.694 at b8): the win is transport elimination, not
  faster kernels — outputs are bit-identical.
- Note: the 2026-12-08 qwen4-chain40 receipt measured ~1.36 ms/block
  wall chained at 40 blocks on `v2base` packs vs ~2.38 ms/block
  chained here on the `mm_*` packs — pack generation and tile shapes
  differ; not a like-for-like block cost.

## Commands

    bash session_mlp_abba.sh 1   # A=--no-link B=--chain, R=25, b1
    bash session_mlp_abba.sh 8   # same, --blocks 8

Raw legs: /tmp/mlp_abba_b{1,8}_{A,B}.json + .out on the bench host;
run receipt `~/scratch/w70-jw16/w70-mlp-chain-b8/ab.log` (idle-guard
ticket sha256 3c8c4d94…, queue position 10 at append).
