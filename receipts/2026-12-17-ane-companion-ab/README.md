# M6: activity next to an ANE stream makes it 10 to 22% faster for 25 to 100 ms; it cannot be held

Receipt plus one new tool (`tools/ane_companion_ab.py`, 20 tests, 27 mutants each killed). No driver or runtime change.

Question, from the M6 profile (#842): engine 0's device time per job was lower when engine 1 was also busy (288 against 305 us,
a missed filed prediction), and the M6's per-call time sits at about 355 us for seconds at a time and at about 285 us at others
(idle-gap receipt). Does activity elsewhere on the chip change the per-pass time of an ANE stream, and if it does, is that a
lever?

Answer: yes, a lot, briefly. With engine 1 busy, or with a CPU process copying a small buffer, engine 0's median pass is 10 to
22% lower, but only for the first 25 to about 100 ms after the companion starts. A continuous companion gives no gain over
500 ms (0.989 of the OFF pass time) and none with both engines streaming (1.004). Pulsing it recovers 1.6 to 4.7% more passes per
second. The sustained user-space lever I predicted is falsified; the transient is a clue to what holds the slow level, not a
lever by itself.

## Method

`tools/ane_companion_ab.py`: one stream runs back-to-back passes the whole time; in randomized order, one window per condition
per block, a companion is on for that window. The M6 stream is engine 0 with 8 programs of the 32-program spec used in #841 and
#842, plain debugfs calls, main process on CPU 8 (cpufreq policy 0, 4788 MHz). Conditions: `OFF`; `NULL` (nothing, a control
that should be 1.0); `E1` (engine 1 runs its own 8 programs flat out); `E1LOW` (engine 1 runs a pass, sleeps 2 ms: about
58% duty); `P<k>` (k engine-1 passes once at the window start); `C1` (one engine-1 call once at the window start); `SPIN` (a
process spinning on CPU 10); `MEM<kb>[_s<ms>][_p<on>_<off>][@<cpu>]` (a process copying a <kb> KB buffer on CPU 9, with an
optional pause between copies, optional on/off pulsing, optional other CPU). Each condition is compared with the OFF window of
its own block, as the ratio of median pass times, so slow drift and the level changes cancel to first order; the tool also gives
the share of blocks below OFF, a sign-test p, passes per second against OFF, and the pass time by offset from the window start
normalized the same way (`data/*/timecourse-*.txt`, `scripts/timecourse.py`). `--stream dual` makes the stream both engines at
once. Every run: rc 0, digests equal, no Oops, BUG, KASAN, slab or Unable-to-handle line in the kernel log (the M6 deltas hold
0 to 152 lines of ordinary retain/free command traffic). Same boot of the M6 throughout (module sha256 prefix `95c5f3bd`,
`pmc_floor=0`). The base M1 and the M1 Max got the CPU-only conditions (`SPIN`, `SPINE` on an efficiency core, `MEM`), the
stream pinned to a performance core.

## Results

| round | M6 condition (blocks, window) | median ratio to OFF | blocks below OFF |
|---|---|---|---|
| 1 (70, 25 ms) | E1 | 0.8945 | 94% |
| | E1LOW | 0.9319 | 81% |
| | SPIN | 1.0013 | 41% |
| | MEM (process crashed: no numpy on the host, so it never ran) | 1.0008 | 44% |
| 2 (50, 25 ms) | E1 | 0.8982 | 92% |
| | E1LOW | 0.9331 | 94% |
| | MEM (4 MB, now numpy-free) | **0.8136** | 96% |
| | P3 / P1 / C1 / NULL | 0.9859 / 0.9965 / 0.9995 / 1.0016 | 86% / 58% / 52% / 40% |
| 3 (40, 25 ms) | MEM64 (64 KB, cache-resident) | **0.7928** | 97% |
| | MEM4096 / MEM4096@3 (other cluster) | 0.8286 / 0.8060 | 95% / 97% |
| | MEM65536 (64 MB, DRAM-sized) | 0.9118 | 95% |
| | MEM4096_s5 (about 7% duty) / E1 / NULL | 0.9942 / 0.9049 / 1.0013 | 70% / 97% / 38% |
| 4a (8, 500 ms) | MEM64 / NULL | 0.9892 / 1.0013 | 62% / 38% |
| 4b (6, 300 ms, both engines) | MEM64 / NULL | 1.0041 / 1.0033 | 33% / 33% |

The OFF median pass is 347 to 356 us (one engine, 8 programs) and 2539 us (both engines). In round 3 the MEM64 median pass is
275 us, the level the M6 sometimes sits at without any companion (idle-gap receipt).

Time course after the companion starts (pass time over the OFF window median of its block, `data/m6-round4*/timecourse-25ms.txt`):

| window length / stream | 0-25 ms | 25-50 | 50-75 | 75-100 | 100-500 |
|---|---|---|---|---|---|
| 500 ms, one engine, MEM64 | 0.77 | 0.77 | 0.77 | 0.93 | 0.97 to 1.00 |
| 300 ms, both engines, MEM64 | 0.89 | 0.88 | 0.99 | 0.99 | 1.00 to 1.01 |

NULL stays at 1.00 to 1.01 throughout. In the 25 ms windows of rounds 2 and 3 the effect is flat over the whole window
(`timecourse-5ms.txt`): the window is shorter than the boost, which is why those rounds read as a sustained effect.

Pulses (round 5, `data/m6-round5-pulses/timecourse-10ms.txt`, 10 ms bins of 300 ms windows): each 10 ms pulse of `p10_90` and
`p10_40` has its own 0.78 bin, the stream is back at 1.00 as soon as the copy pauses, and `p50_50` is boosted for about 20 ms of
its first 50 ms on-period and not at all in its second. Passes per second against OFF: p10_40 1.0468, p10_90 1.0298, p50_50 1.0157,
p5_20 1.0454.

Base M1 (80 blocks, stream pinned to a performance core, OFF median pass 193.7 us): MEM +2.3% slower (7% of blocks below OFF),
SPIN on a performance core -2.1% (69%), SPINE on an efficiency core -0.3%. M1 Max (OFF 499.6 us): MEM, SPIN, SPINE all -0.1% or
less (59 to 75% of blocks below OFF, p small for two of them: a consistent shift of a tenth of a percent, practically nothing).

## Predictions, written into the queue labels before each run

| round | prediction | result | |
|---|---|---|---|
| 1, M6 | E1 0.97 or lower, below OFF in 65% of blocks or more | 0.8945, 94% | held |
| 1, M6 | E1LOW between E1 and 1.0 | 0.9319 | held |
| 1, M6 | SPIN within 2% of OFF | +0.1% | held |
| 1, M6 | MEM within 2% of OFF | the process crashed (no numpy); 1.0008 is an OFF-against-OFF control | not tested |
| 1, M6 | falsifier: E1 within 1.5% of 1.0 | 0.8945 | not fired |
| 1, base M1 | SPIN, SPINE, MEM each within 2% | MEM +2.3%, SPIN -2.1% (SPINE -0.3% inside) | missed |
| 1, base M1 | falsifier: a condition 4% or more from 1.0 on one side in 70% of blocks | largest 2.3% | not fired |
| 1, M1 Max | SPIN, SPINE, MEM each within 2% | -0.1% or less | held |
| 1, M1 Max | falsifier: same as the base M1 | none | not fired |
| 2, M6 | NULL within 1% of OFF | +0.2% | held |
| 2, M6 | E1 0.95 or lower | 0.8982 | held |
| 2, M6 | P3 in the 0-5 ms bin 0.95 or lower | 0.90 | held |
| 2, M6 | P3 in the 12-25 ms bin between 0.96 and 1.02 | 1.00 | held |
| 2, M6 | P1 in the 0-5 ms bin 0.97 or lower | 0.94 | held |
| 2, M6 | C1 within 2% of 1.0 in every bin | 0.99 to 1.00 | held |
| 2, M6 | MEM within 2% of OFF | **0.8136** | missed |
| 2, M6 | falsifier: E1 above 0.97, NULL 2% off, or P3 0.95 or lower at 12-25 ms | none | not fired |
| 3, M6 | MEM4096 0.85 or lower | 0.8286 | held |
| 3, M6 | MEM64 within 3% of OFF (the effect needs DRAM traffic) | **0.7928, the strongest** | missed |
| 3, M6 | MEM65536 at least as strong as MEM4096 | 0.9118, weaker | missed |
| 3, M6 | MEM4096_s5 between 0.97 and 1.0 | 0.9942 | held |
| 3, M6 | MEM4096@3 within 3% of MEM4096 | 0.8060 against 0.8286 (2.7%) | held |
| 3, M6 | E1 0.95 or lower | 0.9049 | held |
| 3, M6 | NULL within 1% of OFF | +0.1% | held |
| 3, M6 | falsifier: MEM4096 above 0.92, or NULL 2% off | none | not fired |
| 4a, M6 | MEM64 0.85 or lower with MEM64 below OFF in all 8 blocks | 0.9892, 62% of blocks | missed |
| 4a, M6 | NULL within 1% | +0.1% | held |
| 4a, M6 | falsifier: MEM64 above 0.92 | 0.9892 | **fired** |
| 4b, M6 | MEM64 0.97 or lower with both engines streaming | 1.0041 | missed |
| 4b, M6 | NULL within 1% | +0.3% | held |
| 4b, M6 | falsifier: MEM64 at 0.99 or above | 1.0041 | **fired** |
| 5, M6 | p10_40, p50_50, p5_20 at 1.15 or more of the OFF pass rate, p10_90 at 1.10 or more | 1.047, 1.016, 1.045, 1.030 | missed |
| 5, M6 | falsifier: all four within 3% of OFF | two patterns at +4.5 and +4.7%; none above 4.7% | not fired (narrowly) |

Of the 25 prediction rows above (each row is one clause), 17 held, 7 missed and 1 was not tested; of the 8 falsifier rows, 2 fired (the sustained-lever
predictions of round 4). Rounds 1 to 3 were designed on a 25 ms window that cannot see a boost shorter than the window; the
round 4 miss is that design error showing, not noise.

## What this closes and what it does not

- Closed: a continuous user-space companion (a memory-copy process, or the other engine) as a sustained speedup for small-program
  work on the M6: no gain over 500 ms, none with both engines streaming, and pulsing it recovers about 1.6 to 4.7% of the pass
  rate for a busy core.
- Open, and the interesting part: something that a short burst of memory-copy activity on a CPU, or of work on the other engine,
  switches on for 25 to 100 ms takes the stream from about 350 us to 275 to 285 us per pass of 8 calls, about 26% more passes per
  second. It is not DRAM traffic (the 64 KB, cache-resident copy is the strongest and the 64 MB copy weaker), not the submitter's CPU
  cluster (the 2940 MHz cluster does as well) and not just a busy core (a spinning process did nothing). The M6 profile found
  device time per job alternating between those two levels without any companion; this suggests the same mechanism. The driver
  has a `pmc_floor` parameter that holds an SoC clock floor while ANE work is active; it is 0 here because `pmc_attach` has an
  out-of-bounds access on this kernel (`2026-12-15-w7s-m6-dual-wavefront`). That `pmc_floor` is the intended hold of this state
  is an inference from the module's description of the parameter, not something measured, and testing it needs the oops fixed
  first.
- Not measured: power cost of the companion; any real multi-layer workload (the passes are 8 independent 0.3 ms programs, the
  regime where the per-call firmware acknowledgement dominates); engine 1 as the stream with engine 0 as the companion; the
  system-controller sensors (held until the oops has a safe guard).
- Base M1: a memory-copy process is 2.3% slower for the stream (contention), a spinning one on a performance core 2.1% faster.
  Small, and not pursued. M1 Max: nothing.

## Caveats

- One boot of the M6, one run per condition set; blocks of 6 to 70. The long-window runs have only 6 and 8 blocks, so their
  sign tests are weak; the time course (hundreds of passes per bin) is the stronger evidence there.
- Round 1's MEM condition did not run (no numpy on the host); round 2 found that. Round 1's tool also lacked the time course,
  the NULL control and the pulse conditions; those came with later rounds, and each round ran the tool revision that was current
  then (`run-comp.sh` gained `STREAM` and `WINDOW_MS` after round 3). The committed tool is a superset: every
  `summary.analysis.txt` was regenerated from its `result.json` with it (the as-run tables in `comp.log` lack the later
  columns), and `--summarize` reproduces them. One file path in round 1's `comp.log` (the numpy traceback) was replaced by
  `<staging dir>` before committing; nothing else in the data was edited.
- A pass is the mean of 8 calls; the dual pass includes a thread hand-off in every arm. The time-course bins hold 17 to 300 passes.
- 192,392 plain stream calls were recorded on the M6 across the rounds (plus the engine-1 companion calls, which are not
  recorded), which is the path of the unresolved heap-corruption oops; none produced an Oops, BUG, KASAN, slab or
  Unable-to-handle line, which is not evidence that the bug is absent.

## Reproduce

Stage `tools/` (`ane_companion_ab.py`, `ane_gap_response.py`, `ane_run_lock.py`, and for the M6 `ane_chain.py`,
`ane_wavefront.py`, `ane_wavefront_bench.py` plus `spec32.json`; for a single-engine chip `qwen4/ane_direct.py`) next to
`scripts/run-comp.sh` and run it with the variables in its header. `python3 tools/ane_companion_ab.py --summarize
data/<run>/result.json` reproduces `summary.analysis.txt`; `python3 scripts/timecourse.py data/<run>/result.json <bin_ms>
<max_ms>` reproduces the time courses. `python3 -m pytest tests/test_ane_companion_ab.py` needs no hardware.
