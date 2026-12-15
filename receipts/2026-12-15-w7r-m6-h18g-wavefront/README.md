# M6 dual-ANE wavefront on mil-hwxc `h18g`-emitted matvec programs: 2.139x, bit-identical

Lane: w7R. Date: 2026-12-15. Host: M6 Mac mini dual-ANE (t8152,
7.3.0-m6-union+, boot 3bb3fccb, `ane_h18` = w7S patched callm build
sha256 a38ee548… at `/lib/modules/7.3.0-m6-union+/updates/ane_h18.ko`,
`pmc_floor=0`, amdgpu `dc=0`).

## What this adds

- First m6 run of **arbitrary mil-hwxc `--target h18g` programs** on the
  resident session: 32 embedded-input `[1,256]x[256,256]` matvec
  programs emitted from one `[64,256]x[256,1024]` fp16 matmul MIL
  (one program per (row, column-tile) pair, per the h18g emit model).
- `tools/ane_wavefront_bench.py --engines 0,1 --n 16 --pairs 6` run
  verbatim on the new workload: callm burst parity asserted before
  timing, ABBA pairs, then single-vs-dual `parallel_wavefront`.
- Output-layout proof for h18g packs via one-hot probes (below), plus
  32/32 cross-engine digest identity.
- Isolation evidence that the earlier CALL wedge is **emit-path, not
  driver**: `--target H18` packs stall on this same .ko while `--target
  h18g` packs run clean.

## Measured

| arm | median wall | ratio |
|---|---|---|
| eng0 serial call x16 | 5326 us | 1.000 |
| eng0 callm burst x16 | 5136 us | 1.037 |
| dual parallel_wavefront (16+16) | 4860 us | **2.139** vs same 32-program work serial on eng0 |

- Parity: `serial_dgxor == callm_digest == f84e14c64a115d6c`, n=16.
  Bit-identical burst under w7S's patched verb.
- Dual arm won all 6 pairs (4.63-5.58 ms vs 9.88-10.81 ms).
- Raw bench JSON: `wf-result.json` in this dir.

## Bit-identity evidence

- `digests-both.json`: all 32 programs called on each engine
  individually; **32/32 digests identical eng0 vs eng1** (e.g.
  program-0 -> `ed054a142e4b641c` on both).
- Three repeat `call`s of program-0 on eng0 returned the identical
  digest (`ed054a142e4b641c`, ns 300460/315999/299667).
- `serial xor == callm digest` per the bench's own gate (run aborts on
  divergence before timing).

## Output-layout + semantics proof (one-hot probes)

The `call` digest is FNV-1a over the full `0x4000` output surface
(`ane_h18_main.c`, u32 words). Probes emitted with known inputs pin
the layout and the math exactly:

- `[1,256]x[256,256]` one-hot `x[5]=1` -> device digest
  `ca44c1fbe85ffdb5` == FNV over `w[5,:]` fp16 contiguous at surface
  base, zero-pad to 0x4000. Confirms layout AND `y = x @ w`.
- `[64,256]x[256,1024]` pack, input row 0 = one-hot `x[7]=1`:
  program-0 (row0, colTile0) -> `ddf6da366c4ff22a` ==
  FNV(`w[7,0:256]` + zeros). Confirms (row, columnTile) -> weight-slice
  mapping and that programs see the right embedded row.
- program-64 (row 16, zero input) -> `b93a0c83ce3b6325` == FNV of an
  all-zero `0x4000` surface.

Open item: on dense inputs the digest does not match an fp32/fp64
accumulate CPU reference (15 accumulation models tested and listed in
`expected-fnv.json`) - the ANE fp16 MAC accumulates with different
rounding, consistent with the h18g emit notes (non-RNE on fp16 ties).
Bit-identity across engines and call paths is unaffected.

## Emit-path isolation (driver vs emit)

On the same kernel build and boot:

- `--target H18` (hwx -> hwx2anep) dk512 tile packs: `retain` OK, `call`
  -> `cmd 0x203: no answer within 5000ms -> slot HELD, engine broken
  until reboot` (reproduced on both engines, twice).
- `--target h18g` mil-hwxc packs (device-proven T8152 emit): retain +
  call clean, deterministic digests, 32 programs, zero stalls.

The wedge localizes to the H18 emit path, not the resident-session
driver or the callm verb.

## Reproduce

```
# emit (x86 host, mil-hwx-compiler build/)
mil-hwxc --target H18G --mil model.mil --model-root . \
         --output out --input x.f16          # [64,256]x[256,1024] -> 256 .anep
sudo cp out/program-*.anep /lib/firmware/   # unique fw names required
# spec: {programs:[{file, runProg}]} - runProg comes verbatim from
# emit manifest (spec32.json here)
sudo python3 tools/ane_wavefront_bench.py --spec spec32.json \
     --engines 0,1 --n 16 --pairs 6 --json wf-result.json
```

runProg for every h18g matvec program: `bufs=0x30000000
text=0x30008000 text_const=0x280 kern=0x30060000 kern_slot=1`
(manifest `runProg` field carries it per program).

## Files

- `wf-result.json` - bench output (parity + all ABBA pairs + medians)
- `digests-both.json` - per-program call digests on eng0 and eng1
- `spec32.json` - the wavefront spec used (32 programs, runProg layouts)
- `expected-fnv.json` - CPU-side FNV hypotheses vs device digests
- `digests_check.py` - offline verifier: re-checks eng0==eng1 on all 32
  programs and recomputes the callm parity xor from digests-both.json
