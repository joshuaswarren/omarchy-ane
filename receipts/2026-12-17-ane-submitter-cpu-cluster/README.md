# Which CPU cluster the ANE submitter runs on: +16.7% per call on the base M1, +2.6% on the M6

Receipt plus one new tool (`tools/ane_cpu_pin_ab.py`, 7 tests). No driver or runtime default is changed.

Question: the idle-gap runs (`2026-12-17-ane-idle-gap-response`) saw two per-call levels alternating on both chips. Does the
cluster the submitting thread runs on set the level?

Answer: on the base M1 yes (efficiency cores 16.7% slower than performance cores, every arm); on the M6 no (2.6%), and the
M6's two levels persist with the thread pinned to either cluster.

## Method

`tools/ane_cpu_pin_ab.py`: arms of back-to-back passes over a fixed program set with the submitter pinned to one CPU (or free,
label U). `sched_getcpu()` is read before and after every pass; a pass that moved is left out of per-cluster figures; a pinned arm
that ran elsewhere in more than 1% of its passes aborts the run; a digest change or the call cap aborts it; the original
affinity is restored on every exit. Per host: one free arm of 1.5 s, then 8 blocks of F S S F of 0.25 s each, F pinned to a CPU
of the faster cluster, S to a CPU of the slower one, CPUs alternating inside each cluster. The tool's own summary takes medians
over single calls. A pass on the base M1 is two programs of different length (about 160 and 217 us), and on the M6 eight, so
a per-call median sits between modes. The figures below are therefore on a basis of whole passes (the mean call wall of a
pass, median over passes; `scripts/pass-level.py`, `data/pass-level.txt`); the per-call figures the tool prints are given
beside them and agree on the ratios.

- Base M1 (T8103, governor `schedutil`): F = CPUs 5 and 7 (performance cores 4-7, 3204 MHz), S = CPUs 1 and 3 (efficiency
  cores 0-3, 2064 MHz). Lean 144-row gu and down programs through libane, `ane_exec` only.
- M6 Mac mini (`ane_h18` sha256 prefix `95c5f3bd`, `pmc_floor=0`, engine 0, 8 programs of `spec32.json`, plain debugfs calls):
  F = CPUs 8 and 10 (cpufreq policy 0, CPUs 0 and 7-11, 4788 MHz), S = CPUs 2 and 5 (policy 1, CPUs 1-6, 2940 MHz), governor
  `performance` on both.
- Both runs: rc 0, no Oops, BUG, KASAN, slab or Unable-to-handle line in the kernel log delta (M1: 0 lines; M6: 124 lines of
  ordinary retain/free command traffic).

## Results

| host | F median pass (us) | S median pass (us) | S over F | pin held | F arm medians (us) | S arm medians (us) | per-call figures from the tool |
|---|---|---|---|---|---|---|---|
| base M1 | 188.1 (10320 passes, 16 arms) | 219.4 (8756 passes, 16 arms) | **+16.7%** | 100% | 185.1 to 193.4 | 215.0 to 232.5 | F 211.8, S 246.5, +16.4% |
| M6 | 355.5 (1476 passes, 16 arms) | 364.9 (1455 passes, 16 arms) | +2.6% | 100% | 285.3 to 363.0 | 281.7 to 371.2 | F 353.6, S 361.1, +2.1% |

Base M1: every S arm is above every F arm (lowest S 215.0, highest F 193.4). The F arms spread by 4.4% among themselves and the
S arms by 8.1% (the first two S arms, 232.5 and 230.7, are the highest). The free arm (1.5 s, started right after the
programs were loaded) stayed on the performance cores: 7548 of 7840 calls there at a per-call median of 211.7 us, 292 passes
that moved at 213.5 us, none on the efficiency cores. The +16.7% matches the 14 to 19% start-of-burst excess of the unpinned
idle-gap runs on this chip, which pinning to a performance core removed (idle-gap receipt).

M6: the pinned arms are bimodal and the mode does not follow the CPU. Chronologically (arm number, label, pinned CPU, per-call median us):
arm 1 to 17 at 353 to 372 us in both clusters; arm 18 (S, CPU 2) 286.2; arms 19 to 27 back at 353 to 366; arms 28 to 32 (F 10,
F 10, S 5, S 2, F 8) 282.1 to 286.1, across both clusters, then the run ends. In the slow state S arms (361 to 372 us) are 1
to 3% above F arms (353 to 364 us); in the fast state there is no difference (F 284.9 to 286.1, S 282.1 to 286.2). The fast
state is also tight (per-arm p10 to p90 about 274 to 302 us against about 331 to 389 us in the slow state).
`data/m6-pin/result.json` holds every call.

## Predictions, written into the queue labels before each run

| host | prediction | result | |
|---|---|---|---|
| M6 | S 15 to 35% above F | +2.6% (+2.1% per call) | missed |
| M6 | pin holds for 99% or more of the calls | 100% | held |
| M6 | passes that stayed on CPUs 1-6 in the free arm have a median at least 10% above the others | the free arm made 8 calls on those CPUs (4248 on the others, 48 moved); not testable | not tested |
| M6 | F arm medians within 5% of each other, S arm medians within 5% | F 285.3 to 363.0 (27%), S 281.7 to 371.2 (32%) | missed |
| M6 | falsifier: S within 5% of F either way | +2.6% | **fired** |
| base M1 | S 10% or more above F | +16.7% (+16.4% per call) | held |
| base M1 | pin holds for 99% or more | 100% | held |
| base M1 | the two-level flicker is still there in pinned F arms (F arm medians spread by 3% or more) | spread 4.4% per pass (1.4% per call, which would have scored it as missed) | held, small |
| base M1 | falsifier: S within 5% of F | not fired | not fired |

## What this closes and what it does not

- M6: the CPU cluster of the submitter is closed as the cause of the 280 versus 350 us levels. The levels alternate on a
  time scale of 50 ms to over a second, independent of idle gaps (idle-gap receipt) and of the CPU. What sets them is open.
  Candidates that this receipt cannot separate: SoC or memory clock states (the module's `pmc_floor` controls one such
  floor and has to stay 0 on this kernel, see `2026-12-15-w7s-m6-dual-wavefront`), power or thermal management through the
  system controller (a `macsmc_hwmon` node is present and was not sampled here), and activity from another agent on the
  machine. The level difference is about 26%, so identifying the driver is worth more than any host-side change: the earlier
  profile (PR 842) put the whole host share at 3 to 6%.
- Base M1: the submitter's cluster is a measurable per-call cost (+16.4% on the efficiency cores). This is a pin A/B, not
  a scheduler trace, so it does not show where the scheduler places an unpinned thread after a wake; the idle-gap receipt
  states that as an inference. It also does not touch steady-state throughput, where the M1 Max receipt found pinning is not a
  speedup, and it recommends no default.
- One boot per host, one run each. The M6's fast state came late in this run and early in the idle-gap run; no
  ordering across runs is claimed.

## Reproduce

Stage `tools/` (as listed in `scripts/run-pin.sh` for the M6, `scripts/run-pin-direct.sh` for the M1) and run the script;
`python3 tools/ane_cpu_pin_ab.py --summarize data/<run>/result.json` reproduces the summary. The 7 tests need no hardware.
