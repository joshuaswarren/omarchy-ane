# M6 dual-ANE chain re-runs: keeping sessions + residency open across `run()` calls cuts a 3-run wall ~3x

Question: `ChainRunner.run()` opens sessions, retains every pack, runs the spec, then closes - so a
consumer that runs the same spec N times (bench loops, repeated chain evals) pays the full
retain+teardown cycle (~550 ms on this boot) every run. Does holding the engine sessions and their
resident packs open between runs of the same runner remove that cost, with identical step digests?

Answer: yes. On a 16-step spec sharded 8 programs per accel engine (8 distinct IOVA classes per
engine, all co-resident), three back-to-back runs cost a median 985 ms as fresh runners (each run
retains all 16 packs and closes both sessions) versus a median 321 ms as one runner driven with
`keep_open` until its last run - **3.07x**, disjoint ranges on all 6 ABBA legs. Run 2 of the
keep-open arm drops to a median 2.7 ms: exec only, zero retains, zero closes. Step digests are
identical across every run and every arm.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE via /dev/accel/accel0 + accel1 sessions) |
| kernel | 7.3.0-m6-union+ |
| boot | 35cbef7c-1bf7-4646-aee2-fd2a26aeff20 |
| `ane_h18` module | build-id 179644ff1bdc2629b2743605cc48fdd60ed7ee8b (loaded .ko, readelf note) |
| fixture | `data/chain16.json`: 16 steps over 16 packs from `receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json`, 8 per engine, one program per IOVA class so all 8 stay resident under the 16-slot cap; embedded calls (no host surfaces) |
| harness | `data/runs_ab.py`: arm `serial` = 3 fresh `ChainRunner(spec, open_resident).run()` calls (the only way repeats work on main); arm `keep` = one runner, `run(keep_open=True)` x2 then `run()`; per-run walls + per-step digests, interleaved legs; `data/legs.json`, `data/serial-leg.json`, `data/keep-leg.json` |

## The matched legs (3-run totals, ms)

| leg | serial (fresh runner per run) | keep_open (one runner) |
|---|---|---|
| 0 | 997.4 | 323.6 |
| 1 | 950.5 | 318.3 |
| 2 | 986.3 | 337.4 |
| 3 | 978.0 | 317.2 |
| 4 | 995.8 | 317.9 |
| 5 | 983.4 | 356.0 |
| **median** | **985.1** | **320.7** |

Per-run medians: serial ~325 ms every run. keep_open: run 1 = 96.6 ms (retain + exec, close skipped),
run 2 = **2.7 ms** (exec only - every pack still resident), run 3 = 224.6 ms (exec + the one
parallel close). The 3-run saving, ~664 ms, is almost exactly two retain+close cycles
(~2 x 330 ms) - the cost serial pays for run() walls 2 and 3.

## What this is and is not

- The change adds `run(keep_open=False)` plus a public `close()`: with keep_open the teardown is
  skipped and the slots table stays, so `_retain`'s existing LRU path reuses live handles on the
  next run. A `close()`ed runner remains reusable - `run()` sees dead sessions (`fd is None`),
  drops their slot entries and halt marks, and `_engine()` reopens; the keepalive test that reads
  `runner.engines[i]` post-run still works because closed session objects stay in the list.
- `ane_chain` gains `--runs N`: keeps sessions open until the last run, prints one JSON record per
  run, and closes in `finally`.
- Parity is by construction plus measurement: the same handles serve the same calls, and the
  recorded per-step digests match across arms and runs (`data/serial-leg.json` vs
  `data/keep-leg.json`).
- **Scope limit, measured**: specs whose step order interleaves same-IOVA-class twins (e.g. 16
  programs over 8 classes on one engine, each step evicting its twin) keep churning retain+free
  every run - keep_open still skips the close but the residency cannot persist, and the measured
  walls matched serial. The win needs the spec's resident set to fit the classes x engines budget.
- Retain dominates the serial arm on this boot (~9 ms/pack) because these packs use
  `retain_mem`/firmware-name retain; exec is ~0.3 ms/step. The ratio moves with spec shape, not
  with this change.
