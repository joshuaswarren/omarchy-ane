# J704 (T8142, M5) H17 ladder receipt — in-tree driver bound, accel node live, program gap stands

2026-12-21. First T8142 (M5) hardware qualification row. Runs executed on a
14-inch M5 MacBook Pro (`Mac17,2` / `apple,j704` / `apple,t8142`, kernel
`7.3.0-1-61-ARCH` from `linux-aurora 7.3.0.aurora1-61`) — read-only on the live
system: no staged kernel, no module loads, no boot-order or driver changes.
Packaged tools (`omarchy-ane-dt`, `omarchy-ane-check`, `omarchy-ane-smoke`) ran
directly from this repository at `1fdfe03b`.

This is a live-system ladder for a driver-bound H17 chip: the in-tree
`ane_t6021` driver owns `/soc/ane@420000000` on this kernel, so no out-of-tree
driver was loaded over it.

## Ladder rungs on this Mac (J704)

| Rung | Result | Evidence |
| --- | --- | --- |
| 0 SoC/board identity | PASS | `Apple MacBook Pro (14-inch, M5, 2025)`, compatible `apple,j704`, `apple,t8142`, `apple,arm-platform` (`sysfs.txt`) |
| 1 DT node | PASS | `/soc/ane@420000000`, compatible `apple,t8142-ane`, implicit `okay` (no `status` property), `source=kernel`, `dtb=t8142-j704.dtb` (`omarchy-ane-dt status`) |
| 2 Firmware preload reservations | PASS | reserved-memory `ane-firmware-text@10000c44000` (752 KiB) + `ane-firmware-data@1000207c000` (2752 KiB); `H17 ANE: loader hand-off verified; starting the engine` (`dmesg.txt`) |
| 3 Driver bind | PASS | in-tree `ane_t6021` bound to `420000000.ane`; `[drm] Initialized ane 3.3.0 for 420000000.ane on minor 0`; `[drm] H17 accel node ready (ABI 3, programs switch within one firmware boot)` (`dmesg.txt`) |
| 4 Accel device node | PASS | `/dev/accel/accel0` (`261, 0`, `root:accel`, session user RW ACL), driver `ane_t6021`, `OF_COMPATIBLE_0=apple,t8142-ane` (`sysfs.txt`) |
| 5 Runtime counters & state | measured | sysfs `ane_stats`: `busy_ns 0`, `jobs 0`; `firmware_stage`: `probe`; `wedged`: `0` (non-root session; debugfs not readable without root) (`sysfs.txt`) |
| 6 `omarchy-ane-check` | FAIL at SoC gate | `driver_source=intree (ane_t6021)`, `UNTESTED SoC: t8142` → `no omarchy-ane driver supports the t8142 ANE`, exit 1 — repo coverage state (`data/ane-soc/t8142.json` is `data-only`), not a hardware fault (`check-and-smoke.txt`) |
| 7 `omarchy-ane-smoke` | unavailable, exit 2 | `{"name": "add-fixture", "chip": "t8142", "die": 0, "available": false, "reason": "t8142: no omarchy-ane driver for this chip"}` (`check-and-smoke.txt`) |
| 8 Compute verdict | not runnable | no packaged H17 program for `t8142` |

## Findings

- **The in-tree driver binds T8142 on a stock `linux-aurora` kernel.** On
  `7.3.0-1-61-ARCH`, the kernel DTB enables `/soc/ane@420000000`
  (`apple,t8142-ane`), all three cold ANE DARTs (`421800000.iommu`,
  `421820000.iommu`, `421840000.iommu`) preserve inherited streams (`SID0
  only`), the loader hand-off verifies with a code pin match, and `ane_t6021`
  exposes `/dev/accel/accel0` at ABI 3.
- **Preload build-train string redacted.** The boot log prints the firmware
  train alongside the code-pin SHA-256 (`9b57486790ff41458e1d334634ed3653a4b4d3cdf443e2177d956d111da7f4c2`);
  the build-train string is replaced with `<train>` in `dmesg.txt` per the
  public-text rule.
- **ANE stayed idle after probe (`jobs 0`, `firmware_stage: probe`).** Unlike
  J616C where `apple_isp` set up an ANE peer endpoint at boot, `apple-isp
  4a0000000.isp` logged `no apple/ispane-j704.afpp (-2): no ANE endpoint, no
  MLVNR`, and no userspace ANE job was submitted in this session.
- **Deferred firmware start and clean DART state.** `ane_t6021` logged
  `H17 ANE: accel node ready; firmware starts on the first request` and
  `H17 ANE: DARTs off before ANE_SYS: streams were 0x1 0x1 0x1, PMGR 0x23ff`,
  with `wedged: 0`.
- **`omarchy-ane-check` and `omarchy-ane-smoke` stop repo-side.** `check`
  recognizes `driver_source=intree (ane_t6021)` and stops at `UNTESTED SoC:
  t8142`; `smoke` exits 2 honestly because no H17 program is packaged for
  `t8142`.

## Verdict

- **Rungs 0–5 PASS/measured on J704**: SoC identity, kernel DTB node,
  firmware preload reservations and code-pin verification, in-tree `ane_t6021`
  bind, `/dev/accel/accel0` at ABI 3, and clean idle sysfs state (`wedged=0`).
- **Rungs 6–8 blocked repo-side, not hardware-side**: `omarchy-ane-check` and
  `omarchy-ane-smoke` stop at the untested-SoC / packaged-H17-program gate.
- **Coverage**: first T8142 hardware row. M5 moves from `data only / not yet
  recorded` to `in-tree ane_t6021 bound, ABI 3, program gap`.

## Evidence pointers

- `dmesg.txt` — boot log extract (reserved-memory regions, ANE DARTs, loader
  hand-off and code pin, DRM/accel init, ISP MLVNR note).
- `check-and-smoke.txt` — `omarchy-ane-dt status`, `omarchy-ane-check`
  (exit 1), `omarchy-ane-smoke` JSON + exit 2, run from checkout `1fdfe03b`.
- `sysfs.txt` — model/compatible, DT node properties, driver bind,
  `/dev/accel/accel0`, `ane_stats`/`firmware_stage`/`wedged`, and module list.
