# M6 completion wait: the default call_spin_us=512 is the fastest setting, and lowering it costs 3 to 4 percent

One boot of the M6 Mac mini (two ANE engines, `ane_h18` module with `pmc_floor=0`, no `callm` verb), the dual-engine wavefront
bench of #841 in serial mode (spec32, 16 programs per engine, 24 pairs per block). Twelve blocks, each at its own value of the
loaded module's `call_spin_us`, in the order 512 0 64 64 0 512 512 0 64 64 0 512. The parameter is a 0644 module parameter, so
there is no reload; it was read back after every write and restored to 512 on exit.

`call_spin_us` is how long the driver polls for the finish event with `cpu_relax` after the doorbell before it backs off into
`usleep_range(call_sleep_lo_us, call_sleep_hi_us)` (4 to 8 us here). A call is 280 to 340 us, so at 512 the waiter never
sleeps. The earlier profile (`2026-12-17-m6-dual-ane-profile`) argued that from the code and did not test it.

## Result

Per-block median over 24 pairs, then the median over the four blocks of each setting. The paired column compares each block
with the mean of the nearest 512 block before it and after it in run order (the order is ABBA-shaped, so those are the
neighbours), which cancels drift that a pooled median does not.

| call_spin_us | single engine (32 calls) | dual engine (2 x 16 calls) | single / dual | paired vs 512, single | paired vs 512, dual |
|---|---|---|---|---|---|
| 512 (default) | 10781.8 us | 5222.9 us | 2.064 | | |
| 0 | 11117.6 us | 5314.1 us | 2.092 | +2.81 %, slower in 4/4 | +1.89 %, slower in 4/4 |
| 64 | 11183.5 us | 5309.0 us | 2.107 | +3.42 %, slower in 4/4 | +1.98 %, slower in 4/4 |

- No setting was faster than 512 on either arm. Polling longer cannot help: 512 us already exceeds the call.
- Sleeping at 0 or 64 costs 10 to 13 us per single-engine call (a call is about 337 us of wall at 512), and the dual wall rises
  by about 90 us over 16 calls per engine. The single / dual ratio rises a little (2.06 to 2.09 and 2.11) only because the
  single arm gets slower by more than the dual arm; the dual wall itself is slower at both lower settings.
- Every block's per-engine digests equal their solo runs (the bench refuses otherwise), the bench returned 0 in all twelve
  blocks, the parameter read back correctly each time and was restored to 512, and the kernel log did not change during the run
  (0 new lines).
- So the completion wait is not hiding a speedup: the host share of about 5 percent measured in the earlier profile is not in
  the wait. What it is in is not decided here. The bench's own per-call path (a debugfs write and read from Python) is in that
  wall time, and it was not separated from the driver's submit path.

## Predictions, as filed before the run

| prediction | result | |
|---|---|---|
| spin 0 slower than 512 by 1 to 6 percent on the single-engine arm | +2.81 % paired (+3.1 % pooled) | held |
| spin 0 slower than 512 by 1 to 8 percent on the dual arm | +1.89 % paired | held |
| spin 64 within 2 percent of 512 on both arms | single +3.42 %, dual +1.98 % | half missed: the single arm is outside, the dual arm is just inside |
| no setting faster than 512 by 1 percent or more | none faster | held |

Falsifier (any setting at least 2 percent faster than 512 on either arm in both the pooled and the paired medians, a digest
mismatch, a nonzero rc, a parameter that did not read back, or any Oops, BUG, KASAN, slab or Unable-to-handle line): did not
fire. The closing clause of the ticket (if spin 0 were within 1 percent of 512 the wait would be ruled out as part of the host
share) did not apply: it costs about 3 percent, so the wait is part of the host share at 512 only in the sense that the default
already minimizes it.

## What this does not show

- The driver's `busy_ns` per job (`data/busy-per-job.txt`) moves by 0.5 to 1.4 percent between settings, much less than the
  wall time does, and the 512 blocks alone range from 310.6 to 327.1 us per job on engine 0. It cannot resolve this effect and
  is reported, not used.
- Four blocks per setting, one boot, one program set, plain calls only. 4 of 4 blocks slower is a sign test with p = 0.06
  one-sided for each setting taken alone; the size of the effect is consistent across settings and across both arms.
- Not measured: CPU time. Polling holds a core for the whole call; sleeping frees it. For a caller that needs that core, a
  lower setting might be the right trade for 3 percent of wall time. This receipt measures wall time only.
- The fast state seen in earlier profiles (about 280 us per call, device) showed up here only in two of the four 512 blocks
  (blocks 01 and 12: single-arm minimum 8965 and 8969 us against 10210 to 11055 us in the other ten blocks, two of them at
  512). Two of the four 512 blocks against none of the eight others is not significant (p = 0.09, the share of placements of
  two such blocks among twelve that fall inside the four 512 blocks), and it is reported as an observation, not a finding. The
  two-level behaviour stays unexplained.
- The module still has the unresolved heap-corruption oops on the plain-call path (`2026-12-17-m6-ane-h18-slab-oops`). This run
  made 18,816 plain calls on that path (the drivers' job counters, both engines) and the kernel log did not change.

## Reproduce

`tools/ane_spin_ab.py --baseline 512 data/spin-sweep/[0-9][0-9]-*.json` regenerates `data/summary.analysis.txt`;
`scripts/busy-per-job.py data/spin-sweep` regenerates `data/busy-per-job.txt`. `scripts/run-spin.sh` is the run script
(stage `tools/ane_chain.py`, `tools/ane_wavefront.py`, `tools/ane_wavefront_bench.py` from #841, `tools/ane_spin_ab.py` and a
spec32 manifest beside it). `tests/test_ane_spin_ab.py` has 8 tests of the analysis, written failing-first; six mutants of
`ane_spin_ab.py` (pooled instead of neighbour pairing, no digest check, flipped sign count, one-sided neighbours, wrong key,
no baseline check) are each killed by at least one of them.

Stacked on #841 (the serial-mode bench); the diff against main shows that PR's commits until it merges.
