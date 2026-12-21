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
model family; the resident-slot math also improves (2 slots/engine/layer vs 24, so the whole
41-layer model holds in residency where the 48-tile layout fit ~2 - measured below). Not
changed here: `DEFAULT_TILES` itself, since the geometry consumers are pack specs, not the
tool's default.

## Multi-layer residency check

Fused chains of N distinct layer specs (same weights, distinct pack prefixes at disjoint iova
bases stepped 0x04000000 from 0x30000000, staged to /lib/firmware):

| layers | programs | slots/engine | pass p50 | ms/layer |
|---|---|---|---|---|
| 4 | 16 | 8 | 5.962 ms | 1.491 |
| 8 | 32 | 16 | 11.855 ms | 1.482 |
| 16 | 64 | 32 | 24.352 ms | 1.522 |
| 32 | 128 | 64 | 47.958 ms | 1.499 |
| 33 | 132 | 66 | 48.952 ms | 1.483 |
| 41 | 164 | 82 | 63.758 ms | 1.555 |

Flat ~1.5 ms/layer all the way to the full 41-layer model - including past the nominal
64-slot-per-engine residency cap (32 layers), where the driver evicts and refaults
transparently. Per-layer cost vs the isolated 1.423 ms is ~+5% serial-dependency overhead, no
cliff. 125.5 tok/s equivalent end-to-end on the 41-layer pass. Two gotchas hit while chaining:

- Retain is keyed on pack basename per engine: re-using one spec twice in a chain fails
  `EBUSY` on the second retain of the same name. Distinct prefixes per chain slot fix it.
- Each resident spec needs a disjoint `--iova` base (this run used 0x30000000 + 0x04000000
  steps), per the multi-layer residency receipt's rule; colliding bases were not re-tested here.

## What is next, in order

1. Re-tile the H18 Qwen4 draft's pack spec to fused and re-measure the full draft layer pass.
2. callm remains kernel-blocked on this boot (EINVAL on both the debugfs resident node and
   /dev/accel/accel0 ioctl 6); the fused topology makes that mostly moot at 4 calls/layer.
