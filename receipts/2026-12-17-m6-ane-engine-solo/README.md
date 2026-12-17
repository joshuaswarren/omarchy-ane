# M6: on the same programs the two ANE engines run at the same speed (-0.3 %), so the earlier 5 % per-job gap was program mix

The drivers' `busy_ns` per job in the dual-engine wavefront bench read 320.9 us on engine 0 and 306.5 us on engine 1 (the second
call_spin_us sweep, `2026-12-17-m6-ane-fast-state-spin/data/busy-per-job.txt`, medians over 24 blocks): about 5 percent apart.
The bench retains different programs on the two engines, though (spec32 programs 0 to 15 on engine 0, 16 to 31 on engine 1),
so engine speed and program mix were mixed. It matters because a dynamic (work-queue) dispatch of independent jobs across the
two engines can only win if the engines differ on the same work: with equal engines a static even split is already optimal.

## Method

`tools/ane_engine_solo_ab.py` (new; 8 tests): programs 0 to 15 retained on **both** engines, run serially one engine at a time,
in the order 0 1 1 0 four times (16 blocks of 24 passes of 16 calls). Each block's value is the median pass wall. A pass whose
call digests differ from the first pass's digests for the same program, on either engine, aborts the run (so the engines also
agreed on every output). The paired figure compares each engine-1 block with the mean of the nearest engine-0 blocks before and
after it in run order, which cancels drift. `ane_stats` (busy_ns, jobs) of both engines are read around the run. Guarded row,
hash-pinned, boot-pinned, rc 0.

## Result

| | engine 0 | engine 1 |
|---|---|---|
| pass wall, median over blocks (16 calls) | 5675.9 us | 5703.5 us |
| per call | 354.7 us | 356.5 us |
| driver `busy_ns` per job, whole run (3072 jobs each) | 337.4 us | 343.2 us |

Paired: engine 1 faster than engine 0 by **-0.3 %** (that is, 0.3 % slower; faster in 2 of 8 paired blocks). The drivers' busy
time per job has engine 1 1.7 % higher, the opposite sign to the 5 % in the dual bench. So on the same programs the engines
do not differ at the resolution of this run, and the 5 % earlier was the programs.

## Prediction, as filed before the run

| prediction | result | |
|---|---|---|
| paired difference between the engines under 2 percent either way, so a dynamic dispatch has nothing to win (under 1 percent) | -0.3 % | held |

Falsifier (engine 1 faster by 3 percent or more with a faster engine in at least 6 of 8 paired blocks, a refused retain on the
second engine, a digest that differs between engines, a nonzero rc, or a kernel-log oops, BUG, KASAN, slab or
Unable-to-handle line): did not fire. Engine 1 retained programs 0 to 15 and ran 3072 calls of them with every digest equal to
engine 0's.

## Consequence

No engine asymmetry to exploit. A static even split is optimal for equal-length independent jobs, and the dual speedup stays
device-bound at about 2.06 times (#842). A work queue could still help for jobs of unequal length, which this does not test, and
which the dual bench's equal programs do not have; I am not building one on this evidence.

## What this does not show

- Both engines step up together by about 6 % after the first five blocks: pass walls (both engines) are 5340 to 5411 us in
  blocks 1 to 5 and 5543 to 5737 us from block 6 on (`data/m6/solo.json`; the per-block values are in the file in run order).
  Nothing here says why. It is the same level shift on both engines, so it is not an engine property, and the paired figure
  is computed against neighbours to stay clear of it. It is reported as an observation and is not explained.
- One boot, the first 16 programs of spec32 only, plain calls only (6,144 of them, counted from the drivers' job counters), and
  the kernel module still has the unresolved heap-corruption oops on that path (`2026-12-17-m6-ane-h18-slab-oops`). The kernel
  log gained 13 lines, all command 0x201 and 0x203 (retain and free) traffic answered with `ack=0x0` and no error line.
- A difference of 1 to 2 percent is not excluded: eight paired blocks cannot resolve it.

## Reproduce

`tools/ane_engine_solo_ab.py --summarize data/m6/solo.json` regenerates the paired line. `scripts/run-solo.sh` is the run script
(stage `tools/ane_chain.py`, `tools/ane_wavefront.py`, `tools/ane_wavefront_bench.py` from #841 and the new tool beside it, with a
spec32 manifest). `tests/test_ane_engine_solo_ab.py` has 8 tests written failing-first; six mutants of the tool (digest check
dropped, sign inverted, one-sided neighbours, both-engines check dropped, block wall off by one, median replaced by min) are each
killed (two survived the first six tests and each got a test).

Stacked on #841 (the bench helpers this imports); the diff against main shows that PR's commits until it merges.
