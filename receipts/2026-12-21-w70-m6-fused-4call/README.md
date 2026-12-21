# M6 shexp layer: the fused 4-call topology is 5.3x faster than the default 48-tile layout on identical weights

Question: after pooling the shexp layer's per-phase workers (#901) the pass is ~93% ioctl-bound -
24 serial calls per engine per layer of ~286 us each against a 7.4 ms wall. The builder already
offers `--fused` (one [1024,2048] gu tile pair + two [1024,512] down tiles = 4 programs/layer,
proven multi-layer in receipts/2026-12-11-m6-h18-fused-multilayer). How much of the 48-tile
default's wall is per-call fixed cost? A matched same-boot ABBA, fused vs default, identical
layer-0 weights, S=8.

Answer: nearly all of it. Fused runs **1.42 ms/layer** (p50 20 rounds, 137-140 tok/s at 41 model
layers) against **7.4-7.7 ms/layer** for the 48-tile pack (25.5-25.9 tok/s): **5.3x**, and the
fused pass verifies rel_l2=0.0025 vs the fp64 npy reference. The default layout's per-call fixed
cost (~250-290 us submission+launch per ioctl) is the whole game: fused spends it 4 times, the
48-tile pack spends it 48 times.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: accel0 + accel1) |
| kernel | 7.3.0-m6-union+ |
| boot | 35cbef7c-1bf7-4646-aee2-fd2a26aeff20 |
| `ane_h18` module | build-id 1bdc2629b2743605cc48fdd60ed7ee8b |
| bench | `tools/ane_shexp_layer.py --spec <spec> --rounds 20` on the w70 pooled-worker head |
| baseline spec | `spec-q4sx8.json` - default 48-tile 256x256 layout, S=8 |
| fused spec | built this boot: `ane_shexp_build.py --rows 8 --fused --prefix f8` over the same layer-0 npy weights, 4 programs |

## Numbers

Interleaved ABBA legs (us/token-in-layer, lower is better):

| leg | 48-tile | fused |
|---|---|---|
| 1 | 952.3 | 188.6 |
| 2 | 957.3 | 174.0 |

Standalone 20-round legs: fused p50 1.423 ms/layer; 48-tile p50 7.05-7.43 ms/layer.

Correctness: `ane_shexp_layer.py --spec packs-fused/spec-f8.json --verify --npy npy-l0 --layer 0`
-> rel_l2=0.002507 vs the fp64 reference.

## What it means

Any path minting shexp layer packs with the default 48-tile geometry pays ~5x the layer wall it
needs to. `--fused` (or any wider `--tiles` envelope member) should be the mint default for this
model family; the resident-slot math also improves (2 slots/engine/layer vs 24, so multi-layer
residency goes from ~2 layers to ~32). Not changed here: `DEFAULT_TILES` itself, since the
geometry consumers are pack specs, not the tool's default.

## Multi-layer residency check

A 4-layer fused chain (same weights, distinct pack prefixes f8/f8b/f8c/f8d at disjoint iova
bases, staged to /lib/firmware): 16 programs retained in 0.1 s, 20-round pass p50 **5.962 ms**
-> **1.491 ms/layer**, 130.9 tok/s at 41 model layers. Per-layer cost vs the isolated 1.423 ms
is +5% - serial layer dependency, no cliff. Two gotchas hit while chaining:

- Retain is keyed on pack basename per engine: re-using one spec twice in a chain fails
  `EBUSY` on the second retain of the same name. Distinct prefixes per chain slot fix it.
- Each resident spec needs a disjoint `--iova` base (this run used 0x30000000 + 0x04000000
  steps), per the multi-layer residency receipt's rule; colliding bases were not re-tested here.

## What is next, in order

1. Re-tile the H18 Qwen4 draft's pack spec to fused and re-measure the full draft layer pass.
2. callm remains kernel-blocked on this boot (EINVAL on both the debugfs resident node and
   /dev/accel/accel0 ioctl 6); the fused topology makes that mostly moot at 4 calls/layer.
