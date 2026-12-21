# M6 shexp layer: pooled workers in the per-phase engine pairs recover ~10% of layer wall

Question: `ane_shexp_layer.Layer.run` spends ~2 ms of each ~8.2 ms dual-ANE layer pass on host time
between the serial per-engine calls. A pre-marshal pipeline was already measured a wash (-2.6%).
Phase timing puts ~1.0 ms of the residue in four fresh `threading.Thread` spawns per layer
(~250 us each on this box) plus ~0.45 ms in the `silu(g) * u` host step. Does running each phase's
engine-1 leg on the existing `ane_wavefront` worker pool (and fusing the silu multiply) cut the
layer wall, bit-identically?

Answer: yes, on this boot. A 12-leg matched ABBA on the real 48-tile H18 layer pack
(`spec-q4sx8.json`, S=8, `--rounds 20` per leg) gives us/token-in-layer medians of ~1057 us with
fresh threads and ~950 us pooled - a ~10.1% median layer-wall win, with every pooled leg below
every baseline leg in each ABBA pair. The layer output is byte-identical to the baseline module's
(`array_equal` on real hardware, plus the FakeDev orchestration suite). `ANE_WAVEFRONT_POOL=0`
restores the old fresh-thread behaviour for A/B (1220 us/token on the leg measured - the pool also
helps baseline noise, but the kill switch keeps the reference path).

The change adds `ane_wavefront.run_paired(legs)` - two `(fn, args)` legs, the first on a pooled
worker, the second inline, exceptions collected and re-raised after both legs settle - and makes
`Layer.run` use it for all three phases (gu or gate+up, then down). The guard wrapper is required:
an exception escaping a worker's fn kills its daemon thread, and a dead worker released to the
pool deadlocks the next acquire; `run_paired` owns that invariant next to the pool itself.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: accel0 + accel1) |
| kernel | 7.3.0-m6-union+ |
| boot | 35cbef7c-1bf7-4646-aee2-fd2a26aeff20 |
| `ane_h18` module | build-id 1bdc2629b2743605cc48fdd60ed7ee8b (loaded module's note, read only) |
| `pmc_floor`, `call_spin_us`, `engine_mask`, `quiet_calls` | 1, 512, 3, Y |
| layer fixture | `packs/spec-q4sx8.json` (real 48-tile 256x256 H18 shexp pack, S=8) |
| bench | `tools/ane_shexp_layer.py --spec packs/spec-q4sx8.json --rounds 20` |

## Numbers

ABBA order per pair is A B B A; us/token-in-layer, lower is better:

| pair | A main | B pooled | B pooled | A main |
|---|---|---|---|---|
| 1 | 1060.6 | 956.0 | 881.3 | 1070.1 |
| 2 | 1091.6 | 947.7 | 952.5 | 1049.2 |
| 3 | 1050.7 | 911.9 | 943.5 | 1053.5 |

Median A ~1057 us, B ~950 us: **-10.1% layer wall** (7.6-7.9 ms/layer pass vs 8.2-8.5 ms).
An earlier scratch-proxy ABBA of the same change read +1.5/+6.6/+5.0% across three 24-leg replicates;
the shipped-code run above is the evidence of record.

Bit-exactness: `bitexact2.py` ran `Layer.run` on the same x8 with the merged-main module and the
patched module in separate processes (resident nodes are single-open) - `cmp` on the two [8,2048]
fp32 outputs is identical. `tools/test_ane_shexp_layer.py` (17 FakeDev tests) and
`tests/test_ane_parallel_retain.py` (10 pytest tests) pass on the branch.

## What is next, in order

1. The remaining ~1.5-2 ms/layer host residual is ioctl-return latency in the 24 serial
   calls/engine plus the down-phase join - `callm` burst submission is the lever, still
   kernel-blocked (the loaded module has no `callm` verb).
2. The silu host step (~0.45 ms/layer) could move to a small ANE elementwise program if a
   fixed-point-friendly variant exists; the fused multiply already recovered its allocation
   overhead.
