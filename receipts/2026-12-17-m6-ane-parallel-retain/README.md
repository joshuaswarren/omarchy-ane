# M6: retaining a program set on both ANE engines at once takes 36 to 37 % less wall than one engine after the other; the shexp loader now does it by default

Stacked on #841 (`tools/ane_wavefront_bench.py`, whose `retain_all` this uses); the diff against main shows that PR's commits until it
merges.

## The change

- `tools/ane_wavefront.py`: new `parallel_retain(engines, jobs, retain_fn, parallel=None)`. One thread per distinct engine session,
  each retaining its own jobs in their original order, so every engine hands out the same handles as a plain loop. A session that sits
  behind two engine indices (a single-engine run, `nodes * 2`) is one thread. A failure on any engine frees every handle retained so
  far on every engine, newest first, and raises the first error. **Default on; `ANE_PARALLEL_RETAIN=0` is the kill switch**
  (`parallel=False` does the same per call).
- `tools/ane_shexp_layer.py`: new `load_layers(nodes, specs, s)` retains every layer's programs through `parallel_retain` and builds
  the `Layer`s from the handles (`Layer(..., handles=)`); `main()` uses it. Before, `Layer.__init__` retained engine 0 and engine 1
  programs in one plain loop.
- `tools/ane_retain_ab.py` (new): the A/B below. Both of its arms call `parallel_retain` (S with `parallel=False`, D with
  `parallel=True`), so the measured D arm is the function the loader ships.

Not changed: `tools/ane_engine_pool.py` (`retain_all` loops over sessions per handle) and `tools/ane_pool_bench.py`.

Tests, written failing-first: 10 in `tests/test_ane_parallel_retain.py` (handles identical to a plain loop, concurrency across engines,
one thread for a shared session, kill switch, env value exactly `0`, failure frees everything on both engines, serial path stops at
the first failure, `load_layers` gives each layer its own handles and honours the switch); 13 mutants of `parallel_retain`,
`parallel_retain_enabled` and `load_layers` are each killed (three survived the first seven tests and each got a test). 10 in
`tests/test_ane_retain_ab.py`, nine mutants killed. Full suite: see the PR.

## Why

Load time is the one host-side cost on the M6 not yet measured in this series. The 41-layer shared-expert model needs 164 resident
programs and the 2026-12-11 receipt measured about 0.9 s per layer for free plus retain, and every loader retained engine by engine.
Resident capacity (`max_resident`) is not touched: the loaded module already runs 160 against a source default of 16, and changing
the default means a module rebuild and reload.

## Matched before and after

Guarded rows on the M6 (debugfs resident sessions, no module change, no reload), spec32 programs 0 to 15 retained on **both**
engines (the same files on each, as in the engine-solo run), in the order S D D S three times (12 cycles). Each cycle retains,
calls every retained program once, and frees everything; the compared wall is the retain only. Every call digest, on both engines,
must equal the first cycle's or the run aborts (concurrent retains must not change what a program computes). Two runs: the first with
the retain threads inline in the tool, the replicate through `parallel_retain`.

| run | one engine after the other (S) | both at once (D) | saving, paired | per paired cycle | faster in |
|---|---|---|---|---|---|
| first | 82.41 ms | 52.89 ms | **+35.6 %** | +35.6 +45.3 +35.7 +34.4 +34.4 +40.1 | 6 of 6 |
| replicate (shipped function) | 83.58 ms | 52.83 ms | **+36.9 %** | +37.4 +39.3 +36.4 +35.2 +35.5 +42.4 | 6 of 6 |

32 programs per cycle: about 2.6 ms per program one engine after the other, about 1.65 ms per program with both at once; D is about
31 ms faster per 32 programs. The saving is below 50 % because the two engines do not retain fully independently, and that residual
is not explained here.

Bit-exact parity: every digest of every call, 16 per engine per cycle, 12 cycles per run, equals the first cycle's (the run would
abort otherwise; both runs are rc 0). 384 plain calls per run, counted from the drivers' job counters (192 per engine, 1 per
program per cycle) and 768 retain and free commands. `data/*/retain.json` has every cycle's wall.

## Predictions, as filed before each run

| run | prediction | result | |
|---|---|---|---|
| first | D 35 to 50 % below S, faster in all 6 paired cycles, digests identical, rc 0 | +35.6 %, 6 of 6, identical, rc 0 | held (at the lower edge) |
| replicate (range set from the first) | D 30 to 42 % below S, 6 of 6, digests identical, rc 0 | +36.9 %, 6 of 6, identical, rc 0 | held |

Falsifier (D under 10 %, later 15 %, faster than S; a digest that changes; a refused retain; a nonzero rc; a kernel-log oops, BUG,
KASAN, slab or Unable-to-handle line): did not fire. The first run wrote 1273 kernel-log lines, all retain and free command traffic
answered `ack=0x0`; the replicate wrote 0 although it ran the same commands. The module's own per-command info lines appear to be
limited per boot (96 retain answers in the whole log at the time of the replicate, all from earlier runs); that is an inference,
not checked in the source, and it means the kernel-log diff is blind to command-level lines after that point on this host. Error,
oops and BUG lines are not rate limited that way.

## What this does not show

- **The shexp loader itself was not run on the M6.** Only spec32 programs (66,496 bytes each) have layouts on the host; the
  `Layer` specs need the fused shared-expert packs built by `tools/ane_shexp_build.py`, which are not staged there. `load_layers`
  is covered by tests on fake engines (handles, engine assignment, concurrency, switch), and the live measurement ran
  `parallel_retain`, the function it calls, on real programs.
- **The absolute saving for the real model is not measured.** At 0.96 ms saved per program, 164 programs would save about 0.15
  s of a 0.43 s load if these programs were representative. The 2026-12-11 receipt's 0.9 s per layer of free plus retain says the
  shared-expert packs cost far more per program than these 66 KB ones, so the saving there could be larger, but retain time was not
  measured on them and I do not know that it overlaps across engines the same way.
- One boot, one program set, retain of the same files on both engines (the engines agreed on every digest in the engine-solo run).
- The unresolved heap-corruption oops (`2026-12-17-m6-ane-h18-slab-oops`) is on the plain-call path; this run made 384 such calls and
  768 retain and free commands per run and the kernel log showed no error line.

## Reproduce

`tools/ane_retain_ab.py --summarize data/first-run/retain.json` and the same on `data/replicate/retain.json` regenerate the paired
lines. `scripts/run-retain.sh` is the run script (stage `tools/ane_chain.py`, `tools/ane_wavefront.py` (the changed one),
`tools/ane_wavefront_bench.py`, `tools/ane_retain_ab.py` and a spec32 manifest beside it).
