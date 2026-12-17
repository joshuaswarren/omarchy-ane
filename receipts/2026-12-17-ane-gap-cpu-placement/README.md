# Base M1: after an idle gap the ANE submitter wakes on an efficiency core and leaves it within 65 to 190 ms

Receipt plus a small extension of `tools/ane_gap_response.py` (`--record-cpu`, `cluster_view()`, 5 new tests). No driver or
runtime default is changed. It turns an inference in `2026-12-17-ane-idle-gap-response` into a measurement.

The inference: on the base M1 every burst started 14 to 19% above its final level for 50 to 200 ms whatever the gap, a pin
A/B (`2026-12-17-ane-submitter-cpu-cluster`) put a thread on the efficiency cores 16.7% above one on the performance cores,
and pinning to a performance core removed the start penalty in 11 of 12 bursts. The gap tool did not record which CPU the
submitter ran on, so "the submitter wakes on an efficiency core" was not measured.

## Method

Same host, programs and gaps logic as the idle-gap receipt: base M1 (T8103; efficiency cores 0-3 at 2064 MHz, performance
cores 4-7 at 3204 MHz, governor `schedutil`), the lean 144-row gu and down programs through libane (`ane_exec` only), 0.8 s
bursts. The process is **not** pinned. `sched_getcpu()` is read before and after every pass; a pass whose CPU changed is
recorded as moved. Ten bursts after gaps of 10, 0.2, 3, 0.2, 10, 3, 30, 0.2, 3 and 10 s. Run: rc 0, digests equal, no kernel log
lines at all (delta of 0 lines), same boot as the earlier runs.

`python3 tools/ane_gap_response.py --summarize data/base-m1-gap-cpu/result.json` prints the table below
(`data/base-m1-gap-cpu/summary.analysis.txt`); `scripts/migration.py` gives the counts and the migration times
(`data/base-m1-gap-cpu/migration.txt`).

## Results

Share of passes on the efficiency cores by window after the burst start (the figure in brackets is the median pass on the
efficiency cores over the median pass on the performance cores, in percent):

| gap (s) | 0-50 ms | 50-200 ms | 200-400 ms | 400-800 ms |
|---|---|---|---|---|
| 10 | 96% (-32) | 88% (+14) | 0% | 0% |
| 0.2 | 96% (+17) | 91% (+15) | 0% | 0% |
| 3 | 91% (+5) | 62% (+15) | 0% | 0% |
| 0.2 | 86% (-1) | 73% (+15) | 0% | 0% |
| 10 | 91% (+16) | 45% (+15) | 0% | 0% |
| 3 | 90% (-3) | 40% (+19) | 0% | 0% |
| 30 | 92% (+16) | 79% (+15) | 0% | 0% |
| 0.2 | 88% (+17) | 62% (+13) | 0% | 0% |
| 3 | 71% (+14) | 9% (+19) | 0% | 0% |
| 10 | 88% (+18) | 59% (+19) | 0% | 0% |

- The submitter spent 71 to 96% of its first 50 ms of passes on the efficiency cores in all 10 bursts, 0.2 s gaps included, and
  none of it on them from 200 ms on. The last pass on the efficiency cores falls 65.5 to 189.0 ms after the burst start
  (median 150.5 ms); a burst has 111 to 416 passes there.
- In 50 to 200 ms, where both clusters have enough passes, the efficiency-core pass is 13 to 19% above the performance-core
  pass in all 10 bursts, against 16.7% in the pin A/B.
- The 0-50 ms ratios are erratic (-32 to +18) because that window holds only 1 to 25 passes on the performance cores
  (`migration.txt`, 1, 4, 8, 7, 6, 4, 8, 6, 25, 9); those are the thin medians, not a different effect.
- The passes on the efficiency cores account for +8.8 to +33.1 ms of wall time per burst above the burst's final level
  (median about 25 ms), against about 27 ms for the first 400 ms in the idle-gap receipt. The 0-50 ms excess of each burst
  (12.2 to 19.1%, `summary.analysis.txt`) is a similar size in every burst, all of which started on the efficiency cores.

## Predictions, written into the queue label before the run

| prediction | result | |
|---|---|---|
| in 8 or more of 10 bursts, 70% or more of the 0-50 ms passes on CPUs 0-3 | 10 of 10 (71 to 96%) | held |
| in 400-800 ms no burst has more than 10% of passes on CPUs 0-3 | 0% in all 10 | held |
| median pass on CPUs 0-3 at least 10% above CPUs 4-7 in the 0-50 and 50-200 ms windows of bursts that have both | 50-200 ms: 10 of 10 (+13 to +19). 0-50 ms: 6 of 10 (+14 to +18; -32, +5, -1, -3 outside), on 1 to 25 passes | half missed (0-50 ms window too thin) |
| bursts with 70% or more on CPUs 0-3 early show a 0-50 ms excess of 10% or more; bursts under 30% show under 5% | all 10 bursts have 71% or more and 12.2 to 19.1% excess; no burst under 30% | first half held, second half not testable |
| falsifier: under 30% of 0-50 ms passes on CPUs 0-3 in 5 or more bursts; or an excess within 5% either way; or rc, digest or kernel log | none | not fired |

## What this closes and what it does not

- The unpinned start-of-burst penalty on the base M1 is a wake onto the efficiency cores followed by a move to the
  performance cores 65 to 190 ms later, at a cost of about 25 ms of wall time per wake (8.8 to 33.1 ms). That was an inference
  after the idle-gap and pin receipts and is now measured directly: both the CPU and the pass time are in the same run.
- It does not say why the scheduler places the thread there, and it does not measure a fix. The pinned runs in the idle-gap
  receipt (11 of 12 bursts within 4.0% at 0-50 ms) are the evidence that moving the submitter off the efficiency cores removes
  the cost; nothing here recommends pinning as a default, and an earlier receipt found it unsafe as one. The cost is
  per wake and nothing after 200 ms, so it matters only for work that wakes the ANE from sleep often.
- One boot, one run of 10 bursts. `sched_getcpu` is sampled at pass boundaries (a pass is two programs, about 0.4 ms), so a
  migration inside a pass shows as moved (1 to 8 per burst in the first 50 ms) and is left out of the cluster shares.
- The M6 and the M1 Max are not covered: neither showed a start-of-burst penalty in the idle-gap receipt.

## Reproduce

Stage `tools/ane_gap_response.py`, `tools/ane_run_lock.py` and `tools/qwen4/ane_direct.py` next to `scripts/run-gap-cpu.sh`
(with `ANE_LIBANE`, `GU`, `DN` set) and run it on a two-cluster M1. `python3 -m pytest tests/test_ane_gap_cpu_view.py` needs no
hardware.
