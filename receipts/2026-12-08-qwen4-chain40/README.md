# qwen4 session_mlp_plan: 40-block chained draft-cost measurement

Date: 2026-12-08. Bench host: 16-inch M1 Max (T6001, H13),
kernel `7.3.0-2-20261110.1-lab-ARCH`, python 3.14.10, numpy.
Driver: `tools/qwen4/session_mlp_plan.py`; session binary
`tools/ane-session` sha256 `936d5d17…` (built at `4e1e49d`, #651).
Packs: dimension-true v2 (`v2base`: mm_gate/mm_up/silu_mul/mm_down),
real Qwen4-35B-A3B shared-expert weights.

## What

The first 40-block chained run — one "block" is one layer's
shared-expert MLP (20 programs: mm_gate 7, mm_up 7, silu_mul 2,
mm_down 4). 40 blocks = a full 40-layer hybrid stack's ANE portion,
the decode-shape cost that bounds an ANE draft leg for Spec-Fabric.
Beyond 12 blocks the driver splits into <=12-block PLAN session
spans (4 spans here); each span boundary carries the four down tiles
over the host pipe once per round.

    session_mlp_plan.py tools/ane-session v2base x.npy \
        --blocks 40 --chain --oracle . --rounds 5 \
        --stamps w93-b40-stamps.json --save-out w93-b40-out.f16

## Results

`--chain` (one CHAIN command per block — 40 calls across the 4
session spans), 5 passes:

| pass | wall ms | device ms | ms/block (wall) |
|---|---:|---:|---:|
| 0 | 52.71 | 50.242 | 1.32 |
| 1 | 54.85 | 52.067 | 1.37 |
| 2 | 55.93 | 53.196 | 1.40 |
| 3 | 53.70 | 51.816 | 1.34 |
| 4 | 53.13 | 51.139 | 1.33 |

`--link` (borrows wired, per-program calls), 3 passes: wall
60.76 / 57.24 / 61.19 ms, device 51.743 / 50.372 / 53.152 ms
(~1.43-1.53 ms/block wall).

- **~1.36 ms/block at 40 blocks** — scaling stays linear from the
  16-block run (21.69 ms, 1.356 ms/block). 1048 borrows wired
  (760 PLAN + 288 seam LINKs) across 4 session spans.
- Wall-device gap ~1.6-4.5 ms is aggregate host-side overhead: 40
  per-block `chain()` calls' Python/pipe cost plus the three
  span-boundary tile carries. This run does not isolate the
  boundary-hop share; a dedicated seam probe is needed to price the
  ANE->host hop that a draft->verify handoff would pay.
- Chain saves ~4.5-5.3 ms wall vs link over 40 blocks — the
  per-call dispatch overhead of 800 per-program `call()` round-trips
  vs 40 per-block `chain()` round-trips (~0.11 ms/block).
- **Numerics: `oracle(40 blocks): maxdiff 0.00000`** — fp16 reaches
  its fixed point; output saved (`/tmp/w93-b40-out.f16`, 131072 B).

## Draft-leg reading

At ~1.36 ms/layer, a 40-layer shared-expert ANE offload costs
~53 ms/token device-bound — the ANE is a per-layer accelerator
(1.8x over GPU on this dense MLP shape), not a standalone draft
engine at this tile granularity. The Spec-Fabric ANE leg's ROI is
offloading the shared expert inside a GPU decode. The per-block
chain-call overhead (~40-110 us beyond device time) includes the
boundary carries; isolating the draft->verify handoff cost needs a
dedicated seam probe.
