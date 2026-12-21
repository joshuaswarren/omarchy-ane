# M6 shexp layer: per-tile engine filter in matvec un-strands the fused gu phase (-37% layer wall)

Question: the fused 4-call topology splits the gu weight's two K-tiles across
accel0/accel1 so the gu phase should cost one call (~470 us), yet phase timing on
the 4-layer chain shows ~940 us - two serial calls. `Layer.matvec` filters tiles
by engine twice: an n-block-row check on the `k0` tile's engine, then an inner
loop that calls `nodes[e]` for every k-tile with no engine check. For the fused
gu topology the row check passes only on the engine-0 leg (k0 lives there), and
the inner loop then submits BOTH k-tiles from that one leg - engine-1's leg
finds the row skipped and idles. Does filtering per tile restore the intended
one-call-per-engine gu phase, bit-identically?

Answer: yes. Matched ABBA on the real 4-layer fused chain (same weights, distinct
pack prefixes f8/f8b/f8c/f8d at disjoint iova bases, S=8, `--rounds 25` per leg,
nice -n 10 under the machine lock) gives 1.494 ms/layer at base vs 0.941 ms/layer
patched - a 37.0% layer-wall win, ~208 tok/s equivalent at 41 model layers vs
130.9 before. Layer output is byte-identical (`array_equal` on the [8,2048] fp32
down projection, separate processes), `--verify` rel_l2 is unchanged at 0.002507,
and the 48-tile `spec-q4sx8` control is flat (8.75 vs 8.80 ms/layer, inside noise).

Phase probe (device latency_ns vs host wall per call_multi, 480 calls): call wall
p50 461.9 us vs device 298.0 us (~164 us host marshal per call); gu phase
941.9 us/layer = two serial calls, host middle 16.5 us/layer, down phase 535.2
us/layer (genuinely parallel - one call per engine). After the fix the gu phase
costs one call like down does.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: accel0 + accel1) |
| kernel | 7.3.0-m6-union+ |
| boot | 35cbef7c-1bf7-4646-aee2-fd2a26aeff20 |
| `ane_h18` module | build-id 1bdc2629b2743605cc48fdd60ed7ee8b |
| `pmc_floor`, `call_spin_us`, `engine_mask`, `quiet_calls` | 1, 512, 3, Y |
| bench | `tools/ane_shexp_layer.py --spec spec-f8{,b,c,d}.json --rounds 25` |
| packs | fused 4-call, `gu=[1,2,1024,1024]`, `down=[2,1,1024,512]`, S=8 |

## Numbers

ABBA order per replicate is A B B A; ms/layer, lower is better:

| rep | A base | B patched | B patched | A base |
|---|---|---|---|---|
| 1 | 1.372 | 0.973 | 0.932 | 1.496 |
| 2 | 1.455 | 1.077 | 0.924 | 1.506 |
| 3 | 1.494 | 0.924 | 0.941 | 1.494 |

Median A 1.494, B 0.941 ms/layer: **-37.0%**. Every patched leg sits below
every base leg in reps 1 and 3; rep 2's first B (1.077) still beats all but one
base leg - scheduler noise on the first pooled wake, not a regression trend.

48-tile control (`packs/spec-q4sx8.json`, the real H18 layer pack, S=8,
`--rounds 20`, same ABBA): base legs 8.753/8.995/8.937/8.041/8.751/8.672 vs
patched 8.740/8.734/8.803/8.799/8.997/8.836 ms/layer - medians 8.75 vs 8.80,
inside run-to-run noise. The per-tile filter is call-for-call identical on
topologies whose n-block rows never mix engines.

## Bit-exactness and tests

- `dump_layer.py` ran `Layer.run` on the same seeded x8 with the base and
  patched modules in separate processes (resident nodes are single-open):
  `np.array_equal` on the two [8,2048] fp32 outputs is True - bitwise
  identical, not just within tolerance. (The gu partial sums reorder across
  the parts[] add, but each engine's tile set is unchanged and the fp16
  outputs feeding `+=` are deterministic.)
- `--verify --npy npy-l0 --layer 0` on the patched module: rel_l2=0.002507,
  the same figure the fused-4call receipt recorded.
- `tools/test_ane_shexp_layer.py` gains
  `test_gu_legs_each_call_only_their_engines_tiles`: it fails on the base
  code (engine-0 leg submits both gu tiles) and passes patched. Full suite:
  18/18 unittest cases OK; `tests/test_ane_parallel_retain.py` +
  `tests/test_ane_run_paired.py` 23/23 pytest pass.

## What is next, in order

1. The remaining ~164 us/call host marshal (tobytes + pin + ioctl + copy-back)
   is now the largest per-call residual; a pinned-buffer reuse path in
   `ane_chain._call_multi_io` is the next lever if a clean ABI-safe version
   exists.
2. `callm` burst submission stays kernel-blocked on this boot (debugfs
   resident EINVAL, accel ioctl 6 rejected) - unchanged from the w70 receipt.
3. The chained multi-layer bench feeds layer i's fp32 `d` into layer i+1's
   fp16-expecting gu input (RuntimeWarnings, garbage values past layer 0).
   Timing is unaffected but `--verify` on multi-spec chains cannot pass as
   written; a one-line `astype(np.float16)` at the layer boundary would make
   chained verify meaningful. Left out of this PR to keep it single-purpose.
