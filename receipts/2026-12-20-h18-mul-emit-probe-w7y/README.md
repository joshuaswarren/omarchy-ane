# G708: h18 emit probe — mul control op (emit verdict: VALID BLOB)

2026-12-20, lane w7Y. Row asked: does the compiler emit a valid h18
program-pack today? Emit-level answer only, no silicon. Re-runs w7Z's
2026-12-17 probe at a newer compiler to re-confirm the verdict holds.

## Verdict

**Valid blob.** `mil-hwxc --target H18` at main `d8f991e` compiles the
mul control MIL into an h18 package whose program pack is structurally
identical to the shipped oracle sample (`tests/fixtures/h18-mul/`), and
`tools/hwx2anep.py` wraps it into an ANEP differing from the
oracle-derived pack by **exactly one byte** — the mil-hwxc
stream-header marker word. Confirms w7Z's Dec-17 verdict byte-for-byte:
the emitted ANEP sha256 is unchanged across the three-day compiler gap
(`f7a5927c8777345b6a2b37b6fec220bc3919bf7aa4a69e5627f569991353a276`).

## Probe

- Compiler: `mil-hwxc` built from `joshuaswarren/mil-hwx-compiler` @
  `d8f991e` (x86-64 build, no silicon).
- Source: `model.mil` — elementwise `mul`, fp16 `[1,512,1,1]` a/b → y,
  the same shapes the oracle fixture's manifest declares (file carried
  over from w7Z's probe for exact comparability).
- Command: `mil-hwxc --mil model.mil --model-root mr --output pk
  --target H18` → `pk/program-0.hwx` (49152 B) + `pk/manifest.json`.
  Exit 0.
- Conversion: `tools/hwx2anep.py --hwx emit-program-0.hwx --manifest
  emit-manifest.json -o emit.anep` → 18848 B, 6 sections, 3 buffers;
  `--h18g` variant produced (`emit-h18g.anep`).

## Static validation vs the oracle sample

| check | emit | oracle (`tests/fixtures/h18-mul`) |
|---|---|---|
| manifest.json | byte-identical (diff -q silent) | — |
| HWX size | 49152 | 49152 |
| header words | `cefaefbe` magic, subtype field `0x0a` | identical |
| parse_hwx subtype | 10 (H18) | 10 |
| section map | identical: 2×`__FVMLIB/__const` 32768 at 0x30000000/0x30008000, `__FVMLIB/__data` 32768 at 0x30010000, `__TEXT/__text` 316 at 0x30018000/file 0x4000, `__TEXT/__const` 16384 | identical |
| buffer refs | 3, bound by address: a→0x30000000, b→0x30008000, y→0x30010000 | input0/input1/output0, same addresses |
| task stream | 79 words; **78 identical**, w0=`0x00000001` | w0=`0x00000000`, rest identical |
| ANEP | magic `ANEP` v1, nsec 6, nio 3; total diff vs oracle-derived pack = 1 byte at 0x43e0 (the w0 marker inside section id 3) | 18848 B |

## The two explainable diffs vs the oracle bytes

1. **Symbol names** — emit carries MIL tensor names `a`/`b`/`y`; the
   oracle capture carries positional `input0`/`input1`/`output0`. Buffer
   records bind by address, not name; `test_hwx_golden_drift.py` accepts
   either convention. This is the bulk of the raw HWX byte diff (350
   words — string table content + the shifted pointer words it drags).
2. **Task-stream word0 = 1** — the mil-hwxc stream-header signature;
   every mil-hwxc-emitted fixture carries `1`, only the oracle-captured
   mul carries `0`. The loader's parser does not gate on it.

## M6 (H18G) note

`hwx2anep.py --h18g` on the emit: *"no H18 PE-write records
(0x4904/0x4910) in the task stream, left as is."* Mul-shaped elementwise
streams carry no scatter-write record, so the pack needs no
subtarget-word retarget for H18G — only the five io-record bytes in
section id 4 differ from `emit.anep`.

## Compiler gap list

None blocking the row. Residual caveats, emit-level only:

- Structural validity is proven against the oracle sample and the
  loader's ANEP layout. Engine acceptance is a silicon question, out of
  scope for G708; the emitted ANEP's sha256 is
  `f7a5927c8777345b6a2b37b6fec220bc3919bf7aa4a69e5627f569991353a276`
  (unchanged from w7Z's emit — the stage script's pin list can name it).
- The mul shape exercises no PE scatter-write, so this control does not
  prove the `0x80021241→0x80021242` H18G retarget path — that is the
  multi-task matvec path's coverage, not mul's.

## Files

- `model.mil` — the control source.
- `emit-program-0.hwx`, `emit-manifest.json` — compiler output as emitted.
- `emit.anep`, `emit-h18g.anep`, `oracle.anep` — loader packs (emit H18,
  emit H18G, oracle-derived for the 1-byte comparison).
