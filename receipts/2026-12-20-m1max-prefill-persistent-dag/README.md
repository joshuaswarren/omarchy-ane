# session_prefill: persistent DAG workers remove the per-round first-exec stall

Lane: w70. Host: m1max-host (T6001, single accel0, in-tree driver, moderate
load — no other ANE client). Date: 2026-12-20.

## Finding

`envelope_run`'s `pipelined_layers` spawned a fresh (dev, host) worker
pair **every round** and joined them at the round's end. A worker
thread's first `ane_exec` carries a ~0.1-0.2 ms dispatch penalty
(isolated probe: 0.352 ms first-exec on a new thread vs 0.254 ms
steady-state on the same thread). In-session this showed as the first
device op of every round running ~440 µs vs ~275 µs steady — ~160 µs
of exposed wall per round, ≈ 8-10 % of the 288-row 2-layer prefill
pass.

`session_wide_block` already runs persistent `SubmitWorker` threads
and sits at ~99.5 % device-busy; the fix ports the same shape to the
prefill DAG executor.

## Change

`_DagExec`: one (dev, host) worker pair created lazily on the first
multi-block round and living for the run. Queue items are `(ctx, index)`
pairs so a worker can never apply one round's op table to another's
context. Seed ops are collected before the first `put` — the queues
are empty when `run()` starts (the prior round drained to
done == len(fns)), so `npend` is pristine during the scan and no op
can be double-enqueued by a racing completion.

## ABBA (m1max-host, --rows 288 --rounds 8 --layers 2, passes 4-7)

Layer-0 wall ms (the layer carrying the round-entry exposure):

| run  | stock (session_prefill.py)     | persistent (session_prefill_dagx.py) |
|------|--------------------------------|--------------------------------------|
| B/A1 | 1.12 1.12 1.13 1.11            | 1.06 0.96 0.95 0.98                  |
| B/A2 | 1.29 1.20 1.11 1.25            | 0.96 0.98 1.00 0.93                  |
| B/A3 | 1.14 1.16 1.31 1.30            | 1.10 1.11 1.07 0.92                  |
| B/A4 | (B3 above)                     | 1.00 1.02 0.98 0.92                  |

Median layer-0 wall: **1.16 ms stock → 0.99 ms persistent (-15 %)**;
round wall (l0+l1) ≈ -8 to -10 %. Layer-1 unchanged (~0.75-0.80 ms —
already device-bound). Products bit-identical stock vs persistent on
every pass (`--save-out` npy compare, `np.array_equal`).

Raw pass logs in `data/`.

## Note on the earlier instrumented trace

The round-entry premium followed *position*, not program (it moved to
m144 when the block order was swapped), and persisted through
keep-warm execs during the inter-round host gap — ruling out
engine-idle wake (T8152's ~1 ms idle-wake mechanism; T6001's idle
premium measured at ~30-40 µs after >=200 ms idle, too small anyway).
The fresh-thread first-exec probe reproduced the magnitude exactly.
