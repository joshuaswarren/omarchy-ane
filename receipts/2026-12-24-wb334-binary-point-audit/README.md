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
  `output` has it (#945), and section 4 checks it.

**What this means for a program**

- While nothing can overflow, the order of the K products does not change the sum, whatever the rounding of one product.
- At the default B = 16 the limit is 32,768. Raising B lowers it: 2,048 at B = 20.
- Large products that cancel are the risk of a larger B. When they overflow in both directions, the output is a plain 0.

## 4. Second audit: #945 at `e45a11d`, with main `d767091` merged in, and mil-hwx-compiler `5c852be`

After #946 to #949 here and #123 to #125 of the compiler were merged. Offline again.

**Encoding: no difference, also on descriptors the compiler never wrote.** The earlier comparisons used words and programs
of the reference compiler. `check_streams.py` makes 24,000 random task streams of the six targets: KernelCfg or MacCfg
left out, either order, every form of register record, an extra header word.

| | |
|---|---|
| Task descriptors | 69,894 |
| KernelCfg left out | 15,161 |
| MacCfg left out | 10,017 |
| A reading outside 4 to 31 | 8,116 |
| The C++ `taskBinaryPoints` and `descriptor_binary_point` differ | 0 |

- `check_sweep.py` on the merged compiler gives the counts of section 2: 1,186 right, 38 show none, 0 wrong.
- One difference is outside the streams above: an H13 descriptor with an fp16 kernel and no MacCfg. The C++ reads 20 and
  `ane_td_ne.py` shows `-`. No H13 program has such a descriptor: H13 writes every word.

**Overflow: `output` and `accumulate` had two rules in one file.** #945 brought `output` with its own lines for an
overflow. Its merge of main kept `accumulate` and `can_overflow` of #946 beside them. They agree on every measured row
and differ in one case:

| Products at B = 20, in this order | `accumulate` | `output` of #945 |
|---|---|---|
| 1024, 1024, -2048: the sum overflows, then one product the other way | 0 | +inf |
| -1024, -1024, -1024, 2048 | 0 | -inf |
| 2048, -1024, -1024, -1024: the product first | +inf | +inf |

- No row of either receipt has the case, so neither answer is measured. `accumulate` adds infinities as IEEE does. #945
  gave 0 only when single products overflow on both sides.
- `output` is now `kept_products` (step 1), then `accumulate`, then `fp16`. So the file has one rule, and `can_overflow`
  speaks about `output` too. The first row on an engine would tell which rule is right.
- `output` took any number. A factor that fp16 cannot hold was multiplied as it was, and infinity times 0 counted as a
  product of 0. Both are refused now, and so is a binary point outside 4 to 31.
- `accumulate` alone, rounded to fp16, gives 163 of the 218 outputs of `rows.json`. That was all main had.

**Which lines of the rule the checked-in outputs hold** (`rule_parts.py`, one line changed at a time):

| Rule | M1, of 96 | M2 Max, of 122 |
|---|---|---|
| the rule | 96 | 122 |
| no product is lost (step 1 left out) | 61 | 102 |
| a subnormal factor counts as -15 | 92 | 122 |
| a subnormal factor counts as its own exponent | 91 | 120 |
| a product tie goes to the even step | 95 | 122 |
| a product is cut toward zero | 62 | 111 |
| a tie of the sum goes to the even fp16 number | 94 | 122 |

So one output here holds "ties away from zero" for a product, and two hold it for the sum. The receipt of the rule has the
full counts: 1,536 on the M1 and 2,304,000 on the M2 Max. Those outputs are not in the repository, and I did not check them.

**K order and cancellation under the whole rule**

- Step 1 drops none of the 65,536 products of the random row at B = 31. So index order still gives 158 overflows and the
  reversed order 159.
- The order of the factor pairs changes no output that cannot overflow. The tests try every order of 2 to 5 pairs and
  shuffles of 500, with subnormal factors and lost products among them.
- A small product beside large ones that cancel survives only when its factors keep it. With factors of exponents -8 and
  -8 it does. One of exponents -8 and -9 is lost in every order, although it is over one step.
- Step 1 costs more than the rounding. A lost product can be just under two steps, and a kept one is off by half a step
  at most. 256 products just under two steps, all of one sign, give 0 where the exact sum is almost 2^-7 at B = 16.
- Parts that are added as fp16 numbers lose what one sum keeps: 512 + 2^-16 is 512 in fp16. This is how mil-hwx-compiler
  adds more than 512 products on H13. No engine ran this case.

**Found on the way, not changed**

- `t6021_grid` in `tools/qwen_precision.py` rounds a matmul output under 2^-6 to the nearest multiple of 2^-16. Applied to
  the exact sum it gives 102 of the 122 probe-3 outputs, the same 102 as leaving step 1 out.
- `ane-run --check matvec` keeps its limits in ulp, as #943 and #945 say.

## Limits

- All device numbers are one M1 and one form of matmul. They are read from the tables of that receipt; the raw outputs
  are not in the repository.
- H13 splits a reduction over 512 and adds the parts as fp16. The model covers one part.
- The overflow rows were compared with that M1 only.

## Reproduce

```sh
python3 receipts/2026-12-24-wb334-binary-point-audit/check_sweep.py MIL_HWX_CHECKOUT   # needs #124
python3 receipts/2026-12-24-wb334-binary-point-audit/replay_m1_sweep.py                # needs numpy
python3 receipts/2026-12-24-wb334-binary-point-audit/check_streams.py MIL_HWX_CHECKOUT # needs g++
python3 receipts/2026-12-24-wb334-binary-point-audit/rule_parts.py
```
