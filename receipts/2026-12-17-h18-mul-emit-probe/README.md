# G708: h18 emit probe — mul control op (emit verdict: VALID BLOB)

2026-12-17, lane w7Z. Row asked: does the compiler emit a valid h18
program-pack today? Emit-level answer only, no silicon.

## Verdict

**Valid blob.** `mil-hwxc --target H18` compiles a mul control MIL into an
h18 package whose program pack is structurally identical to the shipped
oracle sample (`tests/fixtures/h18-mul/`), and `tools/hwx2anep.py` wraps it
into an ANEP program file that differs from the oracle-derived pack by
**exactly one byte** — the mil-hwxc stream-header marker word.

## Probe

- Compiler: `mil-hwxc` built from `joshuaswarren/mil-hwx-compiler` @
  `9aee52d63271cdb7e1bc49b1e4ead4581bd01a8c` (tracked tree clean; x86-64
  GNUstep build, no silicon).
- Source: `model.mil` here — elementwise `mul`, fp16 `[1,512,1,1]` a/b → y,
  the same shapes the oracle fixture's manifest declares.
- Command: `mil-hwxc --mil model.mil --model-root mr --output pk --target H18`
  → `pk/program-0.hwx` (49152 B) + `pk/manifest.json`. Exit 0.
- Conversion: `tools/hwx2anep.py --hwx emit-program-0.hwx
  --manifest emit-manifest.json -o emit.anep` → 18848 B, 6 sections,
  3 buffers; `--h18g` variant also produced (`emit-h18g.anep`).

## Static validation vs the oracle sample

| check | emit | oracle (`tests/fixtures/h18-mul`) |
|---|---|---|
| manifest.json | byte-identical (same encoder string `h18-oracle-parity`, artifactFormat `hwx`, target `H18`, constantOffset 320, firstTaskBytes 300, io a/b→y fp16 alloc 32768 / logical 1024) | — |
| HWX size | 49152 | 49152 |
| parse_hwx subtype | 10 (H18) | 10 |
| section map | identical: 2×`__FVMLIB/__const` 32768 @0x30000000/0x30008000, `__FVMLIB/__data` 32768 @0x30010000, `__TEXT/__text` 316 @file 0x4000, `__TEXT/__const` 16384 | identical |
| task stream | 79 words; **78 identical**, word0=`0x00000001` | word0=`0x00000000`, rest identical |
| PE-write records (0x8002xxxx / 0x80049240) | none | none |
| ANEP | magic `ANEP` v1, nsec 6, nio 3, section ids/sizes/offsets identical to oracle-derived pack, total diff = 1 byte @0x43e0 (the word0 marker inside section id 3) | 18848 B |

## The two explainable diffs vs the oracle bytes

1. **Symbol names** — emit carries MIL tensor names `a`/`b`/`y`; the oracle
   capture carries positional `input0`/`input1`/`output0`. This matches the
   other mil-hwxc emits in the repo (`h18-add`, `h18-elu` refs are `a`,`b`,`y`)
   and shifts only the string table; buffer records bind by address, not name.
   `test_hwx_golden_drift.py` accepts either convention.
2. **Task-stream word0 = 1** — every mil-hwxc-emitted fixture
   (add/elu/relu/clip-high/clip-low) carries `1`; only the oracle-captured
   mul carries `0`. It is the mil-hwxc stream-header signature, not a
   defect; the loader's parser does not gate on it (the oracle-derived and
   emit-derived ANEPs are accepted by the same `ane_h18_prog_parse` layout).

## M6 (H18G) note

`hwx2anep.py --h18g` on the emit: *"no H18 PE-write records
(0x4904/0x4910) in the task stream, left as is."* Mul-shaped elementwise
streams carry no scatter-write record, so the emit needs no subtarget-word
retarget for H18G — the M6 trap sites this pack would hit on other op
shapes are absent here. `emit-h18g.anep` is shipped for completeness: the
task stream is untouched, and the pack differs from `emit.anep` only in
five io-record bytes in section id 4 (the H18G io-ladder rewrite).

## Compiler gap list

None blocking the row. Residual caveats, emit-level only:

- The probe validates pack structure against the oracle sample and the
  loader's own ANEP layout. Whether the engine accepts this descriptor is
  a silicon question, out of scope for G708; `m6-ane-stage.sh` chan=4 is
  the vehicle when a program run is wanted (the emitted ANEP's sha256 is
  `f7a5927c8777345b6a2b37b6fec220bc3919bf7aa4a69e5627f569991353a276`,
  not yet on the stage script's reviewed pin list).
- The mul op shape exercises no PE scatter-write, so this control does not
  prove the `0x80021241→0x80021242` H18G retarget path end-to-end — that is
  covered by the multi-task matvec path, not by mul.

## Files

- `model.mil` — the control source.
- `emit-program-0.hwx`, `emit-manifest.json` — compiler output as emitted.
- `emit.anep`, `emit-h18g.anep` — loader packs (H18 and H18G passes).
