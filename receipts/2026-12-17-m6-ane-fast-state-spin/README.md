# M6: the fast per-call state does not depend on call_spin_us (24 blocks, p = 0.67); a pooled lean is not significant

Follow-up to `2026-12-17-m6-ane-completion-spin` (#847, which this branch is stacked on). That receipt swept `call_spin_us`
over 512, 0 and 64 and noted, as an observation and not a finding, that the fast single-engine state (about 280 us per call, under
9.8 ms for the 32 serial calls, against 330 to 360 us) showed up only in two of the four 512 blocks and in none of the eight others
(Fisher exact p = 0.09). This run asks whether that is the spin setting or chance.

Same module (`ane_h18`, `pmc_floor=0`), same bench (#841, serial mode), same run script, same hashes, same boot as the first
sweep. 24 blocks alternating 512 and 0 in the order 512 0 0 512, six times, 24 pairs per block. A pair counts as fast when its
single-engine time is under 306 us per call. The parameter was read back after every write and restored to 512. rc 0, 0 new
kernel-log lines, 37,632 plain calls on the path with the unresolved oops (the drivers' job counters, both engines).

## Result

| call_spin_us | blocks | blocks with at least one fast pair | fast pairs |
|---|---|---|---|
| 512 | 12 | 5 | 20 of 288 |
| 0 | 12 | 3 | 5 of 288 |

Fisher exact, two-sided, on blocks with a fast pair: p = 0.67. The fast state is not tied to the setting at the level this run can
see. About a third of the blocks (8 of 24) contain it, at both settings.

The wall-time effect of #847 replicates in direction: spin 0 is slower than the neighbouring 512 blocks on the single-engine arm
by +1.33 % and on the dual arm by +2.10 %, each in 12 of 12 blocks (the first sweep: +2.81 % and +1.89 %, 4 of 4). Both runs are
inside the filed ranges (1 to 6 % and 1 to 8 %); the single-engine figure is smaller here. The drivers' `busy_ns` per job on
engine 0 has medians of 320.9 us at 512 and 324.1 us at 0 (+1.0 %), with the same block-to-block spread as before.

## Predictions, as filed before the run

| prediction | result | |
|---|---|---|
| at least 2 and at most 8 of the 24 blocks contain a fast pair, spread over both settings | 8 blocks (5 and 3) | held, at the upper bound |
| Fisher p above 0.1 on blocks with a fast pair | 0.67 | held |

Falsifier (p below 0.05, or a nonzero rc, a digest mismatch, a parameter that did not read back, or a kernel-log oops, BUG, KASAN,
slab or Unable-to-handle line): did not fire.

## What this does not show

- Pooling the two sweeps (post hoc, not a planned test) gives 7 of 16 blocks with a fast pair at 512 against 3 of 20 at the other
  settings, p = 0.073 (`data/fast-state-first-sweep.txt` and `data/fast-state.txt` are the inputs). Not significant, and the
  direction is the same as the first sweep's, so a small dependence is not excluded; 24 blocks cannot exclude an effect that
  size.
- The pair counts (26 of 384 at 512 across both sweeps, 5 of 480 at the others) are given for completeness and are not tested:
  the pairs of one block are not independent, which is why the test is on blocks.
- What puts a block into the fast state is not found here. The module's `pmc_floor` stays off (the earlier finding that
  `pmc_attach` has an out-of-bounds access on this kernel still stands), and the system-controller sensors are not sampled (that
  row is held until the unresolved oops has a safe guard).
- One boot, one program set, plain calls only.

## Reproduce

`scripts/fast-state.py data/spin-sweep-2` regenerates `data/fast-state.txt`; the first sweep's table comes from
`scripts/fast-state.py` on the data of `2026-12-17-m6-ane-completion-spin`. `tools/ane_spin_ab.py` (from #847) regenerates
`data/summary.analysis.txt` and `scripts/busy-per-job.py` (also #847) `data/busy-per-job.txt` from the same blocks. The run was
`run-spin.sh` of #847 with `SPINS="512 0 0 512 512 0 0 512 ..."` (six repeats). `scripts/fast-state.py --selftest` checks the
Fisher test against the exact 2 x 2 count (6 of 66) and the pair counter on fake blocks.
