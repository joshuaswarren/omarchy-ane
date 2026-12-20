# M6 dual-ANE prewarm: a keep-warm call during the serial arm removes the idle engine's first-call stall from the next dual burst

Question: the fresh-boot stall receipt measured that an engine idle ~5 ms or more pays ~1 ms of wake on
its next call - certain when the same gap repeats - and named one untested lever: a pre-wake of the idle
engine ahead of a dual burst, overlapped with the other engine's work. Does a keep-warm call on the idle
engine during the serial arm remove that cost from the dual arm's wall, bit-identically?

Answer: yes, on this boot. The wavefront bench's serial arm leaves engine 1 idle for about 10 ms per pair
(two serial bursts on engine 0), so the next dual burst starts on a sleeping engine and its first call
pays the stall inside the arm's wall. With `--warm` the bench keeps a keep-warm call on engine 1's last
handle firing every 3 ms through the serial arm; the dual arm's median wall drops from 6161 us to
5141 us (-16.6%, median of three runs each; ratio vs single 1.76 -> 2.05), while the single arm's median
is unchanged (10854 -> 10729) and every run's per-engine xor digests are identical to the solo serial
reference. The removed cost, ~1.0 ms, matches the stall's measured size (0.85 to 1.4 ms by gap). The
product path `ane_chain` gets the same mechanism inside `ChainRunner._wait_step_inputs`: a step that
waits on producer events keeps its own engine calling on the same cadence, so its first call lands on a
warm engine and the step's retain hides in the wait. `ANE_PREWARM=0` turns it off.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: accel0 + accel1) |
| kernel | 7.3.0-m6-union+ |
| boot | e8cbb77e-3f7b-45da-a736-b1d730229abe |
| `ane_h18` module | build-id 1bdc2629b2743605cc48fdd60ed7ee8b (loaded module's note, read only) |
| `pmc_floor`, `call_spin_us`, `engine_mask`, `quiet_calls` | 0, 512, 3, Y |
| spec fixture | `receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json` |
| bench | `tools/ane_wavefront_bench.py --spec spec32.json --engines 0,1 --n 16 --pairs 6` |
| mode | serial: the loaded module has no `callm` verb, so both arms use plain calls and the dual arm's per-engine xor digests are checked against each engine's own solo serial run before timing is reported |
| device lock | every run under `flock /var/tmp/ane-run.lock` |
| kernel log | mark before the last warm run, delta + failure check after: no failure lines (`data/klog-delta.txt`, 716 ordinary driver lines) |

## The matched legs (ABBA: base, warm, warm, base, base, warm)

| run | warm_ms | dual med (us) | single med (us) | dual/single |
|---|---|---|---|---|
| base0 | - | 6280 | 11037 | 1.758 |
| warm0 | 3.0 | 5161 | 10729 | 2.079 |
| warm1 | 3.0 | 5141 | 10515 | 2.046 |
| base1 | - | 6161 | 10854 | 1.762 |
| base2 | - | 5997 | 10844 | 1.808 |
| warm2 | 3.0 | 4968 | 10774 | 2.169 |
| **median** | | **6161 -> 5141** | 10854 -> 10729 | **1.76 -> 2.05** |

Every leg: rc 0, `dual_parity` eng0/eng1 `identical: true` against the solo serial reference. The warm
call is one PROCEDURE_CALL on the burst's last retained handle; it re-executes a program the next burst
re-executes anyway on device-resident surfaces and never moves a host byte, so parity holds by
construction and is verified by the gate, not by assertion.

Per-pair dual walls (us): the warm legs' first pair is the dearest within each run and declines across
the arm (5587->4831, 5773->4828, 5628->4943) as the warmer settles; the no-warm legs have no consistent
first-pair pattern - pair 0 reads 5880, 6756 and 5169 and is the run's dearest only in base1 (base2's
first pair is its cheapest at 5169, likely residual warmth from the prior leg). The single arm does not
move: the serial bursts run on engine 0 either way, and the keep-warm thread only touches engine 1.

## What this closes and what it does not

- It closes the receipt's open lever: a pre-wake of the idle engine overlapped with the other engine's
  work removes the stall from the dual burst's wall - on this boot, at this K, in serial mode.
- It says the mechanism is engine activity, not scheduler state: a cheap repeated call during the gap
  keeps the engine out of whatever state makes its next first call ~1 ms late, so the lever does not
  need to know why the stall exists.
- `ChainRunner` ships the same primitive inside `_wait_step_inputs` (producer-event waits) and the pool
  deferred-drain wait. That path is covered by ten host tests (a parked consumer accumulates warm
  calls on its own engine, none when the wait is short or `ANE_PREWARM=0`) - it is not re-measured on
  silicon here; the bench measures the primitive the runner calls.
- The keep-warm costs one PROCEDURE_CALL per cadence on an otherwise idle engine (~0.3 ms of device busy
  per call): roughly 10% of the parked engine's duty during waits, traded against a ~1 ms wall saving.
  On workloads where the engine is never idle the warmer never fires.

## Limits

- One boot (e8cbb77e) and one module build; the stall's share is known to drift across boots and across
  an hour of probes, so the absolute win moves with how often the schedule leaves an engine idle.
- Serial mode only: the loaded module lacks the `callm` verb, so the warm used plain `call()`. A callm
  build should behave the same (any PROCEDURE_CALL is engine activity) but was not measured here.
- Three runs per arm, six pairs each; the warm legs' pair-0 is still elevated over their own pairs 4-5,
  so a small residual first-call cost may remain under the ~0.5 ms level visible at this depth.
- `pmc_floor=0` on this boot (the t8152 auto-on is off); the stall persists without the PMC floor, and
  the warm removes it anyway - consistent with the stall being an engine-side idle state, not the floor.

## Files

- `data/base0.json`, `base1.json`, `base2.json`: the no-warm legs (`warm_ms: null`).
- `data/warm0.json`, `warm1.json`, `warm2.json`: the `--warm` legs (`warm_ms: 3.0`).
- `data/klog-delta.txt`: kernel-log delta over warm2 (checked: no failure lines).
