# Wavefront prefill submission + batch-K decode verify (runtime side)

Lane: w82. Date: 2026-12-12. Hosts: [UNIT] container pytest; live
hardware runs pending (jw14m2 offline; m6/t8152 is the bench target).

## What this adds

- `Resident.callm(handles)` in `tools/ane_chain.py`: userspace binding
  for the kernel `callm` debugfs verb (ane_h18 75a4a40b, branch
  w91/h18-callm — not yet on main). One PROCEDURE_CALL per resident
  program submitted back to back, all finishes drained in one wait.
- `tools/ane_wavefront.py`: `wavefront_calls(session, handles)` chunks a
  call run into <=16-handle callm bursts and reports `mode` per run.
  A kernel without the verb fails the first write with EINVAL and the
  run re-submits serially (`mode="serial"`); /dev/accel ioctl sessions
  have no callm UAPI yet, so dual-ANE falls back the same way until the
  accel batch ioctl exists (UAPI ask: per-job nid + batch finish drain).
  `parallel_wavefront(sessions, per_engine_handles)` runs one burst chain
  per session on its own thread; per-device engine_locks keep the two
  minors dispatching in parallel.
- `tools/ane_verify.py`: batch-K (K<=8) decode verification. Candidate
  continuations pack as S rows into one call_multi, the output surface
  splits back into K rows, `accept_prefix` returns the longest matching
  draft prefix plus the bonus pick. `Verifier` binds to any
  Resident-shaped session; `pick` defaults to fp16 argmax.

## Design notes

- The measured ~300us PROCEDURE_CALL firmware-ack floor is what
  wavefront amortizes: submits queue while hardware still executes.
- callm runs each slot's device-bound surfaces; caller data flow rides
  LINK borrows, not per-call buffers — wavefront ordering is FIFO and
  never re-orders dependent programs.
- Verify-side this is the S<=8 row trick from the h18 batched-prefill
  receipt: K rows ride one call, so a K=4..8 MTP/spec verify costs one
  layer pass, not K.

## M6 bench path (ready, not yet run)

On the t8152 dual-ANE host with a callm-capable kernel:
1. retain the layer's tile programs on one engine, submit the layer's
   program order via `wavefront_calls` — compare `ns` vs the same run
   submitted serially (`mode="serial"` control).
2. dual-ANE: `parallel_wavefront` with the per-engine program split —
   the pool-ABBA procedure from 2026-12-11-t8152-dual-ane-pool-abba.
3. verify: pack K=4..8 draft continuations as rows, time
   `Verifier.verify` vs K serial calls; report accepted tokens/step and
   effective decode tok/s vs the 111.3 tok/s batch-8 ceiling.

## Tests

`tests/test_ane_wavefront.py`, `tests/test_ane_verify.py`: 14 units —
burst chunking/order, verb roundtrip, EINVAL fallback, partial-burst
completion, mid-run failure propagation, per-engine parallelism, K
bounds, pack/unpack, accept/bonus semantics. `pytest tests/` on the
touched files: 76 prior tests still pass.

## [LIVE] 16-inch M1 Max MacBook Pro (T6001, 7.3.0-6-2-egpu-ARCH) — falsification on ABI-1

ane-run --anec h13-anec/add (+2 h13 rung6 programs), serial --repeat 8-16
vs --batch K (t6021 batched exec / SUBMIT_BATCH, one 0x43 ioctl + K
syncpt reaps confirmed by strace):

- serial: 38-46us/call (median ~41us)
- batch K=1..16: flat ~78-91us per submitted call (batch wall/K)
- => batching submissions is ~1.8-2.3x SLOWER per call on M1 for small
  programs. The M1 per-call path is already ~40us — there is no
  ~300us firmware-ack floor to hide, and the batch payload/syncpt
  overhead is net-positive cost.

Wavefront pipelining is an H18-path optimization: it pays off where the
per-PROCEDURE_CALL firmware ack is ~300us (t8152 receipt), not on ABI-1.
The claim's correct scope is the h18 resident stack, which matches the
tooling target (callm verb lives in ane_h18, not libane).

## [LIVE] M1 Max crossover sweep — batch penalty is a fixed tax, never crosses

Same host/kernel. Real-workload parakeet island programs (~182KB,
exec 0.6-1.2ms) vs the tiny add fixture (~40us):

| program | serial per-call | SUBMIT_BATCH wall/K | batch penalty |
|---------|-----------------|---------------------|---------------|
| h13 add | 0.041 ms | 0.079-0.091 ms | ~+40-50us |
| island-pv prog-0 | 0.620 ms | 0.688 ms | +68us |
| island-attn-a-kt prog-0 | 1.185 ms | 1.274 ms | +89us |
| island-attn-a-kt prog-1 | 0.634 ms | 0.706 ms | +72us |

The batch penalty is a constant ~40-90us per submitted call at every
exec scale - the t6021 batched exec serializes per submit (payload +
syncpt reap) and does not pipeline the next submission against
in-flight execution. There is no exec size at which SUBMIT_BATCH wins
on this kernel/driver: wavefront pipelining is strictly an H18-path
optimization (its ~300us PROCEDURE_CALL ack floor is the thing the
callm burst drains in one wait).
