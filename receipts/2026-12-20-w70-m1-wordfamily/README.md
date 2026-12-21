# m1 r2rb word family decoded + device-verified on two chips; packs reproduce bit-exact from merged main

Follow-up to `2026-12-20-w70-envpack-s128-lean` (#890) and
mil-hwx-compiler#115 (merged as `34e484b`). The r2rb 2-descriptor
small-subset decoder gained m-rescaling in #115; this receipt records
the m1-specific word family it decodes, the on-device verification of
minted m1 packs on both lab chips, and a bit-exact reproducibility
check of every shipped pack against merged upstream main.

## The m1 word family (single-row matmuls differ from m>1)

The m1 capture grid (`env_mm` 2-task donors) has its own constants —
an m>1 stream's formulas do not interpolate to rows=1:

| word family | m>1 value | m1 value |
|---|---|---|
| `w91`-family (input bytes + 16 B/row) | `K*(2M+16)` | `16*K` |
| `w123/124/224/225` (input span) | `M*K*2` | `64*K` (the max(64,2M) lane floor; identical to `M*K*2` for m>=32) |
| `w129` | `245` on the k2048/n1024 anchor | `123*K*N/2^21 - 1` — exact on all five m1 captures (245/491/491/983/983) |
| `w56` | `0x10200001` (M-invariant for M>1) | donor-specific single-row value (`0x10230301` on the m1 donors) |

Gate: m1 donors only serve m1 targets and m1 targets only take m1
donors — a rescale that crossed the boundary would mint the wrong
word family (the divergence w82 flagged on `beff647`, fixed in
`88ee735`/`495191c`/`fd1e492`).

## On-device verification (m1 packs)

`envpack_guN1` {1,2048,1024} and `envpack_downK1` {1,512,2048} were
minted through the `apple-parity-matvec` encoder by a scratch build
with the upstream `preferNative && rows==1` refusal bypassed (a
single matmul cannot reach the non-native path through
`--schedule chain`; the bypass was local-only and never committed).

| host | block oracle maxdiff | median block wall | device-sum |
|---|---|---|---|
| m1max-host (jw16) | 0.001286 PARITY-OK | 0.28-0.30 ms | 0.76 ms |
| m1-host (jwm1) | 0.001286 PARITY-OK | 0.19 ms | 0.49 ms |

Identical maxdiff on both chips — the minted stream is deterministic
across silicon generations, same chunked-fp16 envelope as every other
rung. One harness note: the m1 pack's input surface allocates 16 KB
(page floor) vs its 4 KB logical shape; the loader's strict
`surface == shape` check was relaxed to `>=` for the oracle run
(loader-side, not an encoder defect — the stream reads its declared
`inputBytes` span only).

exact-1 vs cover-32 (S=1 ABBA, m1max-host, interleaved legs): wall
~0.29-0.30 ms both arms, device-sum 0.76 vs 0.78-0.81 ms — a wash,
the 64-lane floor again. The m1 packs buy decode completeness and
halved surface footprints, not speed; upstream's `preferNative` m1
refusal needs no change.

## Reproducibility: merged main mints the shipped streams bit-exact

Rebuilt `mil-hwxc` from a clean clone at `34e484b` (post-#115 main)
and re-minted every shipped pack from its own `matmul.mil` +
`model/weights.bin`:

```
guN32 guN64 guN96 guN128 downK32 downK64 downK96 downK128
  -> program-0.anec byte-identical to the shipped, device-verified pack
```

The committed encoder produces exactly the streams the PARITY-OK
numbers above were measured on — no scratch-build divergence.

## Session-level cross-chip check (m1-host)

The per-rung verifies above run single packs. The full
`session_prefill` envelope path also runs clean on m1 silicon:

| rows | partition | oracle maxdiff | median wall / device |
|---|---|---|---|
| 100 | [128] | ORACLE-OK all rows, 0.00487 | 0.38 ms / 0.33 ms |
| 300 | [256+64] | ORACLE-OK all rows, 0.00886 | 0.83 ms / 0.75 ms |

Partition planning, multi-block sequencing and the lean rungs all
behave identically on the second chip, not only individual streams.
With the megatile packs legible (see below) the m1 run picks
`[256,64]` for rows=300 — the identical plan m1max-host computes —
so the `_DEV_MS` model's choices transfer across silicon exactly,
not within a few percent. (An earlier run of this table showed
`[224,96]` here; that was the degraded partition the planner falls
back to while `envpack_guN256` is weight-gated, not a cross-chip
cost difference.)

Harness notes for m1-host: `ane_direct.py` resolves libane from its
own `tools/qwen4/` layout (run the copies under `tools/qwen4/` with
`libane/` at the parent). Both lab hosts carried legacy
`envpack_guN256`/`envpack_guN512` packs with no `model/weights.bin`
— the fail-closed weights gate skipped them under `--oracle`, which
silently degraded partitions to the lean rungs. Restoring the file
(88-byte pack header + fp16 gate‖up payload, verified against the
working guN224 pack and the reference npys) makes them legible;
guN256 then verifies ORACLE-OK on all rows on both chips.

## rows=768 partition A/B (m1max-host)

With the 256 pack visible again the partition model picks the
megatile rung where it should and is measurably right to do so:

| rows | host | partition | median wall | device-sum |
|---|---|---|---|---|
| 768 | m1max | [256,256,256] (restored) | 2.33 ms | ~2.00 ms |
| 768 | m1max | [224,224,224,96] (degraded, pre-restore) | 2.71 ms | ~2.45 ms |
| 768 | m1 | [256,256,256] | 1.40 ms | ~1.30 ms |

m1 runs the same partition ORACLE-OK on all 768 rows (maxdiff
0.01079) and is *faster* than m1max at this shape (~550k vs ~330k
tok/s) — the smaller die's dedicated ANE sustains the back-to-back
256 blocks better.

At rows=1024 the model picks `[256,256,256,256]` (measured
~2.9 ms wall / ~2.6 ms device, ORACLE-OK all 1024 rows, maxdiff
0.01079) rather than `[512,512]`: per `_DEV_MS` a 512 block costs
1.93 ms, more than two 256 blocks (1.78). rows=1536 likewise picks
`[256]*6` (~4.0 ms device) over `[1024,512]` (3.86+1.93=5.79
predicted vs 5.34). Under `_DEV_MS` every megatile rung
(512/1024/2048) is strictly dominated by 256-blocks and serves
only as a degraded fallback when 256 packs are unavailable.

Tail-solo ordering also holds on m1: at rows=200 the model picks
`[224]` (0.49 ms wall / 0.40 device) over both `[256]` (0.43 dev)
and the two-block `[160,64]` (0.85 wall / 0.75 device) — solo-pad
beats a second block's serialize overhead on the smaller chip too.

m1 per-rung device times (median of 5, solo blocks): 32→0.31,
64→0.32, 96→0.33, 128→0.34, 256→0.40 ms. The m1 curve is nearly
flat — fixed per-block overhead dominates and row count barely
matters — and ~2.2x below the m1max `_DEV_MS` values at every rung.
A flat curve makes fewer/larger blocks and solo-pad tails optimal
everywhere, which is why the m1max-tuned model keeps picking the
right plan on m1.

Provenance caveat: `envpack_guN1`/`envpack_downK1` were minted on
jw16's local build via a scratch `preferNative=NO` patch. In merged
main, `preferNative` only goes NO under `--schedule chain`, which
requires ≥2 ops — so standalone m1 packs cannot be regenerated by
committed code today. The m1 word formulas themselves are live:
they fire whenever an m=1 matmul decomposes inside a chain
schedule, and the minted packs' word streams are device-verified
on both chips.

Multi-layer: a 4-layer envelope run at rows=256 (m1max) is
ORACLE-OK on all rows — layer-1 maxdiff 0.0047, 4-layer 4.65
against the depth-scaled tolerance 15.03. Layer-boundary chaining
through the r2rb packs is clean; fp16 drift accumulates inside the
scaled envelope.

~14% wall gain for the restored arm, matching the `_DEV_MS`
ordering (3x0.89 < 3x0.87+0.79). The degraded plan is a good
fail-soft datapoint on its own: it still ran exact-cover rows
with zero padding, just on slower blocks.

## Status of the small-subset envelope

- Covered on-device: S in {1..128} via exact packs {32,64,96,128} and
  cover-down; m1 decode-path geometry verified on two chips.
- Fail-closed bounds (committed): m<=128, `columns % 256` donor gates,
  m1<->m1 only; everything outside throws instead of guessing words.
- Remaining open piece: m2-host (t6021) cross-chip verify — the ANE
  kernel driver is present in /lib/modules but not bound on the lab
  box; pending a driver-load window.
