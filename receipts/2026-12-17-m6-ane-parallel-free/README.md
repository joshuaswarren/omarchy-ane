# Freeing programs on both M6 ANE engines at once takes 49.6 percent less wall

#854 made the retain half of a dual-ANE load parallel. The teardown half was still serial everywhere: one engine's
programs freed, then the other's. This receipt adds `ane_wavefront.parallel_free` (one thread per engine, newest handle
first, every handle attempted, the first error raised after all engines finished) and measures it on the M6 Mac mini.

Freeing 16 programs on each of the two engines takes **395.6 ms with both engines at once against 783.6 ms one after the
other: 49.6 percent less wall**, faster in 6 of 6 paired cycles, spread +49.3 to +49.6 percent. The output digest of every
retained program, on both engines, was identical in all 12 cycles.

## Method

Kernel `7.3.0-m6-union+`, `ane_h18` loaded with sha prefix `95c5f3bd`, both engines through the debugfs resident nodes.
`tools/ane_retain_ab.py` runs 12 cycles in the order S D D S, three times. Each cycle retains 16 programs on each engine
(`spec32` programs 0 to 15, the same files on both), calls each retained program once and records its digest, then frees all 32.

- S: retain and free one engine after the other (`parallel=False` in both functions).
- D: one thread per engine (`parallel=True`).

The retain wall and the free wall are timed apart; the calls are in neither. A D cycle is compared with the nearest S
cycle on each side. The next cycle retains the same programs again, so every cycle after a free checks that a program
retained after a concurrent free still answers as it did before. `scripts/run-free.sh` also reads both engines'
`ane_stats` around the run and diffs the kernel log.

## Result

| | S, one after the other | D, both at once | D faster | pairs |
|---|---|---|---|---|
| free wall, median | 783.60 ms | 395.57 ms | **+49.6 %** | 6 of 6 |
| retain wall, median | 86.36 ms | 51.93 ms | +40.6 % | 6 of 6 |

Free, every cycle: S 786.1 784.8 782.2 782.8 782.4 784.4 ms; D 395.6 395.6 395.6 396.6 395.0 394.8 ms. Paired savings
+49.6 +49.6 +49.4 +49.3 +49.6 +49.6 %.

One free costs 24.5 ms in S (784 ms over 32 frees) and 24.7 ms in D (396 ms over 16 per engine). The cost per free does not
change when the other engine frees at the same time, so nothing in the free path serializes the two engines and the saving
is the full factor of two, not a noisy gain.

The retain half went through the same function as #854 and gave +40.6 percent here against +35.7 and +37.0 percent there. It
is a third run of the same comparison, not a new claim.

## Predictions, as filed

| prediction | result | |
|---|---|---|
| free wall of D 28 to 45 percent below S in the paired median | +49.6 % | **missed, high** |
| faster in all 6 paired D cycles | 6 of 6 | held |
| every digest identical across cycles, on both engines | identical | held |
| rc 0, no Oops, BUG, KASAN, slab or Unable-to-handle line in the kernel log | rc 0, 0 such lines in 1234 | held |

I set the band from the retain result (36 to 37 percent, well under the factor of two) and assumed free shared the same
host-side serial part. It does not: the per-free cost is the same in both arms. The falsifier (D less than 15 percent
faster, a changed digest, a refused free or retain, a nonzero rc, a kernel-log error line) did not fire.

## Bit-exactness and the kernel log

`ane_retain_ab` aborts the run if any digest of any cycle differs from the first cycle's; it did not abort. The digests cover
what a retained program computes after the frees of the previous cycle ran concurrently. A free produces no output of its
own, so this is the only output to compare.

`ane_stats` moved by exactly 192 jobs on each engine (12 cycles of 16 calls), as the calls predict. The kernel log grew by
1234 lines, all command traffic (doorbell writes, `answered after` replies, `hs surface` lines, the FREE answers). Zero lines
matched Oops, BUG, KASAN, Unable to handle, panic or slab. The run made 384 plain calls on the path with the unresolved
`kmalloc-8k` oops from the earlier receipt and no `ioctl_multi` call.

## What this is not

- **No loader calls `parallel_free` yet.** `ane_retain_ab` is the only caller. The shared-expert loader (`load_layers`)
  retains on both engines and never frees explicitly; the other free sites are single-engine or one program at a time. The
  saving is real for any dual-engine unload, about 0.4 s per 32 programs measured here, but I have not timed one.
- One run, one boot, one module build. The 6 paired cycles agree to 0.3 points, which says the measurement is tight, not that
  another boot would agree.
- Not tested: a free on one engine while the other engine is calling, the accel ioctl path, programs other than `spec32` 0 to
  15, another free order.
- Default on. `ANE_PARALLEL_RETAIN=0`, the loader's switch, frees one engine after the other as before; the code has one
  switch for both halves of a load.

## Tests

`tests/test_ane_parallel_free.py` (8): both engines free at the same time, newest first per engine and every handle, one
thread for a session behind both indices, the kill switch, the default follows the env switch, a failed free does not stop
the rest and the first error is raised (parallel and serial), engines and handle lists must line up. `tests/test_ane_retain_ab.py`
gains 7: the arm decides whether frees overlap, the free wall is timed apart from retain and calls and carries what the frees
cost, a refused free on a good cycle aborts after every handle was tried, `run` returns every cycle's free wall, the free
walls summarize like the retain walls, the CLI prints the free line. Five of the six first-written tests failed before the
code; the summary test passed already because `summarize` is generic. 14 mutants of the new code are all killed: oldest
handle first, stop at the first failed free, `parallel_free` always serial, no length check, a session counted as two groups,
the error not raised, the env switch ignored, the cycle always freeing serially, the cycle always freeing in parallel, a failed
free swallowed on a good cycle, a free wall that spans the retain, a constant free wall, free walls not handed back by `run`,
and the CLI free line dropped. One survived the first round (a constant free wall of 1 ns), and
`test_the_free_wall_carries_what_the_frees_cost` kills it.

## Reproduce

```
# on the M6, with tools/ (ane_chain.py ane_wavefront.py ane_wavefront_bench.py ane_retain_ab.py) and spec32.json next to the script
bash scripts/run-free.sh
python3 tools/ane_retain_ab.py --summarize data/free-64fcdda3-195617/retain.json
```

`data/free-64fcdda3-195617/` has the run: `retain.json` (the retain cycles and the free cycles), `summary.txt`, the
`ane_stats` before and after, and the kernel-log delta.
