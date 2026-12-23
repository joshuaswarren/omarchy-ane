# M1 Max: the modules package for the running kernel is installed; the ANE runs again and the encoder goes from 438.4 to 199.0 ms (2.20x), bit-exact

2026-12-23, 16-inch M1 Max (T6001, H13), kernel `7.3.0-6-2-egpu-ARCH`, one boot. This is the install and the
clock A/B that #886 left open when it added `packaging/arch/omarchy-ane-modules-aurora-egpu-6.2`.

## State before

No modules package covered the running kernel, so `modinfo -n ane` named the kernel's own module.
`omarchy-ane-check --installed` reported that as a failure and named the remedy. On this boot it was worse than a
slow clock: the PMP coprocessor was running (the `omarchy-ane-pmp-dt` overlay starts it at boot), and the kernel's
own module answered every submit with `performance request failed: -16`. `ane_stats` read 0 jobs more than two
hours after boot. The run starts with one encoder call on that module: rc 1, `ane_exec failed`.

## What was done

`makepkg -f` in the recipe directory at origin/main be0e5dc1 (package version 0.5.15.be0e5dc), then, in one run
through the lab queue with the ANE lock held: `pacman -U`, `rmmod ane`, `modprobe ane`, and the measurements below.
The loaded module's build id was compared with `updates/ane.ko` after the load. The package stays installed.

## Results

All 14 rows on the packaged module returned 0. The clock level was sampled every 250 ms and the table gives the
samples taken while a job ran. One row has none: MLP leg 5 at level 5 (about 0.05 s of device time) ended between two
samples; its 1.240 ms matches the other level-5 legs, and the level-0 legs read 1.55 ms.

| workload | `dvfs_level` | sampled level | result | output |
|---|---|---|---|---|
| Parakeet encoder, median of 20 calls | 5 (default) | level-5 | 198.961 ms, 198.996 ms | `5fdcffd63b7127fb` / `c05bc26754851723` |
| | 0 | boot level | 438.454 ms, 438.416 ms | same |
| 20-member MLP chain, wall median per pass, 40 passes per leg | 5 (default) | level-5 | 1.240 1.250 1.240 1.270 1.240 1.250 1.330 1.345 ms | digest `715b3244779915ac` |
| | 0 | boot level | 1.550 ms, 1.570 ms | same |

- Encoder: 438.44 to 198.98 ms, 2.20x, the same output bytes at both levels. macOS on this Mac runs the same
  program in 137.39 ms (`docs/parakeet-encoder-pairs.md`), so Linux takes 1.45 times as long at level 5 and took
  3.19 times as long at the boot level.
- MLP chain: 1.56 ms at the boot level, 1.24 to 1.35 ms at level 5 (busy per job 55.5 to 59.6 us against 45.5 to
  49.4 us). The legs show the two groups of `2026-12-23-jw16-mlp-two-groups`: six near 1.25 ms, two near 1.34 ms.
- Kernel log: no oops, wedge, DART fault, slow-completion or PS-ACK line in the 118 lines of the run.

## State after

`modinfo -n ane` names `/lib/modules/7.3.0-6-2-egpu-ARCH/updates/ane.ko`; the loaded build id is that file's;
`dvfs_level=5`; `ane_stats` read 8080 jobs at the end of the run. The kernel's own module file is unchanged.
To go back: `pacman -R omarchy-ane-modules-aurora-egpu-6.2`, then `rmmod ane` and `modprobe ane`.

## Limits

- No reboot in this run. The next boot loads `updates/ane.ko` by depmod order; that boot is not checked here.
- One machine. The failing module is the copy in this kernel tree; whether a current linux-aurora kernel's own
  module fails the same way with the PMP running was not checked.
- Load average was 1.4 to 2.0 during the run.

## Files

`data/results.tsv`, `data/run.log` (with the pacman transcript), `data/identity.txt` and `data/pkg-identity.txt`
(hashes of the package, its module, the tools and the inputs), `data/post-state.txt`, `data/logs/` (the run wrote
`*.out`, stored here as `*.out.txt`),
`data/dmesg-ane-lines.txt`, and the two scripts as run. `data/SHA256SUMS` covers them.
