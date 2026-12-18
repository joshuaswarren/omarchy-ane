# jwm1 (M1 T8103) ANE dispatch profile: where a hop goes, and which levers are closed

**Date:** 2026-12-18
**Lane:** wG1
**Host:** jwm1-linux, 13-inch M1 (`apple,t8103`), kernel `7.3.0-6-1-ARCH`,
stock in-tree `ane` platform driver, `/dev/accel/accel0`
**Fixture:** `fixtures/h13-anec/matvec/program-0.anec`, edge 32768 B

Follow-up to #861 (chained zero-copy vs staged). That PR measured a 2-15%
spread; this profile explains it and bounds what userspace can still win.

## Method

The driver exposes two counters at
`/sys/bus/platform/devices/26bc04000.ane/ane_stats`: `busy_ns` (device busy)
and `jobs` (submitted tasks). Snapshotting them around a fixed-hop run gives
device-busy per job independent of wall time. `strace -f -c` gives the
syscall mix.

Probes (scratch, not in the default build - compile with
`gcc -I../libane -I../ane/src/uapi/drm -Wall -O2 -std=gnu99 -o <name> <name>.c ../libane/libane.a -lm`):
`tools/fence-probe.c`, `tools/loop-probe.c`.

## Where a hop goes

256-hop copy-mode run under strace:

```
copy: 256 hops in 15.1 ms = 0.059 ms/hop          (strace-inflated; 0.044 untraced)
ane_stats delta: jobs +256, busy_ns +7,806,422  -> 0.0305 ms device busy per job
syscalls: 266 ioctl (92% of syscall time, 29 us/call), 6 openat, 14 mmap
```

Plain submit runs (no host copy), `loop-probe`, 64 jobs x 3 runs:

```
exec x64:      0.046 / 0.045 / 0.045 ms/job wall | busy 0.037 / 0.036 / 0.036 ms/job
exec_loop(64): 0.044 / 0.064 / 0.046 ms/job wall | busy 0.036 / 0.054 / 0.038 ms/job
```

So a job is ~0.036 ms of device busy inside ~0.045 ms of wall: **~0.009 ms
(20%) is ioctl + driver + userspace**, and the submit is already **one ioctl
per job** (266 ioctls / 256 hops). There is no syscall count left to remove.

## Levers that are closed on this ABI (all measured, not inferred)

| lever | result |
|---|---|
| dma-buf channel export | `ane-pingpong --mode dmabuf` -> `export out channel failed: Inappropriate ioctl for device` (ENOTTY) |
| batched submit | `ane_exec_batch(nn, batch > 1)` -> `-ENOSYS` |
| fenced / async submit | `ane_exec_sync(nn, ANE_SUBMIT_SYNC_OUT_FENCE, -1, &fd)` -> **EINVAL** from the driver (fence-probe) |
| state-swap loop | `ane_exec_loop(nn, 64, 0, 0)` -> 0.044-0.046 ms/job, i.e. the same one-submit-per-iteration cost as plain exec |

The uapi header also states the ABI-1 completion contract: the out-fence is
"guaranteed before SUBMIT_SYNC returns", so even where SUBMIT_SYNC is
accepted it cannot overlap host work with device busy. On jwm1 the driver
rejects it outright.

Two further levers checked in the follow-up pass, both closed:

| lever | result |
|---|---|
| userspace per-call work in `ane_exec` | `timing_start`/`timing_end` are gated on `ANE_TRACE_TIMING` and return immediately otherwise; `ane_exec_with_state_swap` is a `memset` of the submit args plus a handle loop over `ANE_TILE_COUNT` - no syscall, no allocation, no mmap per call. Nothing to remove. |
| device power state | `performance_level` and `memory_vote` under `/sys/bus/platform/devices/26bc04000.ane/` both read **`unsupported`** at mode 444 - the in-tree driver on this kernel implements neither, so per-job clock/wake cost cannot be tuned from userspace or sysfs. |

## The noise floor matters more than the remaining overhead

Device busy per job ranged **0.030-0.054 ms across runs on the same fixture**
(the 0.064 ms `exec_loop` outlier carried 0.054 ms of busy with it, so it was
device-side, not host-side). That is roughly +-20% of run-to-run variance in
the thing being measured, against ~0.009 ms of addressable host overhead.

This is the honest reading of #861's 2-15% spread: the zero-copy arm removes
a real 32 KB copy per hop, but on this box a single-digit-percent claim needs
interleaved, repeated arms - a lone before/after pair can land anywhere in
that band.

## Conclusion

No userspace default-ON win >=2% is available on jwm1's ABI: the submit path
is already one ioctl per job, every batching/async/dma-buf lever is refused
by the driver, and the residual 20% is driver-side. What would unlock it is
kernel-side: an async submit that returns before completion, or
`DRM_ANE_SUBMIT_BATCH` support in the in-tree driver. Per the receipts-only
rule this PR ships the profile, not a speedup.

## Reproduce

```
make -C libane && make -C tools ane-pingpong
S=/sys/bus/platform/devices/26bc04000.ane/ane_stats
cat $S; ./tools/ane-pingpong --anec fixtures/h13-anec/matvec/program-0.anec --hops 256 --mode copy; cat $S
strace -f -c ./tools/ane-pingpong --anec fixtures/h13-anec/matvec/program-0.anec --hops 256 --mode copy
gcc -I../libane -I../ane/src/uapi/drm -Wall -O2 -std=gnu99 -o fence-probe tools/fence-probe.c ../libane/libane.a -lm
gcc -I../libane -I../ane/src/uapi/drm -Wall -O2 -std=gnu99 -o loop-probe  tools/loop-probe.c  ../libane/libane.a -lm
./fence-probe fixtures/h13-anec/matvec/program-0.anec
./loop-probe  fixtures/h13-anec/matvec/program-0.anec 64
```
