# Base M1: pinning the ANE submitter to a performance core finishes a burst 10 to 11 percent sooner after an idle gap

The base M1 (in-tree `ane` module, `schedutil`, performance cores 4-7 at up to 3204 MHz, efficiency cores 0-3 at up to
2064 MHz). Earlier receipts showed that after an idle gap the first 50 ms of a burst run 15 to 19 percent slower
(`2026-12-17-ane-idle-gap-response`), that the unpinned submitter wakes on an efficiency core and leaves it within 65 to 190 ms
(`2026-12-17-ane-gap-cpu-placement`), that a pass on the efficiency cores is 16.7 percent slower
(`2026-12-17-ane-submitter-cpu-cluster`), and that holding the clusters at top frequency across the gap does not help
(`2026-12-17-base-m1-ane-boost-hold`, #848, not yet merged when this was written). What was missing is the wall-clock figure for a caller that pins: the pinned and
unpinned arms in those receipts were not interleaved on a fixed amount of work. This is that figure.

## Method

`tools/ane_burst_time.py` (new, 7 tests) turns every burst of an `ane_gap_response` result into the time at which its first N
passes finished (N = 500: 1000 `ane_exec` calls of the lean 144 gu and down programs, about 190 ms of work), and pairs each
pinned run with the nearest unpinned runs before and after it in run order, which cancels drift that pooled medians do not.

One guarded row, eight runs of the libane direct backend in the order U P P U U P P U (U = submitter unpinned, P = pinned to CPU 4,
the first CPU of the fastest cpufreq policy), each with gaps of 0.5, 3, 0.5 and 3 s and 0.8 s bursts. Eight bursts per arm per gap.
Digests are checked by the tool, the kernel log is diffed, rc 0, 0 new kernel-log lines.

## Result

| gap | unpinned (median) | pinned (median) | saving, paired | pinned faster in |
|---|---|---|---|---|
| 0.5 s | 216.71 ms | 192.90 ms | **+10.77 %** (23.8 ms) | 4 of 4 paired runs |
| 3 s | 213.74 ms | 192.37 ms | **+9.98 %** (21.4 ms) | 4 of 4 paired runs |

Every burst (`data/base-m1-per-burst.txt`): pinned 189.1 to 210.3 ms at the 0.5 s gap and 188.3 to 201.9 ms at the 3 s gap,
unpinned 210.7 to 223.7 ms and 204.6 to 224.3 ms. At each gap the slowest pinned burst (210.3 and 201.9 ms) is faster than the
fastest unpinned burst (210.7 and 204.6 ms), the first margin by 0.4 ms. The pinned medians match the steady-state work (1000
calls at about 191 us = 191 ms), so a pinned caller pays almost nothing for the wake and an unpinned one pays 21 to 24 ms of
every burst.

## Predictions, as filed before the run

| prediction | result | |
|---|---|---|
| pinned saves 4 to 12 percent after both the 0.5 s and the 3 s gap (paired median) | +10.77 % and +9.98 % | held (the range was wide) |
| pinned faster in all 4 paired runs per gap | 4 of 4 and 4 of 4 | held |

Falsifier (a saving under 2 percent at either gap, a digest mismatch, a nonzero rc, or a kernel-log oops, BUG, KASAN, slab or
Unable-to-handle line): did not fire.

## Not done

- **The M1 Max control.** A matched row for the 16-inch M1 Max (same tool, programs, gaps and order; prediction: within 1.5
  percent either way, because that chip showed no idle-gap or cluster effect) is queued and has not run: it sits behind two
  older rows in that host's queue. It is not part of this receipt. Without it, nothing here says the effect is absent on the
  M1 Max, only that the earlier gap data did not show one.
- **No code change.** This measures what a pinned caller gains. It does not add a pin to any runtime: where to apply it (a
  libane-side option for bursty callers, or a scheduler hint from the driver), what a pinned caller costs the performance core it
  occupies, and which real workload has gaps of 0.2 s or longer, are open. Back-to-back calls are not affected: the unpinned
  submitter leaves the efficiency core within 190 ms.
- One boot, one host, one program pair, a single pin CPU (4). The tool has tests and six killed mutants (pass end as the start of
  the last call, inverted saving, short bursts accepted, one-sided neighbours, no arm check, first neighbour in place of the
  mean); `scripts/run-pin-burst.sh` has none.

## Reproduce

`tools/ane_burst_time.py --passes 500 data/base-m1/[0-9][0-9]-*.json` regenerates `data/base-m1-summary.analysis.txt`;
`scripts/per-burst.py data/base-m1 500` regenerates `data/base-m1-per-burst.txt`. `scripts/run-pin-burst.sh` is the run script
(stage `tools/ane_gap_response.py`, `tools/ane_run_lock.py`, `tools/ane_burst_time.py`, `tools/qwen4/ane_direct.py` beside it).
