# ANEBinaryPoint: the MacCfg accumulator binary point

One field of the task descriptor's `MacCfg` word has a name and a contract. This page is the
single citation for it; every claim here is pinned by a test named below. No device is needed to
check any of it.

## The encoding

`MacCfg` bits 8 upward hold **B − 20 in two's complement**, where B is the count of fractional
bits in the PE accumulator that adds the products:

- **H13, H14, H15: 5 bits** (bits 8..12). Raw field `r` reads as `B = 20 + signed5(r)`.
- **H16, H17, H18: 6 bits** (bits 8..13). Raw field `r` reads as `B = 20 + signed6(r)`.

So on the 5-bit family raw 16 wraps to the compiler's lowest setting B = 4 and raw 31 wraps to
B = 19; on the 6-bit family raw 32 wraps to B = −12 and raw 63 wraps to B = 19. The same raw
bits therefore read differently on the two family widths (raw 31: B = 19 on H13–H15, B = 51 on
H16–H18), and a bit of the 6-bit field is foreign noise to the 5-bit one.

No bit outside the field moves the reading.

## Who writes what

- The reference compiler (joshuaswarren/mil-hwx-compiler) writes **B = 4..31 only**. Raw 0..11
  (B = 20..31) and, per family, the wrapped raws (5-bit: 16..31 → B = 4..19; 6-bit: 48..63 →
  B = 4..19) are the settings it emits; the rest are encodings it never writes — 5-bit raw
  12..15 (B = 32..35), 6-bit raw 12..31 (B = 32..51) and raw 32..47 (B = −12..3) — and
  `ane_td_ne.py` marks them `"<B> (no such setting)"`.
- **Only an fp16 kernel has a binary point** (`KernelCfg` bits 0..1 == 2, `FP16_KERNEL`). A
  descriptor compiled for another kernel kind shows none, whatever its MacCfg says. The
  setting moves the field only in those descriptors.
- **H14 to H18 leave `MacCfg` out** of a descriptor when the word would be `0x00100000`
  (`OMITTED_MACCFG` — B = 20, the default), even after an earlier descriptor of the program
  wrote another word. H13 writes every word.

## The four agreeing implementations

Compared equal on the sweep fixture in `receipts/2026-12-24-wb334-binary-point-audit/`:

1. `joshuaswarren/mil-hwx-compiler` #124 (C++, `tests/fixtures/binary_point_sweep.json`),
2. `joshuaswarren/mil-hwx-compiler` #123 (Python),
3. `tools/ane_td_ne.py` (`binary_point`, `descriptor_binary_point`, `binary_point_text`),
4. the #945 form replaced by the current one.

## Where it is pinned (all CPU-only)

- `tests/test_ane_td_ne.py`: the reader bounds, the compiler-written settings on both widths,
  the marked-text readings, and — merged as #951 — the exhaustive raw-value sweep of both field
  widths, every foreign bit flipped, and the fp16 gate at B = 4 and 31.
- `tests/test_binary_point_sweep_check.py`: the sweep checker's move test — an omitted word and
  a real `0x0` are distinct, a slot that follows B moves, one that does not stays put — and the
  two readings it compares.
- `tests/test_ane_td_ne_summary.py`: the summary's `binary_point` column.
- `tests/test_ane_td_ne.py`, later pins: the `--bits` reader rejects text that is not two
  integers the same way it rejects out-of-word bounds (#958), and the CLI refuses `--tsv`
  with `--bits`, and `--diff` with either, instead of ignoring them (#960).
- `tests/test_binary_point_sweep_check.py`, later pins: the corpus reader walks a synthetic
  oracle tree — kernel gate, per-descriptor reading, and the fp16 descriptor whose `MacCfg`
  is left out reading 20 (#959).
- `receipts/2026-12-24-wb334-binary-point-audit/check_sweep.py MIL_HWX_CHECKOUT`: the whole
  sweep against a compiler checkout carrying #124; `replay_m1_sweep.py` replays the accumulator
  overflow, order and rounding rows with numpy alone.

## What the setting does

B scales the fixed-point accumulator: a product at or beyond `2^(31 − B)`, or a running sum
outside the range, becomes an infinity, and infinities of both signs give 0. The M1 and M2 Max
rounding rule, the order dependence and the measured overflow rows are modeled by
`tools/ane_accumulator.py`, pinned by `tests/test_ane_accumulator.py`, and stated in full in
[ane-accumulator-overflow.md](ane-accumulator-overflow.md).

Stale-demo probe: a numerics surface moved without a bundle refresh.
