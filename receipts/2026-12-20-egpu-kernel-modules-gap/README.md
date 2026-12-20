# 2026-12-20 — egpu kernel modules gap: root cause and fix

Host: m1max-host (16-inch M1 Max, T6001). Kernel: `7.3.0-6-2-egpu-ARCH`.
Analysis-only plus a package build; no module was installed or loaded.

## Root cause of the 2026-12-18 encoder regression (439.77 ms vs 199.04 ms)

`updates/ane.ko` ships as per-kernel packages. The installed
`omarchy-ane-modules-aurora-egpu-20` (0.5.4) targets
`7.1.12-2-20261013.20-egpu-ARCH`; no package covers
`7.3.0-6-2-egpu-ARCH`, so depmod resolves `ane` to the kernel's own
`kernel/drivers/accel/ane/ane.ko`. That build has no `dvfs_level`
parameter and logs "performance controller not running" — the encoder
runs at the firmware clock level, 2.21x slower than the level-5 test
build.

## The blocker that was not a blocker

`/usr/lib/modules/7.3.0-6-2-egpu-ARCH/build` dangles
(-> `/scratch/w7r-egpuxe-out`, cleaned). But
`linux-aurora-headers 7.3.0.aurora6-1` ships the egpu O= tree parked
under `/usr/lib/modules/7.3.0-6-1-ARCH/build`: `Makefile`
`EXTRAVERSION=-6-2`, `include/generated/utsrelease.h`
`UTS_RELEASE="7.3.0-6-2-egpu-ARCH"`, `.config`
`CONFIG_LOCALVERSION="-egpu-ARCH"`. (`include/config/kernel.release`
says `7.3.0-6-1-ARCH` — stale; utsrelease.h is the fingerprint.)
Module.symvers and include/generated are complete.

## Fix shipped

- omarchy-ane PR #886 — `packaging/arch/omarchy-ane-modules-aurora-egpu-6.2`:
  per-kernel `updates/ane.ko` package for `7.3.0-6-2-egpu-ARCH`.
  `prepare()` locates the tree by UTS_RELEASE, `OMARCHY_ANE_KBUILD`
  overrides (h18 pattern). Verified on the host: `makepkg -f` produces
  `ane.ko` with `vermagic=7.3.0-6-2-egpu-ARCH` and `dvfs_level` present;
  package payload is `usr/lib/modules/7.3.0-6-2-egpu-ARCH/updates/ane.ko`.
  Install + depmod + encoder A/B needs lab approval (module change).
- omarchy-ane PR #885 — `omarchy-ane-check` FAILs when `ane` resolves
  outside `updates/` on T6001/T6002, in `--installed` and the default
  module-built step, naming the missing package. SoC detection moved
  above the mode switch. Off-dvfs SoCs and `(builtin)` unchanged.
  5/5 pytest (stubbed `modinfo -b`); shellcheck clean.

## Evidence

- Package build log: host /tmp/omarchy-ane-w70 (scratch checkout layout),
  artifact `omarchy-ane-modules-aurora-egpu-6.2-0.5.14-1-*.pkg.tar.zst`.
- `modinfo /tmp/w70-anemod/ane/ane.ko`: vermagic `7.3.0-6-2-egpu-ARCH`,
  `parm: dvfs_level ... 1 to 5 (default 5)`.
