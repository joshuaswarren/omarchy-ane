# H13 double-buffered pipelined dispatch (gu_{i+1} under the host bridge)

Lane: w7S. Date: 2026-12-15. Hosts: jw16 `accel0` (H13/T6001) and
jwm1 `accel0` (H13/T8103), `verify_batch_k.py` + `session_wide_block.py`
over the libane ctypes binding, `flock /var/tmp/ane-run.lock`.

## What this adds

- `tools/qwen4/ane_direct.py`: `SubmitWorker` -- one `Prog` + one
  worker thread; `submit()` issues the blocking `ane_exec` ioctl
  off-thread, `done` signals completion.
- `tools/qwen4/verify_batch_k.py`: 5th positional arg `pipelined`
  (`batched` stays the default). Two Prog instances each of the gu
  and down envelopes (private surfaces), submit order
  `gu0,gu1,dn0,gu2,dn1,...`: `gu_{i+1}` is already queued on the
  device while the host runs block i's silu*mul bridge, so the bridge
  hides under device work instead of idling the engine between execs.
  `QWEN4_ROUNDS` overrides the round count (default 24).
- `tools/qwen4/session_wide_block.py`: same mode behind `--pipeline`
  (envelope arm only; errors under `--matvec`).

## Why it works on ABI 1

Concurrent exec ioctls on separate `Prog` handles queue in the driver
and serialize on the engine (probe: `dn.exec` on thread A + `gu.exec`
on thread B both complete, wall = sum of execs -- no EBUSY).
`DRM_IOCTL_ANE_SUBMIT_SYNC`'s out-fence is guaranteed already
signaled on return by the ABI-1 completion contract
(`ane/src/uapi/drm/ane_accel.h`), so threads are the only async
submit mechanism the M1 surface has. The submit order leaves two
execs of device runway ahead of every bridge, and `dn_{i-2}` always
precedes `gu_i` on-device, so a buffer is free to re-bridge once
`gu_i` completes (still waited on explicitly).

Bit-identical by construction: same .anec execs, same mapped
surfaces, same LUT bridge -- only submit timing changes. `SUBMIT_BATCH`
helped only ~0.5-1.8% on identical submits (probe, jw16); the win
here is overlap, not syscall count.

## Scope

The measured -5% to -8% applies to INDEPENDENT consecutive blocks:
every round of these benches re-runs the same block on the same
resident input, so `gu_{i+1}` never needs `dn_i`'s output and can be
submitted while block i's bridge runs. In a dependent chain -- the
next layer of one sequence, or the next verify step -- block i+1's
input does not exist until `dn_i` completes and its bridge runs, so
`gu_{i+1}` cannot be pre-submitted and the arm hides nothing. The win
applies where independent next blocks exist on the same resident
weights: concurrent sequences/batches/sessions interleaved through
the block, or pipelined speculative-verify candidates.

## Measured -- verify_batch_k, jw16 accel0, PARITY-OK all

S=256 (auto), block ms, interleaved arms. Batched reports the median
of per-block wall stamps; pipelined reports total wall / rounds (a
round mean including pipeline fill + drain -- the per-round submit
loop cannot produce per-block medians without serializing on a wait):

| rounds | batched | pipelined | delta |
|---|---|---|---|
| 24 (x5 reps) | 1.178-1.189 | 1.098-1.136 | ~-5.5% |
| 96 | 1.174, 1.181 | 1.091, 1.101 | ~-7.0% |

K=512/K=1024 (auto->S=512/S=1024), x3 reps:

| K | batched | pipelined | delta |
|---|---|---|---|
| 512 | 2.373-2.421 | 2.208-2.273 | ~-7.4% |
| 1024 | 4.297-4.380 | 3.946-4.022 | ~-8.2% |

K=144 (S=144 rung) is a loss on jw16 -- 1.058 batched vs 1.092
pipelined (+3%): at the shortest execs the prologue fill/drain and
per-job turnaround outweigh the hidden bridge. The win starts at
S>=256; the arm is opt-in, so pick it per rung/host.

## Measured -- session_wide_block, jw16, S=256, 20 rounds, PARITY-OK

Serial reports median block ms; --pipeline reports total wall / 20
rounds (round mean, same caveat as above):

| arm | block ms x3 | delta |
|---|---|---|
| serial | 1.17, 1.17, 1.18 | -- |
| --pipeline | 1.11, 1.11, 1.15 | ~-4.6% |

jwm1 accel0 was CPU-contended during measurement (other lanes on the
host): quiet-window runs show pipelined 0.419-0.433 ms vs batched
0.523-0.527 ms (~-18%), but loaded windows invert it -- the four
submit threads contend with host load. Consistent, unconditional win
measured on jw16; use when the host has CPU headroom.

## Notes / traps

- `maxdiff_fp64_realrows` identical across arms (0.00606 S=256):
  parity is exactly the batched arm's.
- Pipelined `device_sum_ms_per_block` counts each worker's exec span
  including its queue wait, so it reads ~3x wall -- it is a submit
  span, not device-busy time.
- The remaining ~4% over the exec floor is prologue fill + drain and
  per-job engine turnaround; deeper buffers do not help (runway is
  already 2 execs).
- Requires a single full-S down tile (every lean `downK{S}` rung);
  multi-tile fallbacks stay on the batched arm.
