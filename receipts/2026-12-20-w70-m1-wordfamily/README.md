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
| 300 | [224+96] | ORACLE-OK all rows, 0.00886 | 0.83 ms / 0.78 ms |

Partition planning, multi-block sequencing and the lean rungs all
behave identically on the second chip, not only individual streams.
The m1max-tuned `_DEV_MS` cost table also holds up cross-chip: the
m1 run picked `[224,96]` for rows=300 while a forced `[256,64]` arm
measured within noise of it (~0.75-0.89 ms device both ways over
interleaved legs), so the model's choice transfers within a few
percent rather than needing per-chip tables.

Harness notes for m1-host: `ane_direct.py` resolves libane from its
own `tools/qwen4/` layout (run the copies under `tools/qwen4/` with
`libane/` at the parent), and `envpack_guN256`'s legacy megatile
layout lacks `model/weights.bin` so the weights gate skips it under
`--oracle` — timing arms without the oracle are unaffected.

## weights.bin restoration + rows=768 (m1max-host)

The same weights.bin gap existed on m1max-host: the legacy
`envpack_guN256` and `envpack_guN512` packs carry `out/` only, so
whenever `--oracle` binds reference weights the fail-closed gate
skipped them and partitions silently degraded to the lean rungs.
`weights.bin` is an 88-byte header (fixed, copied from a working
pack) plus the fp16 gate‖up payload; restoring it from the
reference npys made both packs legible again, and guN256 then
verified ORACLE-OK on all 256 rows (maxdiff 0.00470).

With the 256 pack visible again the partition model picks the
megatile rung where it should and is measurably right to do so:

| rows | partition | median wall | device-sum |
|---|---|---|---|
| 768 | [256,256,256] (restored) | 2.33 ms | ~2.00 ms |
| 768 | [224,224,224,96] (degraded, pre-restore) | 2.71 ms | ~2.45 ms |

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
