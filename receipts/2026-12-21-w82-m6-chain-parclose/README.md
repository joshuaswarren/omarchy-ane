# M6 dual-ANE chain teardown: closing engine sessions in parallel halves the retained-program free wall

Question: `ChainRunner.run()` closes its engine sessions one after the other. A session close frees every
retained program serially inside the kernel - measured 420 ms for 16 programs (~26 ms each) on this boot.
Does closing the engines in parallel overlap the per-engine drains the way `parallel_free`'s explicit
frees already do, and how much of a run's wall does that move?

Answer: halves the teardown wall. With 16 programs retained on each of the two engines, closing the
sessions serially costs a median 840 ms (837-855 across 6 legs); closing them in parallel costs a median
422 ms (416-425) - 1.99x, disjoint ranges on both ABBA replicate sets, same answer as `parallel_free`'s
S/D arms (~2x overlap). On a spec that retains N programs per engine, `run()`'s tail gains about N x 26 ms
per extra engine after the first.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: ane + ane1 debugfs residents) |
| kernel | 7.3.0-m6-union+ |
| boot | 35cbef7c-1bf7-4646-aee2-fd2a26aeff20 |
| `ane_h18` module | build-id 179644ff1bdc2629b2743605cc48fdd60ed7ee8b (loaded .ko, readelf note) |
| `pmc_floor`, `call_spin_us`, `engine_mask`, `quiet_calls` | 1, 512, 3, Y |
| fixture | 16 programs of `receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json` retained per engine |
| harness | `data/close_abba.py`: open both residents, retain the same 16 programs on each, then close - arm S one session after the other, arm D both at once (one thread per engine, the shape `ChainRunner.run()` now has); 6 ABBA legs, `data/close-abba.json` |

## The matched legs

| leg | serial close (ms) | parallel close (ms) |
|---|---|---|
| 0 | 842.7 | 424.5 |
| 1 | 845.2 | 423.2 |
| 2 | 837.5 | 417.7 |
| 3 | 832.3 | 416.1 |
| 4 | 855.1 | 425.4 |
| 5 | 838.3 | 420.9 |
| **median** | **839.8** | **422.0** |

An earlier replicate of the same legs read 849.6 vs 424.6 - same medians, same 2.0x.

## What this is and is not

- The change is in the teardown loop only: `ChainRunner.run()` closes its live engine sessions on one
  thread per engine when more than one is open, then re-raises the first close error after every join.
  Step order, retains, calls, and emitted surfaces are untouched - the close happens after all steps
  complete, so run digests are unaffected by construction.
- Per-engine drains overlap because each close frees on its own engine - the same overlap `parallel_free`
  already shows for explicit frees (2 engines, ~2x). Nothing here overlaps drains inside one engine.
- A close that raises still lets every other engine close before the error surfaces - a strict
  improvement over the serial loop, which abandoned later engines on the first failure.
- Single-engine specs keep the old serial path (no thread for a lone session).
- The absolute saving scales with retained programs per engine (~26 ms each on this boot): a spec with
  few residents saves little; a 16-per-engine spec saves ~420 ms of `run()` wall.
