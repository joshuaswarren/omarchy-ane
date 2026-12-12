# H13C dmabuf ping-pong: the PRIME pair works once the ioctl gate admits it

Date: 2026-12-12. Bench host: MacBook Pro 16 M1 Max (T6001, H13C,
/dev/accel/accel0, `ane` module). Kernels: `7.3.0-6-1-ARCH`
(linux-aurora 7.3.0.aurora6-1, module test boot) and
`7.3.0-6-2-egpu-ARCH` (normal boot, ENOTTY baseline). libane + tools
built from this branch; fixtures `fixtures/h13-anec/{add,matvec}`
(H13 index-path programs, 16 KiB / 32 KiB surfaces).

## Defect found

`ane_drm_ioctl` rejects every core ioctl below `DRM_COMMAND_BASE`
except `VERSION` with `-ENOTTY`. `PRIME_HANDLE_TO_FD` (0x2C) and
`PRIME_FD_TO_HANDLE` (0x2D) die at that gate before reaching
`drm_ioctl`, so the GEM PRIME dma-buf pair wired by the
ABI-1-minor-1 work (#691 export, #741 import) was unreachable from
userspace on every kernel carrying this ioctl filter.

Reproduced on both kernels' stock modules:

```
$ ane-pingpong --anec fixtures/h13-anec/add/program-0.anec --hops 40 --mode dmabuf
in bdx 5 (16384 B), out bdx 4 (16384 B), feed 16384 B, hops 40, mode dmabuf
export out channel failed: Inappropriate ioctl for device
```

## Fix + validation

This branch admits the two PRIME ioctls through the gate (they
resolve via `prime_handle_to_fd` / `prime_fd_to_handle`, no drm
master involved). Patched `ane.ko` built against
`/lib/modules/7.3.0-6-1-ARCH/build`, booted 6-1, `rmmod ane` +
`insmod` the patch build; accel0 bound and healthy.

`ane-pingpong` additionally got deterministic seeding of the
constant (non-fed) inputs: both modes previously ran on all-zero
surfaces, making the digest check vacuous before the first exec.

### Results (patched module, 6-1-ARCH)

add `[1,64,1,1]`, in bdx 5 + bdx 6, out bdx 4, 16 KiB surfaces:

| leg | hops | wall ms | ms/hop | final-out fnv64 |
|---|---:|---:|---:|---|
| copy   | 400 | 15.2-16.3 (3 reps) | 0.038-0.040 | ea522c3c9d0c1b83 |
| dmabuf | 400 | 14.7-16.3 (3 reps) | 0.037-0.041 | ea522c3c9d0c1b83 |

matvec `[1,512]`, 32 KiB surfaces:

| leg | hops | wall ms | ms/hop | final-out fnv64 |
|---|---:|---:|---:|---|
| copy   | 200 | 15.7 | 0.078 | 1d08ce74c4230383 |
| dmabuf | 200 | 15.4 | 0.077 | 1d08ce74c4230383 |

- **Bit-exact**: identical digests across modes on both fixtures.
  The out->in alias feeds back the same bytes the copy leg
  memcpy's; per-hop engine output is indistinguishable.
- **Wall parity, not a win**: at 16-32 KiB per hop the userspace
  memcpy (~1-2 us) is noise against ~40-80 us of engine time. The
  value is correctness of the merged pair on H13C, not throughput.
- **Device health**: `wedged` = 0 throughout; ~1300 submits across
  both modes, no dmesg errors. Post-run the box was rebooted back
  to its normal egpu kernel with the stock module.
- **Seeding matters**: the engine writes only the valid output
  region; padding bytes are never touched. An earlier seeding
  variant wrote the fed input through the aliased out surface,
  leaving nonzero padding residue that diverged the digest
  (`efa1350def3d8f83` vs `506369f138673f83` at K=1) while the
  engine-written region matched byte-for-byte. The shipped
  seeding keeps the fed surface zeroed in both modes.

## Commands

```
# stock module (both kernels): ENOTTY at export
./tools/ane-pingpong --anec fixtures/h13-anec/add/program-0.anec --hops 40 --mode dmabuf

# patched module
sudo rmmod ane && sudo insmod ane/ane.ko
./tools/ane-pingpong --anec fixtures/h13-anec/add/program-0.anec --hops 400 --mode copy
./tools/ane-pingpong --anec fixtures/h13-anec/add/program-0.anec --hops 400 --mode dmabuf
./tools/ane-pingpong --anec fixtures/h13-anec/matvec/program-0.anec --hops 200 --mode copy
./tools/ane-pingpong --anec fixtures/h13-anec/matvec/program-0.anec --hops 200 --mode dmabuf
```
