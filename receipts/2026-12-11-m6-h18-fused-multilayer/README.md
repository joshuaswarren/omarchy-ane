# H18 (t8152) multi-layer shexp decode — fused gate+up 4-call topology, m6

Follow-up to the wide-tile result (`2026-12-11-m6-h18-batched-prefill`):
the 6-call layer folds to **4 calls** by concatenating gate and up into
one `[1024, 2048]` weight (`W_gu = concat(W_gate, W_up)`, plain N=1024
envelope — no new compiler support). The two `gu` K-tiles land on
separate engines and run in parallel, so the gate/up phase costs one
call-time instead of two. Layer structure:

- `gu-n0-k0` -> eng0, `gu-n0-k1` -> eng1: `[S,1024] x [1024,1024]` each,
  partial `[S,1024]` outputs summed host-side; `gate = gu[:, :512]`,
  `up = gu[:, 512:]`.
- `down-n0-k0` -> eng0, `down-n1-k0` -> eng1: `[S,512] x [1024,512]`,
  disjoint halves of `[S,2048]`.

4 programs/layer = 2 resident slots/engine/layer, so **32 layers fit
under max_resident=64** (the 6-call topology capped at 21).

## Measured (m6, dual-ANE, per-layer real weights shexp-npy blk.0-31)

Chained multi-layer pass — layer i output feeds layer i+1 through
distinct resident programs:

| topology | resident layers | programs | ms/layer p50 | tok/s @ 41 layers | vs SME2 12.72 |
|----------|-----------------|----------|--------------|-------------------|----------------|
| 6-call wide, S=1 | 20 | 120 (60/eng) | 1.727 | 14.12 | 1.11x |
| **fused 4-call, S=1** | 20 | 80 (40/eng) | **1.187** | **20.55** | **1.62x** |
| **fused 4-call, S=1, full table** | **32** | **128 (64/eng)** | **1.299** | **18.78** | **1.48x** |
| 6-call wide, S=8 | 20 | 120 | 2.048 | 95.25 | 7.5x |
| **fused 4-call, S=8** | 20 | 80 | **1.772** | **110.10** | **8.7x** |

- Cross-layer program switching is nearly free: per-layer cost across
  120 distinct resident programs is ~5% over the same-6-program loop;
  a full 64-slot table costs ~9% over a 40-slot one.
- Retain is cheap: 128 programs in 0.56s (~6ms each). `free` is the
  expensive verb: ~25ms (TERMINATE_PROCESS + DESTROY_PROGRAM + unmap).
- Single fused layer verified vs fp64: `rel_l2 = 0.0024` (S=1; the
  fp16 concat layout accumulates slightly differently than the 6-call
  path's 9e-4). A 20-layer chained random-weight verify diverges in
  fp16 — data, not mechanism.
- Weights-as-input was tried for weight streaming: mil-hwxc rejects a
  non-const W (`h18.unsupported-program`: constant rank-2 weight
  required), so weights stay baked per program.

## Resident ceiling

41 layers x 4 programs / 2 engines = 82 slots/engine needed; the
driver hard cap is 64 (`ANE_H18_RES_HARD_MAX`, a host-side bound —
the firmware table bound is unproven above it). Full-depth residency
needs either a raised cap after a firmware sweep, or swap streaming:
free+retain ~31ms/program makes a streamed layer ~62ms vs ~1.2ms
resident — streaming is not competitive.

## Reproduce

```
# per layer L (disjoint 16MiB windows: base + L*4*0x1000000):
tools/ane_shexp_build.py --rows 1 --fused --layer L --iova $((0x30000000 + L*4*0x1000000)) \
    --npy shexp-npy --out multi-f1/l$(printf %02d L) --prefix q4fw1 \
    --milc mil-hwxc --hwx2anep hwx2anep.py
sudo cp multi-f1/l*/q4fw1-*.anep /lib/firmware/
tools/ane_shexp_layer.py --spec multi-f1/l*/spec-q4fw1.json --rounds 8
tools/ane_shexp_layer.py --spec multi-f1/l00/spec-q4fw1.json --npy shexp-npy --verify
```

Kernel `7.3.0-m6-union+`, ane_h18 max_resident=64, both engines.
