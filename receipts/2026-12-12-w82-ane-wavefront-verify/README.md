# Wavefront prefill submission + batch-K decode verify (runtime side)

Lane: w82. Date: 2026-12-12. Hosts: [UNIT] container pytest; [LIVE]
16-inch M1 Max MacBook Pro (T6001, 7.3.0-6-2-egpu-ARCH); M6 boot-bench
staged on the M6 host (t8152) (see "M6 bench path").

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

- ~~The measured ~300us PROCEDURE_CALL firmware-ack floor is what
  wavefront amortizes: submits queue while hardware still executes.~~
  FALSIFIED on the M6 (see the H18 callm measurement below): the serial
  ack path already overlaps submit with execution, so launch
  front-loading buys nothing single-engine. The lever that pays is
  row-batching inside one call (execution amortization), not submit
  amortization.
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

Host: 16-inch M1 Max MacBook Pro (T6001), kernel 7.3.0-6-2-egpu-ARCH,
ane.ko loaded (ane 81920). Harness: in-tree tools/ane-run binary
(prebuilt 2026-11-29) on h13 parakeet-1 island bundles, 182400 bytes
each: island-pv/program-0.anec, island-attn-a-kt/program-0.anec,
island-attn-a-kt/program-1.anec. Serial arm is --repeat 16 (16 timed
exec calls); batch arm is one ane_exec_batch / SUBMIT_BATCH ioctl of
K submits, reported as batch wall / K. Verified real batched ioctl by
strace (one 0x43 request + K syncpt reaps).

    $ ane-run --anec island-pv/program-0.anec --repeat 16 --time
    exec ms over 16 calls (16 samples): min 0.609 p10 0.609 p25 0.610
      median 0.611 p75 0.612 p90 0.612 p99 0.661 max 0.661 mean 0.6137
    $ ane-run --anec island-pv/program-0.anec --batch 8 --time
    exec ms over 1 calls: mean 0.6547  (batch wall 5.24ms / 8 submits)
    $ ane-run --anec island-pv/program-0.anec --batch 16 --time
    exec ms over 1 calls: mean 0.6555  (batch wall 10.49ms / 16)

    $ ane-run --anec island-attn-a-kt/program-0.anec --repeat 16 --time
    exec ms over 16 calls (16 samples): min 1.179 p10 1.181 p25 1.183
      median 1.183 p75 1.187 p90 1.197 p99 1.229 max 1.229 mean 1.1870
    $ ane-run --anec island-attn-a-kt/program-0.anec --batch 8 --time
    exec ms over 1 calls: mean 1.2377  (batch wall 9.90ms / 8)
    $ ane-run --anec island-attn-a-kt/program-0.anec --batch 16 --time
    exec ms over 1 calls: mean 1.2290  (batch wall 19.66ms / 16)

    $ ane-run --anec island-attn-a-kt/program-1.anec --repeat 16 --time
    exec ms over 16 calls (16 samples): min 0.627 p10 0.629 p25 0.629
      median 0.629 p75 0.629 p90 0.630 p99 0.677 max 0.677 mean 0.6319
    $ ane-run --anec island-attn-a-kt/program-1.anec --batch 8 --time
    exec ms over 1 calls: mean 0.7141  (batch wall 5.71ms / 8)
    $ ane-run --anec island-attn-a-kt/program-1.anec --batch 16 --time
    exec ms over 1 calls: mean 0.6811  (batch wall 10.90ms / 16)

| program | serial mean/call (16 samples) | batch wall/K, K=8 | batch wall/K, K=16 | penalty/call |
|---------|------------------------------|-------------------|--------------------|--------------|
| island-pv prog-0      | 0.614 ms | 0.655 ms | 0.656 ms | +41us |
| island-attn-a-kt p-0  | 1.187 ms | 1.238 ms | 1.229 ms | +42-51us |
| island-attn-a-kt p-1  | 0.632 ms | 0.714 ms | 0.681 ms | +49-82us |
| h13 add fixture       | ~0.041 ms | ~0.079 ms | ~0.091 ms | ~+40-50us |

The batch penalty is a constant ~40-90us per submitted call across the
tested 0.041-1.187 ms programs and both K values - the t6021 batched
exec serializes per submit (payload + syncpt reap) and does not
pipeline the next submission against in-flight execution. No crossover
was observed in that tested range on this kernel/driver: wavefront
pipelining is strictly an H18-path optimization (its ~300us
PROCEDURE_CALL ack floor is the thing the callm burst drains in one
wait).

## [LIVE] M6 (T8152, boot 961612f8) — single-engine callm falsified; row-batching is the H18 lever

w91 measurement on a callm-capable ane_h18 (w91/h18-callm2, marker
`w91_callm_build_marker`): serial vs `callm` burst at N=4/8/12/16 =
**0.82x / 0.93x / 0.96x / 0.97x** — the burst never wins, converging to
parity. The model's premise was wrong on H18: the serial ack path
ALREADY overlaps the next submit with in-flight execution (each ~350us
matvec covers the next submit), so front-loading adds only per-slot
rebuild overhead at small N. The M1 Max crossover sweep's conclusion
("no ~300us floor to hide on M1; the floor is an H18 property") is now
itself corrected: the floor exists on H18 but is not launch-bound —
the serial path already hides it.

The measured H18 amortization lever is **row-batching**, not launch:
K rows in one PROCEDURE_CALL = 13.86x at K=8 in the batch-K decode
verify (5018.1us serial vs 362.1us batched, bit-exact real outputs,
`l00-gate0-h18g-fixed3`) — it amortizes EXECUTION through the single
~350us firmware-ack window, not submission. `parallel_wavefront`
(dual-engine, one burst per session) is now measured too — and also
falsified on the current driver (w91, same boot): with no
contention, a dual-ANE split completes both engines' work in a 747us
wall — near-parity with the ~682us the two engines' 341us arms cost
serially — but adding a concurrent 2-thread OpenBLAS FFN arm collapses
the ANE wall to 21.5ms (~29x the 341us single-engine arm). The
host-poll-bound finish drain in `call_multi` starves under ANY CPU
load; cross-unit wavefront needs the driver-side irq/waker finish path
before it can win (evidence:
`~/scratch/w91-anemll-m6/xunit-overlap.json` on the bench host). The
idle near-parity is the same starvation at smaller magnitude: even a
2-thread host load erased every gain.
