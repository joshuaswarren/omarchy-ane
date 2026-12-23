# M1 Max: a spin head on the completion wait is worth 0 to 2 percent on lean chains; the clock level is worth 2.20x on the encoder, same module, same boot

2026-12-23, 16-inch M1 Max (T6001, H13), kernel `7.3.0-6-2-egpu-ARCH`, one boot. Receipt of a tested driver
change that is not merged, with its numbers, so the idea is not tried again without a new reason. The tested
patch is `data/poll-spin.patch`.

## The question

`ane_tm_execute` waits for a job with `read_poll_timeout(..., sleep_us = 1, ...)`: a poll that sleeps between
reads. Earlier work named this wait as the remaining kernel-side cost of a lean job (receipt
`2026-12-16-jw16-ane-submit-tax-falsification`). The patch polls every microsecond without sleeping for the first
`poll_spin_us` after the doorbell, then falls back to the sleeping poll. Prediction, written down before the run:
the 20-member MLP chain pass gets 10 to 25 percent shorter at `poll_spin_us=256`.

## Method

One build of the driver with the patch, loaded in place of the kernel's own module for the run and removed after
it. The parameter is a runtime switch (0 is the sleeping poll alone), so every comparison is the same module on the
same boot. MLP chain: 40 passes of one block per leg, 24 legs in the mirrored order 0 32 64 128 256 512 512 256 128
64 32 0, twice. 2-member fixture chain (add, matvec) and the whole Parakeet encoder at 0 / 256 / 256 / 0. One arm
at `dvfs_level=0`. The clock level was sampled from `perf_state` and `ane_stats` every 250 ms while jobs ran. The
run went through the lab queue with the ANE lock held for all of it. Pass and fail criteria were fixed before the
run; `data/analyze.py` scores them.

## Results

MLP chain, wall median per pass in ms, the four legs of each value in run order. Output digest `715b3244779915ac`
in all 26 legs. Clock level 5 in every leg of this table.

| `poll_spin_us` | leg medians (ms) | mean | busy per job (us) |
|---|---|---|---|
| 0 | 1.400 1.410 1.435 1.240 | 1.371 | 48.5 |
| 32 | 1.380 1.310 1.370 1.430 | 1.373 | 48.0 |
| 64 | 1.380 1.250 1.260 1.260 | 1.288 | 45.7 |
| 128 | 1.260 1.390 1.380 1.250 | 1.320 | 46.4 |
| 256 | 1.250 1.390 1.390 1.260 | 1.323 | 46.4 |
| 512 | 1.390 1.390 1.390 1.390 | 1.390 | 47.5 |

The legs fall into two groups, near 1.25 ms and near 1.39 to 1.43 ms. Both groups appear at 0, at 128 and at 256,
and the mean does not fall as the value rises (512 is the slowest). The per-value means therefore measure which
group a leg landed in. These are the two leg groups of `2026-12-23-jw16-mlp-two-groups`; their cause is still
open. Inside a group the spin moves the pass by 0 to 2 percent: the slow-group legs read 1.400 to 1.435 ms at 0
and 1.380 to 1.390 ms at 64 and above, with busy per job about 2 us lower.

The registered criterion asked for a mean at 256 at least 3 percent below the mean at 0 and for the slowest 256 leg
to beat the fastest 0 leg. The mean is 3.6 percent lower, the slowest 256 leg (1.390) is slower than the fastest 0
leg (1.240): the criterion fails. The sleeping poll's wake costs about 1 to 2 us per job on this machine. The patch
is not merged.

Other rows of the same run:

| workload | arm | result |
|---|---|---|
| 2-member chain, exec median (serial / list) | spin 0 | 123.0 / 122.0 us, 119.0 / 121.0 us |
| | spin 256 | 118.0 / 117.0 us, 106.5 / 105.0 us |
| Parakeet encoder, median of 20 calls | spin 0, level 5 | 199.036 ms, 199.002 ms |
| | spin 256, level 5 | 198.989 ms, 199.012 ms |
| | spin 0, `dvfs_level=0` | 438.372 ms |
| MLP chain, wall median per pass | spin 0, `dvfs_level=0` | 1.540 ms, 1.540 ms (busy per job 55.4, 54.7 us) |

The encoder's two output hashes (`5fdcffd63b7127fb`, `c05bc26754851723`) are the same in all five runs, and the
MLP digest is the same at both clock levels.

## What the run settles besides the spin

1. **The clock level, on one module and one boot.** Encoder 438.372 ms at the boot level against 199.0 ms at level
   5: 2.20x. MLP chain pass 1.540 ms against 1.24 to 1.44 ms. Outputs bit-exact across levels.
2. **The driver from this repository runs at level 5 on this boot.** `perf_state` read `level-5` and `ane_stats`
   read `dvfs_level 5` in every sample taken while a job ran at the default `dvfs_level` (all 24 sweep legs and
   the four encoder runs have one). `perf_state` reads `level-0` whenever the device is
   runtime-suspended, so a read between jobs does not tell the level. The receipt
   `2026-12-23-jw16-repo-driver-mlp-speedup` read it that way; its statement that both sides of its comparison ran
   at level 0 is corrected there.
3. **The kernel's own `ane` module could not run a job on this boot.** With the PMP coprocessor running, every
   submit ended in `performance request failed: -16` (`ane_exec failed`, `CHAIN ... exec-failed`): before the
   swap, and again after the original module was put back. `data/dmesg-ane-lines.txt` has the lines. On this
   machine the PMP is started at boot by the `omarchy-ane-pmp-dt` overlay, and no modules package covered the
   running kernel, which `omarchy-ane-check --installed` reports as a failure with the remedy.
   `2026-12-23-m1max-egpu-module-package` is the install of that package.

## Limits

- Four legs per value. The two leg groups are a larger effect (10 percent) than anything the spin does.
- One machine, one boot, load average 0.8 to 0.9. Other lanes' work could run beside the legs.
- The in-tree module gave no baseline in this run because it could not run; the same-clock submit-path comparison
  uses the 1.540 ms row here against in-tree rows from an earlier boot.

## Files

`data/results.tsv` (one row per leg), `data/run.log`, `data/analysis.txt` (the scoring), `data/identity.txt` and
`data/build-identity.txt` (hashes of the modules, tools and inputs), `data/logs/` (per-leg output and level
samples; the run wrote `*.out`, stored here as `*.out.txt`), `data/dmesg-ane-lines.txt` (the `ane` and `pmp` lines of the kernel log delta; the full delta had 113
lines and none matched the bad-line pattern in `g3spin-run.sh`), the scripts as run, and `data/poll-spin.patch`.
`data/SHA256SUMS` covers them. The host model test for the patch (`ane/test/tm_transient_fault_test.py` with the
spin cases) passed before the load, and three mutants of the patch each failed it.
