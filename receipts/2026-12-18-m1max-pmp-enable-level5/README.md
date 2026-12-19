# M1 Max: enabling PMP unlocks the repo driver's ANE clock level — 2.20x on the Parakeet encoder, bit-exact

2026-12-18, m1max-host (T6001, J316c). Receipt plus the device-tree overlay that did it
(`t6001-pmp-enable.dts`, six lines). One host, one boot per side; the numbers below are
the medians of the runs in `before-level0/` and `after-level5/`.

## The gap this closes

`2026-12-17-m1max-ane-clock-level` showed every M1 Max ANE figure under the in-tree
driver is a level-0 figure (Parakeet whole-encoder 438.8 ms where level 5 reads 199.0 ms).
The repo's `ane_dvfs` asks for level 5 by default but was dead on this host for two
stacked reasons, both fixed here:

1. `pmp@28e700000` is `status="disabled"` in every installed kernel's device tree, so
   the `apple_pmp` driver never binds and never starts the PMP coprocessor; the DVFS
   sequence then refuses at its first gate (`perf_state` = `pmp-not-running`).
   The windows are not the problem — since #698 the driver maps them from the bound
   `pmp_report` node, no engine-node DTB change needed.
2. The omarchy-mac-boot overlay path that could carry the fix never applied anything
   on this host: `/etc/default/update-m1n1` sets `DTBS=` before calling
   `dtb_overlays_update_m1n1`, and that function returns early when `DTBS` is set —
   every overlay in `/usr/lib/omarchy-mac-boot/dtb-overlays/` was a no-op on this
   machine. (That is an omarchy-mac-boot config bug, filed in this receipt for the
   boot packaging lane; the same comment block in the config says overlays "merge
   over" the aurora DTBS, which is not what happens.) A second, smaller host quirk:
   the running kernel's modules dir carries no `dtbs/`, so the newest-*-ARCH glob in
   `dtb_overlays_update_m1n1` also expands empty.

## What was done (host-level, under host lease)

- `t6001-pmp-enable.dts` → `omarchy-pmp-enable.dtbo`, installed into
  `/usr/lib/omarchy-mac-boot/dtb-overlays/t6001/`; sets `status="okay"` on
  `/soc/pmp@28e700000` (`apple,t6000-pmp-v2`, already carrying reg/mbox/iommus/power-domains).
- Commented the premature `DTBS=` line in `/etc/default/update-m1n1` (backup kept);
  symlinked `dtbs` into the running kernel's modules dir so the stock glob finds them.
- `update-m1n1`, reboot. `pmp` then binds `28e700000.pmp`; `perf_state` reports a
  level instead of `pmp-not-running`.

## Numbers

Parakeet whole-encoder program (`program-0.anec`, 458,018,816 bytes, sha256 13c74423…,
the file of the October receipts), `ane-run --tile-shift 9`, 20 timed calls each side.
Same repo ane.ko (`main-bfc8bf8ac6`), same boot (beb43a53):

| driver state | exec ms median | per-call spread |
|---|---|---|
| repo ane.ko, PMP up, `dvfs_level=0` | 438.378 | 438.344–438.707 |
| repo ane.ko, PMP up, `dvfs_level=5` (default) | 198.978 | 198.912–199.505 |

2.202x — see `after-level5/level-pair.txt`. For context, the packaged in-tree
ane.ko on the earlier boot (99295d7e) read level 0 at 438.583 ms
(438.556–439.097, 20 calls; a different boot and a different driver). The
level-5 median sits 0.031% from the October ladder's level-5 figure
(199.04 ms) for the same program on the same chip.

Bit-exact: same repo driver, `dvfs_level=0` vs `dvfs_level=5`, identical nonzero input —
output sha256s identical (see `data-bitexact.txt`).

## Package verification (same host, later the same evening)

`omarchy-ane-pmp-dt` was built on the host with `makepkg -f` at the PR head
and installed with `pacman -U`; the hand-installed overlay was removed first,
so the only PMP overlay present is the package's. `omarchy-ane-pmp-check`
passed on every installed T6001 device tree, the install hooks rebuilt the
stage-2 trees with `pmp=okay`, and after the reboot (`package-install/`,
boot e6589779) `apple_pmp` bound `28e700000.pmp` and reported "PMP firmware
and endpoint ready" — the level engaged (`perf_state=level-5`) under the repo
driver. The host's `/etc/default/update-m1n1` carries the w9z ordering fix
(`DTBS=` below the overlay call); on a host that still sets `DTBS=` first,
the overlay path is a no-op — the upstream bug is
omacom/omarchy-mac-pkgs#339.

## Not in this receipt

- Making the repo module the loaded one by default (module packaging for the running
  kernel is a separate matter; the `.ko` here is the lab build — `after-level5/driver-identity.txt`).
- The `dtb_overlays_update_m1n1` early-return-when-DTBS-set bug — filed upstream as
  [omacom/omarchy-mac-pkgs#339](https://github.com/omacom/omarchy-mac-pkgs/issues/339).
- The in-tree driver mishandles a running PMP: `performance request failed: -16` and
  `ane_exec` fails (noted; in-tree was at level 0 anyway).
- Temperature: not sampled this run; the October level-5 soak (9,000 calls, highest
  board sensor 49.0 C) covers thermal behavior. No run combines GPU work with the
  PMP started at boot.
- Other T6001 boards (J314c, J375c): the check passes on their shipped device trees
  but only the J316c booted the overlay.
