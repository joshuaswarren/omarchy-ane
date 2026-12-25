# The fp16 accumulator's overflow and rounding model

What happens inside an ANE matmul's fixed-point accumulator when the numbers get big, as
measured on the M1 and the M2 Max and modeled host-side by `tools/ane_accumulator.py`.
This page is the prose twin of that helper's docstring; the sweep it came from is the
ANEBinaryPoint audit in `mil-hwx-compiler` (research/bitfield_sweeps), and the measured
rows live in `receipts/2026-12-24-ane-accumulator-rule/rows.json`.

## The setting

`MacCfg`'s binary point `B` — see [ane-binary-point.md](ane-binary-point.md) for the
encoding — scales the accumulator: a product of magnitude `2^(31 − B)` or beyond becomes
an infinity before it is added.

## The measured rule

1. **One big product is enough.** A single product whose rounded magnitude reaches
   `2^31` steps (value `2^(31 − B)`) saturates the accumulator, whatever the other factors are.
2. **The running sum has asymmetric bounds.** In accumulator steps it may reach `−2^31`,
   but not `+2^31`. A partial sum below the lower bound or at or above the upper bound
   becomes an infinity of that sign. To check whether *any* ordering can overflow,
   add each sign separately and check for a single product that overflows. The output
   still depends on the actual order.
3. **Infinities of both signs cancel to 0.** `+inf + −inf = 0`, not NaN.
4. **The model rounds ties away from zero**, including the subnormal-adjacent cases
   where IEEE ties-to-even would keep the value toward zero. The measured M2 Max
   product grid was positive; its negative ties were not independently measured.

## Where it is pinned

- `tests/test_ane_accumulator.py`: the tie rounding on both signs, the open-below /
  closed-above `can_overflow` bounds at B = 4, 16, 31, the product rule and its refusal
  of NaN/inf factors, the exponent and kept-product grids, and the replay of the
  218 measured M1/M2 Max outputs — including the pre-registered M1 prediction written
  down before that run (`receipts/2026-12-24-ane-accumulator-rule`).
- `receipts/2026-12-24-wb334-binary-point-audit/check_sweep.py` replays the sweep and
  the overflow rows from an oracle corpus alone (`tests/test_binary_point_sweep_check.py`).
- `tools/ane_td_ne.py` reads `B` out of a compiled program; the two docs' encodings are
  one contract, stated once in [ane-binary-point.md](ane-binary-point.md).
