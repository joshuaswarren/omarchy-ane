# The one-CPU default pin made session_prefill 13 % slower on the M1 Max; pinning to the fast cluster's CPU set fixes it and keeps most of the base M1 gain

A regression in the default-on pin of #852, found by running it on a second real consumer, and the fix.

## The regression

#852 made each submitting thread of `tools/qwen4/ane_direct.py` pin itself, once, to the first CPU of the fastest cpufreq policy, default
on. It was validated on the S=128 Qwen4 block and on an idle-gap loop. `tools/qwen4/session_prefill.py` (shared-expert prefill, envelope
fast path) has a structure the block does not: its main thread warms every program, so it pins; it then starts a two-thread pool for the
host bridge and the pipelined layers, and those threads inherit the mask (`sched_setaffinity` is inherited by threads a thread starts).
Main, both pool threads and every exec then share one core while the bridge does real host work. #852 could only say that statically.

Matched run, 288 rows as 160 + 144-row blocks, 6 layers, 6 rounds, interleaved U P P U U P P U (U = `ANE_PIN_FAST=0`, P = the shipped
default), per-layer wall (median over passes after the first), output digest identical in all eight runs on both hosts:

| host | one-CPU pin (#852), P against U | faster in |
|---|---|---|
| 16-inch M1 Max | per-layer wall 2.0 to 2.3 ms, **-13.04 %** (-11.40 -10.93 -14.67 -15.16) | **0 of 4** |
| 13-inch M1 | +0.16 % (+8.92 +8.01 -8.72 -7.69) | 2 of 4 |

On the M1 Max every P run (2.335 to 2.355 ms) is slower than every U run (2.020 to 2.190 ms). On the base M1 the layer wall is about
1 ms and the first U run (1.330 ms against 0.82 to 1.13) drives the +8.9 and +8.0; read it as no effect. #852's regression is the M1 Max
number. My prediction for the M1 Max (within 3 % either way) missed and the falsifier I filed for exactly this (P slower by 3 % or more)
fired. I had said in #852 that session_prefill was not measured; this is the measurement.

## The change

`tools/qwen4/ane_direct.py`: the pin mask is the whole fast cluster, every CPU of the cpufreq policies that share the highest
`cpuinfo_max_freq` (every tied policy), not one CPU. The submitter still cannot wake on an efficiency core, and threads can spread across
the performance cores, so the threads that inherit the mask no longer share one. Everything else is as in #852: default on,
`ANE_PIN_FAST=0` kills it, pin once per thread, a no-op on a uniform or missing cpufreq tree, left alone when the thread's affinity is
already narrower than every CPU the policies list, a refused pin prints one stderr line. `fast_cluster_cpu` became `fast_cluster_cpus`.
`tools/ane_block_pin_ab.py` can now read `session_prefill.py` output (`--prefill`: median per-layer wall after the first pass; the run
must have printed `ANE-PREFILL-DONE`).

Tests, failing-first: the seven pin tests of `tests/test_ane_direct.py` that named one CPU now name the cluster (22 in the file, seven
failed before the change); 16 mutants of the pin code (kill switch ignored, off by default, kill switch matching other values, pin on
every call, state shared across threads, one CPU instead of the cluster, only the first tied policy, slowest policy, uniform tree pins
anyway, a refused pin raises, whole-process pin, narrowed mask not respected, narrowed check reversed, any overlap counted as full, no
`getaffinity` ignored, missing tree raises) are each killed. 6 new tests in `tests/test_ane_block_pin_ab.py` (16 in the file), 8 mutants
of the prefill parser killed (one survived the first tests: median against mean).

## Matched before and after, cluster mask against the kill switch

Guarded rows, the same interleaved order (U P P U U P P U), bit-exact parity in every run (the output digest is identical in all eight
runs of every row, else the row fails), rc 0, `bad_lines=0`.

| consumer | base M1 (13-inch) | M1 Max (16-inch) |
|---|---|---|
| session_prefill, per-layer wall | -0.92 % (-13.15 -2.75 +0.91 +0.91), 2 of 4 | **-0.06 %** (-0.61 +0.85 -1.47 +0.49), 2 of 4 |
| S=128 block, wall per block | **+11.83 %** (337.6 to 290.6 us), 4 of 4 | +0.52 % (868.3 to 864.3 us), 4 of 4 |
| idle-gap burst, first 500 passes | **+10.20 %** (0.5 s gap, 215.77 to 192.87 ms), **+6.32 %** (3 s gap, 215.26 to 199.62 ms), 4 of 4 each | +0.26 %, +0.20 % (3 of 4 at 3 s) |

The M1 Max regression is gone (-13.04 % to -0.06 %) and the M1 Max stays within 0.6 % of unpinned on all three consumers. The base M1
keeps most of its gain but not all: the block's +19 to +21 % with the one-CPU pin (#852) is +11.83 % with the cluster mask, and the idle-gap
burst's +8.67 to +12.10 % is +6.32 to +10.20 %. That is the price of letting the threads spread over four performance cores; I do not know
which part of the extra gain a one-CPU pin got from cache locality and which from the scheduler not moving the thread, and I did not
test a per-thread distinct CPU (each thread pinned to its own core of the cluster), which might keep both. The base M1 first P block run
is slow (307 us against 286 to 291) and sets the +11.13 pair.

## Predictions, as filed before each run

| run | prediction | result | |
|---|---|---|---|
| one-CPU prefill, base M1 | between -3 and +15 % | +0.16 % | held |
| one-CPU prefill, M1 Max | within 3 % either way | **-13.04 %** | **missed**; the falsifier fired |
| cluster prefill, base M1 | within 5 % either way | -0.92 % | held |
| cluster prefill, M1 Max | within 3 % either way | -0.06 % | held |
| cluster block, base M1 | +17 to +25 % | +11.83 % | **missed** (below; the one-CPU pin gave +19 to +21) |
| cluster block, M1 Max | 0 to +6 %, no run slower | +0.52 %, none slower | held |
| cluster idle-gap, base M1 | +6 to +13 % at both gaps | +10.20 %, +6.32 % | held (the 3 s gap at the lower edge) |
| cluster idle-gap, M1 Max | within 2 % either way | +0.26 %, +0.20 % | held |

Falsifiers of the cluster rows (P slower than U by 3 % or more, a base M1 block saving under 10 %, a digest mismatch, a nonzero rc, a
kernel-log oops, BUG, KASAN, slab or Unable-to-handle line): none fired. Kernel log: 0 new lines on the base M1; the M1 Max block and idle-gap
runs wrote 58 and 150 lines (the prefill run 0), none about the ANE (an `NVRM` version message, the host's memlog, firewall drops). The stored copies have the
firewall lines removed (LAN addresses) and local paths are scrubbed from stored output.

## What this does not show

- A per-thread distinct CPU (round robin over the cluster) is untested and may keep the base M1's larger gain.
- `session_prefill` on the base M1 is about 1 ms per layer and noisy; the cluster result (-0.92 %, 2 of 4) and the one-CPU result
  (+0.16 %) are both "no effect" at this resolution, not a measured small loss or gain.
- Only these three consumers on these two hosts, one boot each; M2-and-later hosts with several cpufreq policies get the cluster mask by
  default and are untested. `tools/ane_gap_response.py`'s direct backend and `tools/ane_cpu_pin_ab.py` still need `ANE_PIN_FAST=0` for an
  unpinned arm.
- Why the M1 Max loses 13 % with a one-CPU pin is inferred from the code (shared core), not isolated by a run with the pool threads
  pinned separately.

## Reproduce

`scripts/analyze-all.py data` regenerates `data/analysis.txt` (needs `tools/ane_block_pin_ab.py` and `tools/ane_burst_time.py`).
`scripts/run-prefill-pin.sh` is the prefill run script; the block and idle-gap rows used `scripts/run-block-pin.sh` and `run-pin-env.sh`
of `receipts/2026-12-17-ane-direct-pin-fast`. Raw dumps (`x.npy`, `y*.npy`) are omitted; their sha256 is in each `runs.txt`.
