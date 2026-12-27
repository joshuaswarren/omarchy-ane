# 2026-12-24: how the Neural Engine adds the products of an fp16 matmul, bit for bit

`output` in `tools/ane_accumulator.py` gives the exact fp16 number that the engine gives. This receipt has the evidence. It
also answers `receipts/2026-09-30-t6021-accumulator`, which found no model for the outputs of an M2 Max.

## The rule

With B fractional bits in the accumulator (the binary point, 16 unless the program asks for another):

1. A product counts as 0 when the exponents of its two factors add up to less than -B. A subnormal factor counts as
   exponent -14.
2. Any other product is rounded to the nearest multiple of 2^-B, ties away from zero.
3. These are added exactly.
4. The sum is rounded to the nearest fp16 number, ties away from zero.

## The evidence

| Chip | Data | Outputs equal to the rule | Without step 1 |
|---|---|---|---|
| M1 | 55 programs, B = 4 to 31, from which I found the rule | all | |
| M1 | 6 new programs, B = 6 to 22, predicted before the run | 1,536 of 1,536 | 1,034 |
| M2 Max | probes 1 to 3 of 2026-09-30, B = 16 | 1,152,000 of 1,152,000 | 1,149,440 |
| M2 Max | three real Parakeet layers (0, 11, 23), B = 16 | 1,152,000 of 1,152,000 | 692,604 |

- **The M1 test was registered.** The predicted outputs and their checksum were written down before the run. One wrong output
  would have refuted the rule. Six constant matmuls, [1, 256] x [256, 256], on a 13-inch M1 with `omarchy-ane 0.5.14`. Three
  calls of each gave the same bits, and the kernel logged nothing.
- **The M2 Max outputs were saved in September.** Nothing ran on an M2 Max for this. I did not change the rule for them. Each
  output adds 375 products, and both matrices are inputs of the program.
- For the real layers, the best model of September gave 275,765 of 384,000 outputs of layer 0.

| B, new programs on the M1 | Equal to the rule | Without step 1 |
|---|---|---|
| 6 | 256 of 256 | 24 |
| 10 | 256 of 256 | 58 |
| 14 | 256 of 256 | 209 |
| 16 | 256 of 256 | 238 |
| 18 | 256 of 256 | 249 |
| 22 | 256 of 256 | 256 |

`rows.json` has the first 16 rows of the new M1 programs and 122 outputs of probe 3, as little-endian fp16 in hex.
`tests/test_ane_accumulator.py` checks `output` against them.

## What it means

- **At the default, B = 16, the engine loses every product under 2^-16 and some up to 2^-15**, unless a factor is subnormal.
- **The order of the products never matters** unless a partial sum can overflow.
- **A larger B would make these Parakeet layers more exact.** This is the rule applied to the saved inputs, not a run. The error
  is the Frobenius norm of the difference to the exact product, over the norm of that product:

  | Layer | Measured, B = 16 | Rule, B = 16 | Rule, B = 18 | Rule, B = 20 | fp16 rounding alone |
  |---|---|---|---|---|---|
  | 0 | 2.59e-4 | 2.59e-4 | 2.08e-4 | 2.06e-4 | 2.06e-4 |
  | 11 | 8.30e-4 | 8.30e-4 | 2.29e-4 | 2.07e-4 | 2.07e-4 |
  | 23 | 1.11e-3 | 1.11e-3 | 2.55e-4 | 2.10e-4 | 2.08e-4 |

  A sum must stay under 2^(31-B). The largest sum of absolute products here is 14.83, so B = 20 has room (2048).
- `ane-run --check matvec` compares with limits in ulp. It could compare bit for bit instead. That is not changed here.

## Limits

- No M2 or later chip ran a program with a B other than 16, and no M3 or later chip was tested at all.
- Convolutions, int8 kernels and reductions over 512 were not tested.
- The overflow rules of `output` come from the first 55 programs on the M1. No output overflowed in the other data.
- Whether a more exact layer makes a better transcript was not tested.
- One overflow case is in no row: a sum that overflows, and then one product that overflows the other way. `output` gives 0
  there, as `accumulate` does. It first gave the infinity of the sum (`receipts/2026-12-24-wb334-binary-point-audit`, section 4).
