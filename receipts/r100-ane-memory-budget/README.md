# R100: ANE memory budget probe receipt

The row: the largest ANE buffer object (BO) each Mac can allocate, which
bounds the largest model buffer the ANE workspace holds. The ladder runs
`tools/ane-bo-probe` (BO_INIT and BO_FREE only: no firmware command, and
every allocation is freed before the next step) through
`tools/ane_memory_budget.py`, which also records the device-tree and driver
facts. Each receipt JSON carries the exact command, the exit code and every
ladder line; each `.txt` adds the date, kernel, module version, probe
binary SHA256 and the kernel log lines written during the ladder.

## Measured

| Machine | SoC | Largest BO | First failing size | Receipt |
|---|---|---:|---|---|
| MacBook Pro 13-inch M1 2020 (16 GB) | T8103 (H13) | **3580 MiB** | 3590 MiB, ENOSPC | `m1-13inch.json`, `m1-13inch-bisect.json` |
| MacBook Pro 16-inch M1 Max 2021 (64 GB) | T6001 (H13, DT compatible `apple,t6000-ane`) | **4095 MiB** | 4096 MiB, E2BIG | `m1max-16inch.json` |
| MacBook Pro 16-inch M1 Max 2021, second boot (64 GB) | T6001 (H13, DT compatible `apple,t6000-ane`) | **4095 MiB** | 4096 MiB, E2BIG | `m1max-16inch-egpu.json`, `m1max-16inch-egpu.txt` |
| Mac mini M6 (Apple Mac mini (M6)) | T8152 (H18, dual `apple,t8152-ane`) | **no BO ABI** — resident-program workspace: <=640 MiB/program, <=160 MiB/buffer, 144 programs/engine x 2 | n/a | `m6-t8152-h18.json`, `m6-t8152-h18.txt` |

13-inch, 2026-12-02 16:53Z, kernel `7.3.0-2-20261110.1-lab-ARCH`, ane
0.5.13, probe SHA256 `2844ad9f...d861dd`:

```
python3 tools/ane_memory_budget.py --label m1-13inch --bo-probe tools/ane-bo-probe \
    --sizes 1024,2048,3500,3600,4000,4095,4096
```

1024, 2048 and 3500 MiB allocate; 3600, 4000, 4095 and 4096 MiB fail with
"No space left on device". The bisect run (`--sizes
3500,3520,3540,3560,3570,3580,3590,3600`) allocates up to 3580 MiB and fails
at 3590 MiB.

16-inch, 2026-12-02 17:06Z, kernel `7.3.0-lab-nightly` with its in-tree
`ane` driver (`kernel/drivers/accel/ane/ane.ko`, no module version), same
probe binary:

```
python3 tools/ane_memory_budget.py --label m1max-16inch --bo-probe tools/ane-bo-probe \
    --sizes 1024,2048,3500,3600,4000,4095,4096
```

Every size up to 4095 MiB allocates; 4096 MiB fails with "Argument list too
long" (E2BIG) and logs no kernel line. MemAvailable was 61,337,648 kB.

16-inch second boot, 2026-12-16 22:25Z, kernel `7.3.0-6-2-egpu-ARCH` with
its in-tree `ane` driver (`kernel/drivers/accel/ane/ane.ko`, no module
version), probe SHA256 `77d94318...6cd38` (built from `ee7f789f`):

```
python3 tools/ane_memory_budget.py --label m1max-16inch-egpu --bo-probe tools/ane-bo-probe \
    --sizes 1024,2048,3500,3600,4000,4095,4096
```

Same ladder, same result to the byte: every size up to 4095 MiB allocates,
4096 MiB fails E2BIG with no kernel line. MemAvailable was 47,320,016 kB.
The two boots ran different driver builds (the `7.3.0-lab-nightly` in-tree
driver vs the `7.3.0-6-2-egpu-ARCH` in-tree driver), and the bound is
identical, so the 4095 MiB / E2BIG ceiling is a property of the shared
4 GiB dma32 IOVA class, not of one driver build.

## Reading the numbers

The bound on the 13-inch is the driver's IOVA allocator, not free DRAM.
MemAvailable was 12,537,776 kB before the ladder, and each failing step logs
`ane 26bc04000.ane: out of ANE space: -28`, which `ane_iommu_map_pages`
prints when `drm_mm_insert_node_generic` finds no free range. The driver
sizes that range in `ane_iommu_domain_init` (ane/src/ane_drv.c) to the DART
aperture, capped at 4 GiB (the dma32 class). The largest free range on this
boot was 3580 to 3589 MiB; this receipt does not measure what holds the rest
of the 4 GiB. The device tree declares no `reserved-memory` carve for the ANE
(`reserved_carves` is empty on both machines), so the ANE has no
firmware-sized workspace.

On the 16-inch the ladder reaches one page under the 4 GiB dma32 class,
and the 4096 MiB step fails with E2BIG, not ENOSPC. This receipt does not
identify which check in that driver returns E2BIG. The 16-inch ran the same
ladder on a second driver build (`7.3.0-6-2-egpu-ARCH` in-tree `ane.ko`,
`m1max-16inch-egpu.json`) and got the identical 4095 MiB / E2BIG bound, so
the in-tree driver builds share the same 4 GiB dma32 IOVA range; the
0.5.13 build on the 13-inch still has no cross-build comparison.

Neither driver build exposes a `bo_total_bytes` or `bo_pool_bytes`
parameter, so the probe's closing `net-delta=0` line reads two zero
counters on these machines. It shows that BO_FREE succeeded at every step,
not that a pool counter returned to zero.

## H18 (M6) — different workspace model

The M6's `ane_h18` driver has no `DRM_IOCTL_ANE_BO_INIT`, so the BO
ladder does not apply; its workspace is a resident-program table. The
2026-12-14 receipt (`m6-t8152-h18.txt`) records the DT/driver facts and
the effective bounds: 640 MiB total buffers per program
(`ANE_H18_PROG_MAX_BYTES`), 160 MiB per buffer (`ANE_H18_PROG_MAX_BUF`),
144 resident programs per engine at the firmware bound (145th retain
fails `-EIO`; host cap 160), two engines, and a proven 428 MiB resident
program. The practical ceiling is DRAM, not a fixed carve.

## Not measured in this receipt

- **The 14-inch M2 Max (T6021)**: its guard accepts literal read probes
  only; a BO ladder needs a matching guard entry. As of 2026-12-16 the
  host also does not answer SSH from the lane fleet.
- **The M5 (T6050)**: same guard restriction as the M2, and likewise not
  answering on 2026-12-16.
