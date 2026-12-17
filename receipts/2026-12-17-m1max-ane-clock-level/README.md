# M1 Max: the loaded driver runs the ANE at its lowest clock level; level 5 is 2.2x on the Parakeet encoder

Receipt only (two scripts and their output). No driver, module or device-tree change, no module loaded, no reboot.

Finding: on the 16-inch M1 Max (T6001) with the in-tree `ane.ko` that is loaded today, the whole Parakeet encoder takes
**438.778 ms** per call (median of 20, min 438.766, max 439.577). The repo's level ladder for this program on this chip
(`2026-10-30-ane-level5-soak`) has level 0 at 438.75 ms and level 5 at 199.04 ms. So the ANE is running at the level the
repo's `ane_dvfs` exists to raise, and the loaded driver has no way to. Every device-bound M1 Max figure measured on this host
under this driver (the S=128 block profile in #840, the 413 us per job of the gap and companion receipts) is a level-0 figure.

## Profile (read-only, `scripts/profile-readonly.sh`, `data/profile-readonly.txt`)

- Kernel log: `ane 285c04000.ane: performance controller not running; running at the firmware's level`.
- The loaded module is the in-tree `ane.ko` (`intree: Y`) with the parameters `boost_idle_ms dart_contain tm_abort map_batch
  autosuspend_ms stats map_mode`. It has no `dvfs_level` parameter. Its sysfs shows `performance_level` 0 and
  `performance_error` 0 (both read-only) and `memory_vote` `unsupported`; none of these three names exist in this repo's
  driver, which exposes `perf_state` and takes `dvfs_level`.
- Device tree: the ANE node has one window, `engine`, and an `apple,performance-controller` link. It has none of the `dvfs`
  and `ptd` windows the repo's `ane_dvfs` maps. `pmp@28e700000` (`apple,t6000-pmp-v2`) is `status = "disabled"` with no driver
  bound; the `apple-pmp` module is present and has nothing to bind to. `pmp_report` (`apple,t6000-pmp-v2-report`) is bound to
  `apple-pmp-report`.
- The running kernel has no build tree: `/usr/lib/modules/<kernel>/build` is a symlink to a tree that no longer exists (no
  `Makefile`, no `Module.symvers`). An earlier receipt (`2026-12-12-m1max-h13-mlp-chain-abba`) found the same: the module is a
  hand-dropped build with no package owner.

## Measurement (`scripts/run-level-probe.sh`, `data/level-probe/`)

One guarded run: the Parakeet whole-encoder program (458,018,816 bytes, sha256 prefix `13c74423`, the file of the October
receipts), one `ane-run` process (`--tile-shift 9`, the protocol of `2026-10-11-m1-parakeet-operating-point`), 20 timed
calls on zero inputs after a 20 s idle (device time does not depend on the data), rc 0.

| quantity | value |
|---|---|
| exec time per call, median / min / max (20 calls) | 438.778 / 438.766 / 439.577 ms |
| spread, p10 to p90 | 438.767 to 438.804 ms (0.008%) |
| `ane_stats` busy per job (8,775,292,075 ns over 20 jobs) | 438.765 ms |
| `performance_level`, `performance_error` before and after | 0, 0 |
| October control on this machine, shipped driver of that time | 438.577 ms |
| repo ladder, level 0 / 1 / 2 / 3 / 4 / 5 | 438.75 / 289.68 / 240.57 / 216.93 / 206.46 / 199.04 ms |

The measured median is 0.006% from the ladder's level 0; level 1 would read 34% lower. The kernel log delta of the run (15 lines)
is an unrelated `nvidia-smi` driver version mismatch from another process; no Oops, BUG, KASAN, slab or Unable-to-handle line.

## Prediction, written into the queue label before the run

| prediction | result | |
|---|---|---|
| median within 5% of 438.6 ms (level 0), the 20 calls within 1% of each other, `performance_level` still 0 after | 438.778 ms (0.04% from 438.6), spread 0.008%, 0 | held |
| falsifier: median under 330 ms (the ANE is already at level 1 or above), or rc, or any error line in the kernel log | none | not fired |

## What it means, and what is not done

- The lever: the repo's level ladder says level 5 takes this program from 438.75 to 199.04 ms (2.20x), bit-exact, with a 30
  minute soak of 9,000 calls (`2026-10-30-ane-level5-soak`; highest board sensor 49.0 C, none of the sensors is the ANE). In the same receipts the Qwen decode step with the
  S1-GPTQ packages falls 0.1010 to 0.0787 s from level 1, and with the fp16 packages it does not change from level 1 (the program
  is then memory-bound). Which M1 Max workloads gain how much at level 5 over level 0 is not measured here beyond the Parakeet
  encoder; the October rung measurement (busy per job 1.0727 ms at level 0, 0.6471 at level 1) says about 40% for a
  bandwidth-bound rung.
- Not done, and not mine to decide: (a) loading the repo's `ane` build, which asks for level 5 by default and maps its clock
  windows from the bound `pmp_report` node (#698), in place of the in-tree module. It cannot be built for the running kernel on
  this host today because the build tree is gone. That the #698 mapping works with this device tree and this kernel is an
  inference from the commit, not something tested here. (b) Enabling `pmp@28e700000` with a device-tree overlay so the in-tree
  performance controller can run; that needs a reboot. Neither was attempted.
- The level is inferred from the match to the ladder (same program hash, same chip), not read from a register. The driver's
  own `performance_level` of 0 and its log line agree with it.

## Caveats

- One boot, one run of 20 calls on one program. No temperature was sampled in this run.
- The zero inputs mean the encoder output is not checked; the claim is about time, not correctness at any level.
- `ane-run` was built from the tree under test on the host (sha256 prefix `5deff928`); the program file and the script are
  pinned in the queue row.

## Reproduce

`bash scripts/profile-readonly.sh` on the M1 Max (read-only; needs `sudo -n` for the kernel log). For the probe, build
`tools/ane-run` (`make -C tools ane-run`), have the Parakeet whole-encoder `program-0.anec` (the omarchy-mlx bundle) and run
`ANEC=... ANERUN=... bash scripts/run-level-probe.sh` under the idle guard or with nothing else using the ANE; compare the median
with the ladder in `receipts/2026-10-30-ane-level5-soak/levels.csv`.
