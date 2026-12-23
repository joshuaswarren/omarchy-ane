# M6 Dual-ANE batched A/B on the healthy boot: the batch-size advantage is boot state

Repeats the batched A/B of the merged `2026-12-21-m6-dual-ane-n-sweep` receipt on the boot
`8a74c7bf`, at 16.0 h uptime, with the byte-identical script and spec hashes the `35cbef7c` run
used. That receipt reports four 4-program batches beating one 16-program batch by 6-8 %. Here the
ordering reverses.

## What ran

- Host: M6 Mac mini, kernel `7.3.0-m6-union+`, module sha256 prefix `95c5f3bd9b546cb6`,
  `pmc_floor=1`, both engines present, no held slots.
- Design, unchanged from the earlier run: one bench invocation at n=16 against the 32-program spec
  against four invocations at n=4 against four disjoint 8-program subsets that keep the same
  program-to-engine mapping. Both arms cover the same 32 programs over 6 pairs, 16 per engine, so
  the per-batch open, load and teardown of the four-batch arm is inside the measured sum.
- 5 reps, 25 bench invocations. Every invocation rc 0; every kernel-log delta has zero bad lines
  and zero engine event-address warnings.
- Script `scripts/ane-batch-ab.sh`, sha256 prefix `16f88df56e8f6e07`, identical to the file that
  produced the earlier data. Spec prefixes `1c6f4e` (full), `612dca`, `cc9b6e`, `619c12`, `f8e336`.

## Result

| rep | one batch (us) | four batches (us) | one / four |
|---|---|---|---|
| 1 | 5076 | 5086 | 0.998 |
| 2 | 5002 | 5074 | 0.986 |
| 3 | 4666 | 5089 | 0.917 |
| 4 | 4554 | 4671 | 0.975 |
| 5 | 4588 | 5160 | 0.889 |

Median per-rep ratio 0.975, spread 0.109. So on this boot one 16-program batch is 2.5 % faster
than four 4-program batches. The earlier boot measured median 1.058 with spread 0.296, the other
direction.

## Prediction, filed in the ticket label before the run

- Predicted: median one/four at or below 1.06, per-rep spread at or below 0.30. **Held** (0.975,
  0.109).
- Falsifiers: median one/four above 1.10, any invocation rc nonzero, any bad or wedge line in a
  kernel-log delta. **None fired.**

## What changed between the boots

Both arms got faster on this boot, unequally:

| arm | earlier boot | this boot | change |
|---|---|---|---|
| one n=16 batch | 6649 | 4666 | -29.8 % |
| four n=4 batches | 6136 | 5086 | -17.1 % |

The degraded state penalised the large-batch dual arm more than the sum of four small ones, which
is what produced the earlier ordering. On a healthy boot the large batch's lower per-batch overhead
wins instead. This matches the earlier finding that the degraded boot slowed the dual arm by
34-84 % for n>=6 while leaving the single arm within 2 %.

The per-subset detail shows the same thing at finer grain:

| subset | earlier boot median (spread) | this boot median (spread) |
|---|---|---|
| A | 1379 (1.065) | 1287 (1.104) |
| B | 2057 (1.796) | 1267 (1.117) |
| C | 1314 (1.181) | 1274 (1.119) |
| D | 1371 (1.816) | 1274 (1.106) |

On the earlier boot subsets B and D were bimodal, sometimes near 1300 us and sometimes above 2300.
On this boot all four subsets are tight and nearly equal. The slow batches reported earlier were a
property of that boot, not of those program subsets.

## What this closes and what it does not

Closes: the batch-size ordering in the earlier receipt is boot state, in the same way that
receipt's n=4 peak and n=8 collapse turned out to be. A batch-size recommendation should not be
drawn from the earlier boot.

Does not close:

- The mechanism behind the degraded boot is still unidentified. Two boots, one variable changed at
  a time, no cause established.
- The RX 7600 was 52-99 % busy with another workload on the same host for the whole run, recorded
  per rep in `data/batchab-rerun.tsv`. GPU load is not a controlled variable here, though each rep
  compares its two arms under the same conditions.
- Another owner ran ANE rows on the same host minutes before this one. The guard serialises ANE
  rows with a settle gate, so there was no overlap, but the host was in shared use.
- The median of per-rep ratios (0.975) and the ratio of arm medians (4666/5086 = 0.917) differ,
  because the two arms do not move together across reps. The per-rep ratio is the matched
  comparison and is the statistic the prediction was filed against.

## Files

- `data/batchab-rerun.tsv`: the per-rep summary as written by the script.
- `data/batchab-rerun-arms.tsv`: per-arm dual and single medians, one row per rep and arm.
- `scripts/ane-batch-ab.sh`: the harness, byte-identical to the file that ran.
