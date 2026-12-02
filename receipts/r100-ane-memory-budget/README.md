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
identify which check in that driver returns E2BIG. The two machines ran
different driver builds (`ane` 0.5.13 from `updates/ane.ko` on the 13-inch,
the in-tree nightly driver on the 16-inch), so this receipt does not
compare their IOVA ranges.

Neither driver build exposes a `bo_total_bytes` or `bo_pool_bytes`
parameter, so the probe's closing `net-delta=0` line reads two zero
counters on these machines. It shows that BO_FREE succeeded at every step,
not that a pool counter returned to zero.

## Not measured in this receipt

- **The 14-inch M2 Max (T6021)**: its guard accepts literal read probes
  only; a BO ladder needs a matching guard entry.
- **The M6 (T8152, H18)**: `ane_h18` binds no device on the current boot.
