# qwen4 envelope prefill: zero-copy surfaces + NEON renorm

Date: 2026-12-05. Owner lane: w70. Bench host: m1max-host (Arch Linux
ARM, kernel 7.3.0-2-20261110.1-lab-ARCH, python 3.14, numpy 2.5.5,
cc gcc 16.1.1 `-O3 -mcpu=native`). Base: `f8a61526` (#660 merged).

## What

Two host-side cuts to `tools/qwen4/`'s 2-eval envelope prefill path:

1. `ane_direct.Prog.src_view/dst_view` — numpy views over the
   driver-mmapped tile channels (`ane_nn.chans[bind.src/dst[pos]].map`,
   offsets pinned to libane/ane.h). With views resolved, `session_prefill`
   runs each block "direct": the silu·mul bridge reads gu's output
   channel and writes dn's input channel in place, the layer-boundary
   renorm writes gu's input channel directly, and every send/read
   staging op in the pipelined scheduler becomes a DAG no-op. All
   ~5.5 MB/block-layer of `__ane_send`/`__ane_read` memcpys disappear.
   A pack whose declared surface size differs from the logical tensor
   falls back to the staged path per block.
2. `rmsnorm_bridge.c` — NEON fp16→fp32 rms-norm for the products → xin
   feedback edge (same loader pattern as `swiglu_bridge.c`,
   `RMSNORM_BRIDGE_SO` override). 0.244 ms vs ~0.8 ms numpy at
   [512,2048] (1,048,576 fp16 elements, measured on the M1 Max bench
   host). Parity vs the numpy fp32 renorm is <= 1 fp16 ulp, not
   bit-identical: the NEON lane-wise accumulation orders adds
   differently than numpy's pairwise reduction (measured max diff
   0.001953 at |x| ~ 2). The direct-vs-staged byte-equality test
   asserts identity for a single renorm implementation per run; it
   does not bridge-vs-numpy compare.

## Matched ABBA (same window, interleaved, shared-ANE host load ~3)

S=512, layers=4, wall ms per layer (device ~1.94):

| run | L0 | L1 | L2 | L3 |
| --- | --- | --- | --- | --- |
| f8a6152 (staged+numpy) | 3.66 / 3.46 | 3.66 / 3.53 | 3.60 / 3.50 | 2.39 / 2.36 |
| this PR | 2.38 / 2.40 | 2.38 / 2.39 | 2.38 / 2.38 | 2.19 / 2.13 |

S=1024 (512+512 blocks), layers=4:

| run | L0 | L1 | L2 | L3 |
| --- | --- | --- | --- | --- |
| f8a6152 | 5.89 | 5.37 | 5.46 | 4.08 |
| this PR | 4.45 / 4.28 | 3.82 / 3.91 | 3.90 / 3.92 | 3.67 / 4.00 |

tok/s: 512-token block 140–148k → **213–240k** (renorm layers ~35% faster
wall); S=1024 174–251k → **239–279k**. Device span is unchanged (~1.94 ms
per 512-row block) — the win is pure host overhead removal; remaining
host tax is ~0.4 ms (bridge + scheduler gaps) above the ~1.95 ms device
floor (~260k tok/s ceiling per block).

One 848 ms layer outlier appeared in a single pass — a co-tenant lane's
`ane-run` job held the device concurrently (the run lock only serializes
this repo's drivers); a clean rerun showed no outlier.

## Correctness

- `--oracle` real-weight check on m1max-host, direct path, layers=2:
  `ORACLE-OK all 512 rows maxdiff 0.03938 (tol 0.780)`.
- `tests/test_session_prefill.py` (host, no device):
  `test_pipelined_scheduler_direct_products` — views mode realizes the
  same dataflow; `test_pipelined_direct_staged_parity` — direct vs
  staged produce byte-identical products/layer1;
  `test_rmsnorm_bridge_{off_disables,bad_path_falls_back,numeric_parity}`
  — loader contract + 1-ulp parity where NEON builds (skipped on x86).
  Suite: all host checks pass.
- Fallback exercised: blocks keep the staged send/read path whenever
  `src_view`/`dst_view` raise (size mismatch or absent method).

## Files

- `tools/qwen4/ane_direct.py` — `_chan_map`, `src_view`, `dst_view`.
- `tools/qwen4/rmsnorm_bridge.c` — NEON renorm (new).
- `tools/qwen4/session_prefill.py` — `_load_bridge` generic loader
  (swiglu/rmsnorm share it), per-block direct views, no-op staging ops,
  NEON renorm in `finish`.
- `tests/test_session_prefill.py` — direct/staged parity coverage.
