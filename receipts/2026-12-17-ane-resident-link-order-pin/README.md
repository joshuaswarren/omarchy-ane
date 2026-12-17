# Linking programs in contiguous blocks does not beat `ane_resident_group`'s order: the filed prediction failed on both chips

Follow-up to #838. Receipts and measurement scripts only, no libane change. #838 ended with a hypothesis: past six programs on
one fd the link order matters, because programs that run back to back should share a link set. This tests it, and it failed.

**Result.** Linking each program only to its own contiguous block of at most six programs costs the same as not linking at all
(within 2.01 us at every K on both chips) and 27 to 59 us more per call than `ane_resident_group`. All five filed predictions
were missed on both chips. A cost model fitted after the runs explains every measured cell, and under it `ane_resident_group`'s
order is already the exact minimum for K = 7 to 12, so there is no better link order to find.

Hosts: a 13-inch M1 (T8103, ABI 1), kernel 7.3.0-6-1-ARCH, boot 11a39461, and a 16-inch M1 Max (T6001, ABI 1), kernel
7.3.0-6-2-egpu-ARCH, boot 183f8cee. Each ran as one guarded-queue ticket. libane and `ane/` are byte-identical to the #836 merge
(`libane.a` sha256 `a737b8a6350d491f5e426b7f57d1d39e45562853c060ea0e00b3aea29c2c3e6a` on both hosts, identical to the library
built for #838's runs);
`ane-pin` sha256 `38d75f7edb8923d232faaf72cc0cb8765628c08a4fd28143c35789871e9d9c3f` on both. The run files record a host label
(`base-m1`, `m1-max`) instead of the host name.

## What was tested

K = 7, 8, 10 and 12 programs on one fd, the two Qwen4 S=128 envelope programs (gate-up, down) cycled to length K, each its own
`ane_nn` with its own buffers, called round-robin 2000 times. Three arms:

- `s` nothing linked.
- `g` `ane_resident_group()`, which links each program to the lowest-index peers that fit.
- `b` block-pinned: programs 0..K-1 cut into ceil(K/6) contiguous blocks, every program linked to every other program in its own
  block only, using the public `ane_resident_link()`. Every job in a block then names the same buffers.

Per K, all six orders of the three arms (each arm leads twice and every aligned triple of runs holds each arm once), 18 runs. Four
repeat-floor runs bracket the sweep. 76 runs per host, all rc 0, every output digest identical within each K across all three arms,
driver busy per job within 1.2% between arms (`b`/`g` 0.988 to 1.011 on the M1, 0.997 to 0.999 on the M1 Max).

## The prediction, filed before any block run

`scripts/link-order-model.py` replays libane's linking loop and counts, per cycle, the switches whose named buffer set changes. That
is the model #838 fitted after the fact; here it was used forward. It gives 2/7, 3/8, 5/10, 7/12 changing switches for the group's
order and 2/7, 2/8, 2/10, 2/12 for the block order (`data/link-order-model.txt`). With `tax = floor + changing/K x (unlinked tax -
floor)` that predicted: no difference between `g` and `b` at K=7 (a control, both change the set at 2 of 7 switches); block tax
below group tax at K=8, 10 and 12 by about 8, 19 and 26 us on the M1 and 10, 24 and 33 us on the M1 Max.
Falsifiers filed with the queue row: a K=7 gap above 5 us, block tax not below group tax at any of K=8, 10, 12, a K=12 gap under
10 us, a digest mismatch, busy per job off by more than 5%, a nonzero rc.

## Result

Microseconds per call (tax = wall minus the driver's busy time per job). "Wall change" is the median over the six aligned
triples of block wall against group wall in the same triple; in every one of the 24 triples per host the block arm was slower.

13-inch M1 (`data/m1`), repeat floor 8.39:

| K | unlinked | group | block | block - group | block, predicted | wall change, block vs group |
|---|---|---|---|---|---|---|
| 7 | 70.64 | 27.07 | 72.34 | +45.27 | 26.17 | +27.9% |
| 8 | 70.65 | 34.52 | 72.09 | +37.57 | 23.96 | +22.5% |
| 10 | 73.75 | 41.87 | 71.74 | +29.87 | 21.46 | +16.3% |
| 12 | 74.43 | 47.49 | 74.79 | +27.30 | 19.40 | +13.1% |

16-inch M1 Max (`data/m1max`), repeat floor 13.46:

| K | unlinked | group | block | block - group | block, predicted | wall change, block vs group |
|---|---|---|---|---|---|---|
| 7 | 96.69 | 37.74 | 96.33 | +58.59 | 37.24 | +11.8% |
| 8 | 96.38 | 45.21 | 95.42 | +50.21 | 34.19 | +10.5% |
| 10 | 95.30 | 54.86 | 94.96 | +40.10 | 29.83 | +8.1% |
| 12 | 96.13 | 62.30 | 96.98 | +34.69 | 27.24 | +6.8% |

The K=7 control missed by 45 us (M1) and 59 us (M1 Max) against a 5 us limit; the block arm was slower than the group arm at every
K, where it was predicted faster; at K=12 the group arm is 27 us (M1) and 35 us (M1 Max) cheaper, where the block arm was predicted
at least 10 us cheaper. `data/*/analysis.txt` prints all five checks as MISSED for both hosts. The group arm still matches the model #838 fitted, which is why that model looked right.

## Why: a model fitted after the runs (post-hoc)

The block arm sits on the unlinked figure at every K, so a switch between two jobs with equal named sets is not what makes the
group's order cheap. Counting how many programs' buffer sets a cycle swaps in and out of the DART fits both arms. A switch whose
jobs name `N(i)` and `N(i+1)` costs in proportion to `|N(i) xor N(i+1)|` programs; an unlinked switch swaps 2 (one out, one in), so
`tax = floor + (programs swapped per cycle) / 2K x (unlinked tax - floor)`. For the group's order every changed switch swaps exactly one
program for another, which is why counting changed switches also fits it. A block boundary swaps two whole blocks, and over a cycle
that averages exactly the unlinked cost, whatever the block size.

`scripts/post-hoc-fit.py` (`data/post-hoc-fit.txt`): this model misses the measured tax by at most 2.79 us over all 16 cells (both
arms, four K, two chips), where the changed-switch model misses the block arm by 46 to 70 us. It was written after seeing the block
data and has no free parameter, but that makes it a description of these runs, not a confirmed law. It has not been tested on any
program shapes other than gate-up and down, which have different tile sizes and are weighted equally here.

`scripts/optimum-order.py` (`data/optimum-order.txt`) searches every way of giving each job a six-program set (its own program and five
peers) and finds the minimum programs swapped per cycle: 4, 6, 8, 10, 12, 14 for K = 7 to 12, which is what `ane_resident_group`
does (2(K-5)); the block order costs 2K, the same as unlinked. Sets of fewer than six programs were not searched.

## What this means, and what it does not show

- No change to the link order is worth making: under the fitted measure `ane_resident_group`'s order is the minimum, so the
  tax past six programs is set by how many peers fit (five), not by the order. Linked tax approaches the unlinked figure as K
  grows (`floor + (K-5)/K x (unlinked - floor)`). Raising the per-program capacity would be the lever; that is not tested here.
- #838's tables and its fit of the group's order are unchanged and still correct; its point 3 and the closing hypothesis were wrong
  as a general rule, and that receipt now carries a note saying so.
- Two program shapes, round-robin only, K up to 12, remap cost only. End-to-end block figures stay #836's 1.52x (M1) and #837's 1.18x
  (M1 Max).

## Reproduce

```
bash scripts/build-pin.sh <tree with libane/, ane/ and scripts/ane-pin.c>
SRC=<tree> ROOT=<output dir> HOSTLABEL=<label> bash scripts/run-pin.sh
python3 scripts/analyze-pin.py <ROOT>/pin-*/runs.txt
python3 scripts/post-hoc-fit.py && python3 scripts/optimum-order.py 12
```

`run-pin.sh` stops on the first nonzero rc and writes its own `DONE` line; `analyze-pin.py` exits 1 on a digest mismatch, a nonzero
rc, a missing `DONE`, an unparsed run or a K without 18 runs, and prints a missed prediction as a result with exit 0. It was
checked against a stub binary with a planted digest mismatch, a planted nonzero rc and a stub where block linking gives no benefit
(printed as MISSED, exit 0) before the hosts ran it. No kernel module was loaded or changed and no host was rebooted.
