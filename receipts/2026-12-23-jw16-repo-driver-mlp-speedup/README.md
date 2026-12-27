# jw16: the merged main driver cuts the 20-member MLP chain from 2.59 to 1.39 ms (-46%), bit-exact - measured under a reversible module swap

Receipt. Host: jw16 (16-inch M1 Max / T6001, H13, boot
0c66412c). The loaded in-tree `ane` module (kernel 7.3.0-6-2-egpu-ARCH, an
egpu-tree copy predating #870) was swapped for the repo driver built clean
from origin/main, measured, and swapped back - the exact protocol of the
2026-12-18 #870 A/B on this box ("only the loaded ane.ko differs"), executed
under a pre-registered lab entry with rollback verified at the end (module
back at /lib/modules/.../ane.ko, "Initialized ane 1.0.0", dmesg clean,
refcount 0).

Correction, same day: the two sides did NOT run at the same clock level. This
receipt read the repo driver's `perf_state` between jobs, where it reads
`level-0` whenever the device is runtime-suspended. Sampled while jobs ran
(`receipts/2026-12-23-m1max-tm-poll-spin`, same boot), the repo driver was at
level 5; the in-tree module was at the boot level. So the 2.59 to 1.39 ms
below is the submit path and the clock together. With the clock held at the
boot level (`dvfs_level=0`) the repo driver's pass is 1.540 ms: against the
in-tree 2.59 ms that is -41 percent from the submit path, and level 5 takes
the pass from 1.540 to 1.24-1.44 ms. The in-tree rows are this morning's,
from the boot before the swap (the swap log's kernel stamps are 659 s into
a new boot), so the in-tree comparison crosses a reboot.

Second correction, same day: the bullet below that SUBMIT_BATCH adds nothing for
this shape compared two serial arms. `ane-session` takes its list path only for
chains of 2 to 16 members in which no program repeats; the MLP pass is 20
members of 15 programs, so the default arm and the serial-forced arm both
issued 20 SUBMITs per pass. On the 2-member fixture chain, where the list path
is taken (one ring entry of two tasks), a batch saved under 1 us per CHAIN
(`receipts/2026-12-23-m1max-tq-bar-shadow`). The bullet's conclusion holds for
that chain and is untested for the MLP chain.

## Results

20-member qwen4 MLP chain (blocks=1, 40 rounds per leg, 4+4 ABBA legs, arms:
repo-driver default vs repo-driver serial-forced; busy_ns/jobs deltas; sha256
of every saved output):

| driver | wall mean per pass | busy per job | jobs/pass | output digest |
|---|---|---|---|---|
| in-tree (this morning's 24-leg baseline) | 2.432-2.810 ms (median ~2.59) | 0.049-0.058 ms | 800/leg | 715b3244... |
| **repo driver, origin/main** | **1.317-1.473 ms (median ~1.39)** | 0.047-0.050 ms | 800/leg | **715b3244...** |

- **-46%** on the lean-chain workload, with outputs bit-identical across
  drivers. About -41 percent is the submit path and the rest is the clock
  level (see the correction above).
- The win is the repo driver itself (persistent-IOVA submits, ~55-58
  us/member floor) replacing the in-tree per-submit machinery (~70 us engine
  idle per job); the pass goes from ~40% engine-busy to ~72%.
- SUBMIT_BATCH adds ~nothing on top of the repo driver for this shape
  (default vs serial-forced indistinguishable, as the 12-18 receipt predicted
  at ~3% for n=2): with persistent IOVA the serial path is no longer the
  bottleneck.
- The fixture chain (2-member add->matvec): 110.0 vs 110.5 us - matches the
  12-18 repo-driver row (116 us) and jwm1's in-tree serial floor measured
  today (170.5 us there).

## Deployment

The repo driver reaches a machine through the modules package for its
kernel (`packaging/arch/omarchy-ane-modules-aurora-*`), which installs
`updates/ane.ko` so that depmod prefers it to the kernel's own module.
`omarchy-ane-check --installed` fails when no such package covers a kernel.
The install on this machine, with its numbers, is
`receipts/2026-12-23-m1max-egpu-module-package`.

Artifacts: the lab entry
`entries/g3-ane-profile/20261223T1215Z-jw16-repo-driver-load-abba.md`
(jw16 and the studio twin) holds the registered method, the swap log and
both results tables; raw legs under the run's lab artifacts with SHA256SUMS.
