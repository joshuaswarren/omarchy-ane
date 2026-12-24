# Workbook #334: the binary point per task descriptor, and the accumulator model against the rows of an M1

Offline. No run on any Mac, no driver change, no default change. 2026-12-24, on a Linux container, from files in
this repo (main `e543e83`) and in `joshuaswarren/mil-hwx-compiler` (#123 `afebe9e`, #124 `b951a7a`, both open).

## 1. The encoding: four implementations agree

The field is B - 20 in two's complement from bit 8 of MacCfg, 5 bits wide on H13 to H15 and 6 on H16 to H18. The C++
of #124 (built here with g++), the Python of #123, `ane_td_ne.py` and the version in #945 were compared.

- Reading: 1,686 words, among them all 313 of the compiler sweep and every field value of every target. No difference.
- Writing: 47,208 pairs of a word and a B from 4 to 31, C++ against #123. No difference.

## 2. Per task descriptor: #943 gave H13 descriptors without an fp16 kernel a binary point

The sweep has 160 task descriptors, each compiled at several settings: 1,224 pairs. The setting moves MacCfg in 95 of
them, the ones with an fp16 kernel. `check_sweep.py` compares what the tool shows with the setting of the compile.

| Rule | Right | Shows none for a descriptor that has one | Wrong number |
|---|---|---|---|
| MacCfg alone (#943) | 1,105 | 37 | 82 |
| #945 | 1,164 | 60 | 0 |
| Now, and #124's `taskBinaryPoints` | 1,186 | 38 | 0 |

- The 82 are H13 descriptors whose KernelCfg bits 0 and 1 hold 0 (76) or 1, an int8 kernel (6). They write a field of 0,
  which was shown as 20.
- An fp16 descriptor of H14 to H18 without MacCfg now shows 20. The compiler leaves the word out when it would be
  `0x00100000`, in 12 cases after an earlier descriptor of the same program wrote `0x0010000c`. The oracle corpus
  could have refuted this: it was compiled at B = 16, so no fp16 descriptor there may lack the word. None of its 1,150
  on H14 to H18 does.
- The 38 are at B = 20 with KernelCfg left out. The two words do not show that the kernel is fp16.

## 3. K order and cancellation: the model against the M1 rows of #124

#943's model had no value after an overflow. The rows measured on the M1 give one, and they contradict the model in two
places:

| Row | Model of #943 | M1 |
|---|---|---|
| one product of -2048 at B = 20 | -2048 | -inf |
| 256 products of 2^-20 at B = 19 | 2^-11 | 0 |

**Overflow: fixed.** A product at or beyond 2^(31-B), or a running sum outside the range, becomes an infinity, and
infinities of both signs give 0. This gives every overflow row of that receipt. For the row that cancels, the receipt
gives one result, 0; its script builds that row in five orders, and the model gives 0 in all five.

**Order: index order fits.** The receipt has a random row whose inputs can be rebuilt. For B = 31 it says "158 overflow",
read here as 158 of the 256 outputs (`replay_m1_sweep.py`):

| Order of the K products | Overflows |
|---|---|
| **index order** | **158** |
| reversed | 159 |
| even then odd, bit-reversed | 161 |
| groups of 2 to 128 added first | 153 or fewer |
| 2 to 128 interleaved lanes | 147 or fewer |
| only the final sum counts | 77 |

This is one number, and 6 percent of random orders also give it. It speaks against groups and lanes. It does not prove
index order.

**Rounding: answered later the same day.** This receipt first said that the rounding was open and that the M2 Max differs
from the M1. Both were wrong. #945 found the rule. `replay_m1_sweep.py` now has it too, and it gives all the errors of the
random row. That row is part of the data the rule was found from, so this checks the arithmetic and is not new evidence.
The evidence is in #945: outputs of new M1 programs, predicted before the run, and saved outputs of an M2 Max.

1. A product counts as 0 when the exponents of its two factors add up to less than -B. A subnormal factor counts as -14.
2. Any other product is rounded to the nearest step of 2^-B, ties away from zero.
3. The sum is rounded to fp16, ties away from zero.

| Relative error at B = | 4 | 8 | 12 | 16 | 20 |
|---|---|---|---|---|---|
| M1 | 0.529 | 2.87e-2 | 1.18e-3 | 2.22e-4 | 2.12e-4 |
| **the rule** | 0.529 | 2.87e-2 | 1.18e-3 | 2.22e-4 | 2.12e-4 |
| the rule, but the sum rounded with ties to even | 0.529 | 2.87e-2 | 1.15e-3 | 2.21e-4 | 2.12e-4 |
| without step 1, as in `accumulate` | 0.250 | 1.82e-2 | 1.12e-3 | 2.21e-4 | 2.12e-4 |

- The third row is where this receipt had stopped. Step 1 was right, and the last rounding was wrong.
- The M2 Max follows the same rule. The products between half a step and one step in `receipts/2026-09-30-t6021-accumulator`
  had a subnormal factor, so step 1 kept them.
- `accumulate` in `tools/ane_accumulator.py` does not have step 1. Its results about order and overflow do not depend on it.

**What this means for a program**

- While nothing can overflow, the order of the K products does not change the sum, whatever the rounding of one product.
- At the default B = 16 the limit is 32,768. Raising B lowers it: 2,048 at B = 20.
- Large products that cancel are the risk of a larger B. When they overflow in both directions, the output is a plain 0.

## Limits

- All device numbers are one M1 and one form of matmul. They are read from the tables of that receipt; the raw outputs
  are not in the repository.
- H13 splits a reduction over 512 and adds the parts as fp16. The model covers one part.
- The overflow rows were compared with that M1 only.

## Reproduce

```sh
python3 receipts/2026-12-24-wb334-binary-point-audit/check_sweep.py MIL_HWX_CHECKOUT   # needs #124
python3 receipts/2026-12-24-wb334-binary-point-audit/replay_m1_sweep.py                # needs numpy
```
