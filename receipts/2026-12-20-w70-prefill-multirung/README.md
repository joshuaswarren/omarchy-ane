# session_prefill multi-rung partitions: rows=300 [256,64] vs [160,144] — -13% wall, -14% device-sum

Follow-up to `2026-12-20-w70-envpack-s128-lean` (merged as #890).
With rungs 32/64/96/128 in `ENVELOPE_ROWS`, `envelope_partition`
changes its pick for every prompt length that needed a padded
megatile tail. On m1max-host the differing bands are rows 257-320
(`[224,64]` / `[256,64]` vs `[160,*]`), 321-352 (`[256,96]` vs
`[192,*]`), 513-544 and 545-576 (`[...,64]` vs three-block
megatile tails), 577-608 (`[256,256,96]` vs `[224,224,*]`), plus
every rows<=144 case already covered by the lean receipt.

rows=300 is measured here as the representative of the multi-rung
regime: new partition `[256,64]` vs the pre-#890 partition
`[160,144]` (second block serving 44 real rows under a 144 pad).

## A/B method

m1max-host, `tools/ane-session` + `session_prefill.py` at #890's
squash head, `xs300.npy` (one real row broadcast), 12 + 8 rounds
per arm. The OLD arm hides `envpack_{guN,downK}{32,64,96,128}` so
`envelope_packs` probes only the megatile rungs — identical code,
identical session, partition drops back to `[160,144]`.

## Results (rows=300, layer 0, one block per round)

| leg | new `[256,64]` | old `[160,144]` |
|---|---|---|
| 1 (12 rounds) | wall 0.80 ms, dev 0.735 ms | wall 0.92 ms, dev 0.85 ms |
| 2 (8 rounds, interleaved) | wall 0.79 ms, dev 0.741 ms | wall 0.90 ms, dev 0.85 ms |

Medians of the steady-state rounds (pass 0 warmup excluded).

- **wall ~-13%** (0.79-0.80 vs 0.90-0.92 ms for the whole
  300-token block), **device-sum ~-14%** (0.73-0.74 vs 0.81-0.91
  ms), ~375-385K vs ~320-340K tok/s.
- ORACLE-OK on all 300 rows on the new arm (fp64 oracle,
  per-row maxdiff 0.00215 — the chunked-fp16 envelope, same as
  every other rung in this family).
- The gain over the single-block numbers (~4-24%) comes from the
  tail: `[160,144]` padded 44 real rows onto 144 and paid the
  megatile rate for them; `[256,64]` pays the r2rb lean rate for
  the same 44 plus a 20-row pad.

## Counter-check: rows=200, solo-padded vs two-block

The model also declines the split when a near-fit megatile rung
exists — measured to confirm the other direction of the model:

| leg | `[224]` solo-pad | `[160,64]` two-block |
|---|---|---|
| 1 (8 rounds) | wall 0.50 ms, dev 0.42 ms | wall 0.79 ms, dev 0.72 ms |
| 2 (interleaved) | wall 0.53 ms, dev 0.45 ms | wall 0.79 ms, dev 0.71 ms |

`[224]` wins by ~36% wall despite padding 24 dead rows: the two
blocks serialize in-session (each pays its own per-block
overhead), so a two-block plan is only worth it when the solo
alternative pads enormously (rows=300 -> `[512]` solo would waste
212 rows; `[256,64]` wins there). The partition model's tail
constants reproduce both directions.

## Cross-chip: all four lean rungs PARITY-OK on m1-host

The rescaled packs are word-level programs, so portability was an
open question until run. All four lean rungs load and pass the
fp64 oracle on m1-host (jwm1, ANE via libane, same
session_wide_block.py at #890's squash head):

| rung | m1 maxdiff | m1 median block | m1 device-sum |
|---|---|---|---|
| 32 | 0.00404 | 0.48 ms | 0.66 ms |
| 64 | 0.00794 | 0.43 ms | 0.45 ms |
| 96 | 0.00794 | 0.29 ms | 0.42 ms |
| 128 | 0.00794 | 0.44 ms | 0.55 ms |

PARITY-OK on every rung. The m1 maxdiff (~0.008) is looser than
m1max's (~0.002) — a chip-level tolerance difference inside the
same chunked-fp16 envelope, not a rescale defect: the {1,1,1}
prologue signature, the word map and the donor family are
identical across SoCs. The k/n/m rescale is portable.

## Caveat

`_DEV_MS` for the new rungs is in-session device-sum medians
(labeled in the code); the partition model itself estimates
device time only — wall deltas include host overhead, which is
why the measured gain tracks but does not equal the model's.
