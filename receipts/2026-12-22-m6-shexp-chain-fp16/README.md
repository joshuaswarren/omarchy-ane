# M6 shexp chain: layers after the first computed inf; fixed at no cost. Pinning the submitters gains nothing

`tools/ane_shexp_layer.py` feeds each layer's output into the next one. `Layer.run` returns fp32, but the tiles read their
input surface as fp16, so every layer after the first received raw fp32 bytes. The #903 receipt noted this and left it.
`Layer.run` now casts its input to fp16.

A second question was tested in the same run: does the bench lose time because it does not pin its submitting threads?
It does not, so no pin is added.

## The fix, on the hardware

M6 Mac mini (T8152, two ANEs), kernel 7.3.0-m6-union+, boot `8a74c7bf`, `ane_h18` build-id `179644ff1bdc2629...`. The
fused 4-call packs f8, f8b, f8c and f8d, S=8, seeded input. Output after each chained layer (`scripts/m6_chain_digest.py`):

| layer | main | with the cast |
|---|---|---|
| 0 | `8bc0e0963d98b1d9`, finite | `8bc0e0963d98b1d9`, finite |
| 1 | inf | finite, max 0.546 |
| 2 | inf | finite, max 0.167 |
| 3 | inf | finite, max 0.0192 |

Timings published for multi-layer chains of this bench still describe the same calls: see F against A below. Their
output values past layer 0 were not valid.

## Timing

`scripts/m6_shexp_abba.py`, order A F B S S B F A repeated 4 times, 200 rounds of the 4-layer chain per leg, under
`/var/tmp/ane-run.lock`. ms per layer, median of 8 legs, with the range in brackets.

| arm | ms/layer | samples on fast cores |
|---|---|---|
| A main (`cfc32360`) | 0.920 [0.905, 0.923] | 0.81 |
| F fp16 cast, no pin (`5158d2e2`, `ANE_PIN_FAST=0`) | 0.918 [0.917, 0.925] | 0.81 |
| B fp16 cast and fast-cluster pin (`5158d2e2`) | 0.916 [0.914, 0.920] | 0.83 |
| S as F, held on the slow cluster | 1.090 [1.082, 1.104] | 0.01 |

- The cast costs nothing: F against A is -0.2%.
- The pin gains nothing: B against F is -0.2%. The bar written down before the run was 3%. The scheduler already keeps
  these threads on the fast cores. The pin was removed from the branch after this result. F is the code that ships.
- Pinned and unpinned runs give the same bytes. No engine error was logged.

## What the slow-cluster arm says about the host share

S and B run the same calls at 2.940 and 4.788 GHz. S takes 0.174 ms more per layer at 1.63 times the cycle time. So the
host work that follows the core clock is at most about 0.28 ms per layer, 30% of B. It is a bound and not a measurement:
slow cores also do less work per cycle, which would make the true figure smaller.

The phase probe in the #903 receipt puts all host time at about 0.33 ms per layer (164 us per call, two serial phases).
Both figures fit one cause: the driver hashes the whole 524288-byte output surface inside every call, and the host asks
for 16384 of those bytes. #904 adds a flag that skips the hash. No change on the userspace side can hide it, because the
driver holds the engine's lock until it is done.

Two ways around it are closed:

- Declaring a smaller output surface. The engine writes 64 bytes per element, so 8 x 1024 elements need all 524288 bytes.
  An undersized surface has already overwritten host memory on this machine (#677).
- The #904 module staged on this machine. It was built with `CONFIG_NR_CPUS=64` and without `CONFIG_SLAB_BUCKETS`; the
  running kernel has 4096 and has it set (`receipts/2026-12-11-m6-h18-res160-ceiling`). `call_multi` allocates with
  `kvmalloc`, whose argument list differs between the two, so the first call would be expected to fault. It was not loaded.

## Reproduce

As root, under the lock, with the f8 packs in `/lib/firmware`:

```
m6_chain_digest.py TREE 0 spec-f8.json spec-f8b.json spec-f8c.json spec-f8d.json
m6_shexp_abba.py BASE_TREE NEW_TREE OUT.json --spec spec-f8.json spec-f8b.json spec-f8c.json spec-f8d.json
```

The B and S arms need the tree at `5158d2e2`, which still had the pin.
