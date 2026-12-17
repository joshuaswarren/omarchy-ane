# ANE_PIN_FAST=1 in ane_direct: the runtime opt-in pins the submitter and finishes a burst 6.0 to 6.7 percent sooner on the base M1, outputs bit-identical

Stacked on #851 (`tools/ane_burst_time.py`, the `--pin-cpu` result this puts into the runtime); the diff against main shows that
PR's commits until it merges.

## The change

`tools/qwen4/ane_direct.py`: with `ANE_PIN_FAST=1`, each thread that calls `Prog.exec_only` (so `exec`, and the `SubmitWorker`
thread) pins itself, once, to the lowest CPU of the cpufreq policies that share the highest `cpuinfo_max_freq`
(`sched_setaffinity(0, ...)` applies to the calling thread only). Off by default. A no-op, with no message, when every policy has
the same maximum or there is no cpufreq tree; a refused pin prints one line to stderr and the call proceeds. 11 new tests in
`tests/test_ane_direct.py` written failing-first (19 in the file); nine mutants (on by default, pins every call, state shared
across threads, wrong CPU, slowest policy, uniform tree pins anyway, a refused pin raises, pins the whole process, a missing tree
raises) are each killed. Full suite: 646 passed, 30 skipped.

`tools/ane_direct_digest.py` (new, 7 tests, five mutants killed): the direct backend of the gap tool discards outputs (its digest
is always 0), so the earlier pin receipts had no output parity. This tool feeds each program a fixed finite fp16 input of the
size the driver reports, runs it three times, refuses a program whose three outputs differ, and prints the sha256 of the output.

## Profile first

Every run reads the drivers' `ane_stats` (busy_ns, jobs), the governor and frequencies, and the CPU of every pass, before and
after (`data/base-m1/*.stats-*`, `*.cpufreq-*`, `placement` below). The profile that motivated it: after an idle gap the
unpinned submitter wakes on an efficiency core and loses 21 to 24 ms of a 190 ms burst (#851); holding the clusters at top
frequency does not help (#848).

## Matched before and after

Guarded row on the 13-inch M1: eight idle-gap runs of the libane direct backend in the order U P P U U P P U (U = environment
untouched, the shipped default; P = `ANE_PIN_FAST=1`, no `--pin-cpu`), gaps 0.5, 3, 0.5 and 3 s, 0.8 s bursts, eight bursts per arm
per gap. Time to finish the first 500 passes of a burst, each P run paired with the neighbouring U runs.

| gap | before (U, median) | after (P, median) | saving, paired | faster in |
|---|---|---|---|---|
| 0.5 s | 211.35 ms | 198.51 ms | **+6.01 %** | 4 of 4 paired runs |
| 3 s | 213.76 ms | 200.64 ms | **+6.65 %** | 4 of 4 paired runs |

Placement (`scripts/placement.py`, `data/base-m1-placement.txt`): passes on the slow cluster in the first 50 ms of a burst, median
over bursts: **0 %** with the opt-in at both gaps, 92 % and 88 % without it. Bursts that took over 200 ms to finish 500 passes:
2 of 8 and 4 of 8 with it, 7 of 8 and 8 of 8 without.

## Bit-exact parity

After every run, under that arm's environment, `tools/ane_direct_digest.py` hashed both programs' outputs on the same fixed input.
All eight digest files are identical (`data/base-m1/summary.txt`):

```
envpack_guN144/out/program-0.anec    59cb9578cb2f793e1d25c89696f1173d37f4a2575662abf9f010f44a4733a66c
envpack_downK144/out/program-0.anec  e3208b12c868a746111e1cd490e38a5b8bf5228f9f134f07feb78bbb7409c34a
```

## Predictions, as filed before the run

| prediction | result | |
|---|---|---|
| saving 8 to 12 percent at both gaps (paired median) | +6.01 % and +6.65 % | **missed**, below the range |
| pinned faster in all 4 paired runs per gap | 4 of 4 and 4 of 4 | held |
| at least 80 percent of the pinned first-50-ms passes on the fast cluster | 100 % (0 % on the slow one) | held |
| every digest file identical | 8 of 8 | held |

Falsifier (a saving under 5 percent at either gap, any digest mismatch, a nonzero rc, or a kernel-log oops, BUG, KASAN, slab or
Unable-to-handle line): did not fire. rc 0, 0 new kernel-log lines.

## Why the saving is smaller than the `--pin-cpu` run

#851 measured 10.77 % and 9.98 % with the gap tool's `--pin-cpu`. The runtime path puts every pinned pass on the fast cluster,
so placement is not the difference. The pinned arm is bimodal: its bursts finish either in 191 to 196 ms (no penalty) or in 202
to 216 ms (a penalty of about 10 % that is not placement, because those passes ran on the fast cluster). Over 200 ms: 6 of 16
pinned bursts here against 3 of 16 in #851 (Fisher exact p = 0.43), and 3 of 16 unpinned bursts here finish under 203 ms
against none in #851. With these counts the two runs are not distinguishable, and the saving across the two runs is 6.0 to 10.8 %
(mean of the four figures 8.4 %). What causes the residual penalty in about a third of pinned bursts is not found here.

## Not done

- **The M1 Max control** (the same A/B on the 16-inch M1 Max; prediction: within 1.5 percent either way and identical digests)
  is queued and has not run: the guard holds it for disk (14 GiB free on that host's home against a 15 GiB floor).
  This receipt says nothing about the M1 Max.
- Default-on is not proposed: a pinned thread cannot use the other performance cores, and what that costs a caller with real
  CPU work between submits is not measured. No existing consumer sets `ANE_PIN_FAST`; which real workload has gaps of 0.2 s or
  longer (Parakeet streaming chunks are the candidate) is open.
- One boot, one host, two programs (the lean 144 gu and down), one pin CPU.

## Reproduce

`tools/ane_burst_time.py --passes 500 data/base-m1/[0-9][0-9]-*.json` regenerates `data/base-m1-summary.analysis.txt`;
`scripts/placement.py data/base-m1` regenerates `data/base-m1-placement.txt`; `scripts/per-burst.py` of #851 regenerates
`data/base-m1-per-burst.txt`. `scripts/run-pin-env.sh` is the run script (stage `tools/ane_gap_response.py`,
`tools/ane_run_lock.py`, `tools/ane_burst_time.py`, `tools/ane_direct_digest.py` and the changed `tools/qwen4/ane_direct.py`
beside it).
