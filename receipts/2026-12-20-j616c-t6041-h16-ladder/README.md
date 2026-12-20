# J616C (T6041, M4 Max) H16 ladder receipt — in-tree driver bound, accel node live, program gap stands

2026-12-20, lane wB1 (devin/swe-2), for row R52 / issue #304. First T6041
hardware qualification row. Runs executed on `m4-max-16` (Omarchy Mac Lab,
Mac16,5 / `apple,j616c` / `apple,t6041`, kernel `7.3.0-21-1-ARCH`) through
`lab exec` — read-only on the live system: no staged kernel, no module
loads, no boot-order or driver changes. Packaged tools (`omarchy-ane-dt`,
`omarchy-ane-check`, `omarchy-ane-smoke`) ran from a depth-1 checkout of this
repo at `ddcf12f6` under `/tmp/omarchy-ane-wb1`.

This is a live-system ladder, not the `ane_h16` stage ladder: the in-tree
`ane_t6021` driver owns the node on this kernel, and `ane/h16/README-bringup.md`
itself says not to load `ane_h16.ko` over a bound `ane_t6021`. The rungs below
are the qualification steps that apply to a driver-bound H16 chip.

## Ladder rungs on this Mac (J616C)

| Rung | Result | Evidence |
| --- | --- | --- |
| 0 SoC/board identity | PASS | `/product` = `apple,j616c`, compatible `apple,t6041` (sysfs.txt) |
| 1 DT node | PASS | `/ane@484000000`, compatible `apple,t6041-ane`, `status="okay"`, source=kernel DTB `t6041-j616c.dtb` (`omarchy-ane-dt status`) |
| 2 Firmware preload reservations | PASS | reserved-memory `ane-firmware-text` (768 KiB) + `ane-firmware-data` (2736 KiB); driver accepted the expected H16 preload layout at bind (dmesg.txt) |
| 3 Driver bind | PASS | in-tree `ane_t6021` bound to `484000000.ane`; `[drm] Initialized ane 3.4.0`; `H16 accel node ready (ABI 3, programs switch within one firmware boot)` |
| 4 Accel device node | PASS | `/dev/accel/accel0` mode 0666, driver `ane_t6021`, `OF_COMPATIBLE_0=apple,t6041-ane` |
| 5 Program execution counters | measured | debugfs `stage`: `program ran=1 refused=0 quarantined=0 error=0`; `execute`: `executes 0`; `irq_timeouts=25`, `irq_wakeups=12`, `recoveries=0`, `recover_failures=0` (sysfs.txt) |
| 6 `omarchy-ane-check` | FAIL at SoC gate | `UNTESTED SoC: t6041` → `no omarchy-ane driver supports the t6041 ANE`, exit 1 — repo coverage state (`data/ane-soc/t6041.json` is `data-only`), not a hardware fault (check-and-smoke.txt) |
| 7 `omarchy-ane-smoke` | unavailable, exit 2 | `{"available": false, "reason": "no H16 program is packaged for t6041; the H15 add fixture is not one (ENOEXEC at load on T6040)"}` (check-and-smoke.txt) |
| 8 Compute verdict | not runnable | no packaged H16 program — the repo-wide T604X gap, same as J614s/T6040 |

## What ran the one program

`stage` reports `ran=1` with zero refusals, quarantines, or errors. The only
ANE client observed at boot is `apple_isp`: dmesg shows `H16 peer endpoint
set` (rings/networks/mcache addresses) immediately before `apple-isp
580000000.isp: ANE endpoint set`, then `peer endpoint unset` ~60 ms later.
The ISP's endpoint handshake is the plausible source of the single recorded
program run; no userspace ANE job was submitted in this session.

## Findings

- **The in-tree driver fully binds T6041 on a stock aurora kernel.** This
  supersedes the README's earlier "J616C reported a live ANE node with no
  driver bound" — on `7.3.0-21-1-ARCH` the node is enabled by the loader
  path, the preload is accepted, and the accel node comes up at ABI 3.
- **Preload digest is logged, not refused.** `H16 preload has the H16
  <train> layout but digest 9189fac9…` — the layout check passed and the
  driver attached the perf floor; the digest line is informational (it is
  the preload patch digest, not the firmware image sha256 in
  `data/ane-soc/t6041.json`). The build-train string is redacted here and
  in `dmesg.txt` per the public-text rule; the full line is in the lab
  exec record.
- **`irq_timeouts=25` with `recoveries=0`.** Timeouts accumulated over the
  boot (likely around the ISP endpoint set/unset window) but nothing
  recovered or failed; recorded as measured, attribution open.
- **`omarchy-ane-check` cannot pass on T6041 today**: its tested-SoC list
  does not include T6040/T6041/T603x/T81xx-H15/H17 parts — those are
  `data-only` rows pending a first judged compute row, which needs a
  packaged H16 program (promotion.md "next concrete steps" item 1).
- **The H16 program gap is unchanged and repo-wide.** Smoke exits 2
  honestly; six ad-hoc vane `h16` programs ran on J614s/T6040 but none are
  packaged for `omarchy-ane-smoke`.

## Verdict

- **Rungs 0–5 PASS/measured on J616C**: SoC identity, DT node, firmware
  preload, in-tree `ane_t6021` bind, `/dev/accel/accel0` at ABI 3, and live
  program counters (`ran=1`, zero errors).
- **Rungs 6–8 blocked repo-side, not hardware-side**: `omarchy-ane-check`
  SoC gate and the smoke both stop at "no packaged H16 program / untested
  SoC". The M4 Max ANE is driver-qualified through the accel node; a
  compute verdict waits on the same H16 program packaging that T6040 and
  T8132 need.
- **Coverage**: first T6041 row. M4 Max moves from "no driver bound" to
  "in-tree driver bound, ABI 3, program gap".

## Evidence pointers

- `dmesg.txt` — boot log extract (reserved-memory regions, preload accept,
  DRM/accel init, ISP endpoint set/unset).
- `check-and-smoke.txt` — `omarchy-ane-dt status`, `omarchy-ane-check`
  (exit 1), `omarchy-ane-smoke` JSON + exit 2, all from checkout `ddcf12f6`.
- `sysfs.txt` — product/compatible, DT node properties, driver links,
  `/dev/accel/accel0`, debugfs counters, module list.
- Lab exec records on `m4-max-16` (Omarchy Mac Lab, Maintainer lease
  2026-12-20) retain the exact command texts.
