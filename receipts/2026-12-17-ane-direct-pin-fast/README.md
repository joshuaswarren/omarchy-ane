# ane_direct pins its submitting threads to the fastest cpufreq cluster by default: base M1 +19 to +21 % per S=128 block and +9 to +12 % per burst after an idle gap, outputs bit-identical; M1 Max +0.5 to +4 %

Stacked on #851 (`tools/ane_burst_time.py` and the `--pin-cpu` result this puts into the runtime); the diff against main shows that PR's
commits until it merges.

## The change

`tools/qwen4/ane_direct.py`: each thread that calls `Prog.exec_only` (so `exec`, and the `SubmitWorker` threads) pins itself, once, to
the lowest CPU of the cpufreq policies that share the highest `cpuinfo_max_freq`. **Default on; `ANE_PIN_FAST=0` is the kill switch**
(any other value, or none, leaves it on). It does nothing, and prints nothing, when

- every cpufreq policy has the same maximum, or there is no cpufreq tree;
- the thread's affinity is already narrower than every CPU the cpufreq policies list (`taskset`, a cpuset, a caller's own pin;
  `tools/ane_cpu_pin_ab.py` pins arms itself and would otherwise be overridden on its first exec).

A refused pin prints one line to stderr and the call proceeds. `sched_setaffinity(0, ...)` applies to the calling thread, and threads
it starts afterwards inherit the mask; no consumer in `tools/` starts a thread after its first exec (`SubmitWorker` threads pin
themselves), and the kill switch is the answer for one that does.

An earlier version of this PR was opt-in (`ANE_PIN_FAST=1`). The repo rule is that a verified bit-exact speedup is not locked behind
an opt-in flag, so it is default on; the first measurements below (`data/base-m1-optin`) were taken with the opt-in code and are kept.

Tests: 14 new in `tests/test_ane_direct.py`, written failing-first (22 in the file); 15 mutants (kill switch ignored, off by default,
kill switch matching other values, pin on every call, state shared across threads, wrong CPU, slowest policy, uniform tree pins
anyway, a refused pin raises, pins the whole process, a narrowed mask not respected, the narrowed check reversed, any overlap
counted as full, no `getaffinity` ignored, a missing tree raises) are each killed. `tools/ane_direct_digest.py` (new, 7 tests, five
mutants killed) and `tools/ane_block_pin_ab.py` (new, 10 tests, eight mutants killed) are the evidence tools below. Full suite run
on the final code: see the PR.

## Profile first

Every run reads the drivers' `ane_stats` (busy_ns, jobs), the governor and frequencies, and the CPU of every pass. The motivating
profile (#851, #848): after an idle gap the unpinned submitter wakes on an efficiency core and loses 21 to 24 ms of a 190 ms burst on
the base M1, and holding the clusters at top frequency does not help. The block runs add what that profile did not have:

| base M1, S=128 block | wall per block | device busy per job | device share of the wall (2 jobs per block) |
|---|---|---|---|
| kill switch (before), median of runs | 337.9 / 328.3 us | 136.6 / 132.2 us | 81 / 81 % |
| default (after), median of runs | 266.7 / 264.9 us | 122.8 / 122.1 us | 92 / 92 % |

(two runs of eight each, `a` / `b`). The pin takes the host share of the block from about 19 % to 8 % and also lowers the drivers'
own busy time per job by 8 to 10 %. On the M1 Max the busy time per job does not move (408.9 against 412.4 us, 413.5 against 411.1).
This overturns the "host side closed, no default change warranted" reading of #840 for the base M1: that held for the unpinned
placement those runs had.

## Matched before and after

Every row is a guarded run, eight runs in the order U P P U U P P U (U = `ANE_PIN_FAST=0`, P = the shipped default), each P run
paired with the neighbouring U runs. Two independent runs of each (`a`: code without the affinity guard; `b`: the final code),
bit-exact parity checked in every run.

**S=128 Qwen4 MLP block** (`session_wide_block.py`: pipelined dispatch through three `SubmitWorker` threads, resident linking, lean 144
rung, 4000 rounds per run), paired saving of the block wall:

| host | run | before | after | saving, paired | per paired run | faster in |
|---|---|---|---|---|---|---|
| base M1 | a | 337.9 us | 266.7 us | **+21.00 %** | +19.95 +19.95 +22.08 +22.04 | 4 of 4 |
| base M1 | b | 328.3 us | 264.9 us | **+19.28 %** | +16.22 +12.12 +22.53 +22.35 | 4 of 4 |
| M1 Max | a | 870.6 us | 844.9 us | +4.33 % | +1.97 +3.24 +5.54 +5.42 | 4 of 4 |
| M1 Max | b | 869.1 us | 854.0 us | +1.94 % | +1.55 +1.65 +2.41 +2.23 | 4 of 4 |

On the M1 Max the two larger pairs of run `a` both neighbour its last U run, which was slow (919.8 us per block, 437.5 us busy per
job against 411 to 413); run `b` has no such run and gives +1.9 %. Read the M1 Max saving as about 2 %. The base M1 run `b` pair
of +12.12 % is the one with a slow P run (278.5 us against 263.7 to 265.5).

**Idle-gap bursts** (libane direct backend, the lean 144 gu and down programs, gaps 0.5, 3, 0.5 and 3 s, 0.8 s bursts, time to finish
the first 500 passes, about 190 ms of work on the base M1 and 500 ms on the M1 Max):

| host | run | gap | before | after | saving, paired | faster in |
|---|---|---|---|---|---|---|
| base M1 | a | 0.5 s | 216.85 ms | 191.42 ms | **+12.10 %** | 4 of 4 |
| base M1 | a | 3 s | 217.22 ms | 193.62 ms | **+11.47 %** | 4 of 4 |
| base M1 | b | 0.5 s | 214.85 ms | 195.79 ms | **+8.67 %** | 4 of 4 |
| base M1 | b | 3 s | 217.36 ms | 194.26 ms | **+10.82 %** | 4 of 4 |
| M1 Max | a | 0.5 s | 508.12 ms | 501.89 ms | +1.03 % | 4 of 4 |
| M1 Max | a | 3 s | 508.38 ms | 503.61 ms | +1.19 % | 3 of 4 |
| M1 Max | b | 0.5 s | 508.75 ms | 505.91 ms | +0.46 % | 4 of 4 |
| M1 Max | b | 3 s | 508.46 ms | 505.35 ms | +0.63 % | 4 of 4 |

Placement on the base M1 (first-50-ms passes on the slow cluster, median over bursts): 0 % with the pin, 77 to 92 % without
(`data/analysis.txt`). The M1 Max is not in that comparison: its two performance policies tie at 3228 MHz and the cluster labels
are an artifact of the tie-break.

The first measurement, with the opt-in code (`data/base-m1-optin`, U = untouched, P = `ANE_PIN_FAST=1`): +6.01 % and +6.65 % on the
base M1. The three base M1 runs of the same change give +6.0 to +12.1 % across 0.5 s and 3 s gaps. The pinned arm is bimodal
(191 to 196 ms or 202 to 216 ms), and that residual is not placement: those passes ran on the fast cluster. Its cause is not found.

**A whole-process pin on the M1 Max is not free.** The control row built before the runtime pin existed (`data/m1max-pincpu`, the gap
tool's `--pin-cpu`, pins the whole process to CPU 6, the first CPU of the policy that sorts first among the ties) is **slower**:
-2.53 % and -6.20 %, faster in 0 of 4. The shipped code pins only the submitting thread, to CPU 2, and shows no slowdown (rows
above), so that row is not the shipped behaviour, but it is why the guard against narrower masks matters and why a whole-process pin
was not shipped. Why CPU 6 and a process-wide mask lose 2.5 to 6 % is not found.

## Bit-exact parity

- Block: the sha256 of the dumped output `y` is **identical in all 32 block runs** (both hosts, both arms, all four runs) and equals the
  reference digest in the earlier block receipts (`588f60470de838f8...`). `data/*-block-*/runs.txt` has every digest.
- Idle-gap: the gap tool's direct backend discards outputs (its digest is always 0), so `tools/ane_direct_digest.py` hashes each
  program's output surface 0 on a fixed finite fp16 input after every run, under that run's environment, over three executions that
  must agree. All eight digest files of every run are identical (the script exits 1 otherwise; every run is rc 0):
  gu `59cb9578cb2f793e...`, down `e3208b12c868a746...` (`data/*-default-*/summary.txt`). It covers output surface 0 of two programs
  on one input; the block digest covers a full pipelined chain.

## Predictions, as filed before each run

| run | prediction | result | |
|---|---|---|---|
| base M1 idle-gap, opt-in | 8 to 12 % at both gaps | +6.01 %, +6.65 % | **missed** |
| base M1 idle-gap, opt-in | faster in 4 of 4; at least 80 % of pinned first-50-ms passes on the fast cluster; digests identical | 4 of 4 each; 100 %; 8 of 8 | held |
| base M1 idle-gap, default `a` | 5 to 12 % at both gaps, at least 3 of 4 paired runs, at least 80 % on the fast cluster, digests identical | +12.10 %, +11.47 %; 4 of 4; 100 %; 8 of 8 | held (at the edge) |
| base M1 idle-gap, default `b` (replicate, range set from `a`) | 9 to 14 % at both gaps | +8.67 %, +10.82 % | half missed: 0.3 below the range at 0.5 s |
| base M1 block `a` | within 3 % either way (the block runs back to back; I expected no effect) | +21.00 % | **missed by a wide margin** |
| base M1 block `b` (replicate, range set from `a`) | +17 to +25 %, no run slower, digests identical, saving of at least 10 % | +19.28 %; none slower; 8 of 8 | held |
| M1 Max idle-gap `a` | within 1.5 % either way | +1.03 %, +1.19 % | held |
| M1 Max idle-gap `b` (replicate) | within 2 % either way, digests identical | +0.46 %, +0.63 % | held |
| M1 Max block `a` | within 3 % either way | +4.33 % | missed (above; run-`a` caveat above) |
| M1 Max block `b` (replicate) | 0 to +6 %, no run slower, digests identical | +1.94 % | held |
| M1 Max `--pin-cpu` control | within 1.5 % either way | -2.53 %, -6.20 % | **missed** (slower) |

Falsifiers (a base M1 saving under 4 or 5 %, a digest mismatch, a nonzero rc, an M1 Max slowdown of 3 % or more, or a kernel-log
oops, BUG, KASAN, slab or Unable-to-handle line): none fired. The base M1 runs wrote 0 kernel-log lines. The M1 Max runs wrote 53 to
157 lines each (before scrubbing), none about the ANE: an `NVRM` driver version mismatch message about an NVIDIA module on that host,
the host's own `memlog` lines, and firewall drop lines. The stored `dmesg-delta.txt` copies have the firewall lines (2 to 4 per run)
removed because they carry LAN addresses.

## Not done, and limits

- **Other hosts.** M6 does not use this path (debugfs and accel sessions). Hosts with several cpufreq policies at different maxima
  (M2 and later) get the pin by default and are untested.
- **Cost to a caller with real CPU work between submits** on the pinned core is not measured in isolation. In the block the main
  thread also calls `exec_only` (the warm-up of all four surfaces), so in the measured configuration the main thread, which runs the
  host bridge, and the three `SubmitWorker` threads all end up on one CPU, and the block is still 19 to 21 % faster on the base M1 and
  about 2 % on the M1 Max. A caller that does its host work in the submitting thread is pinned for that work too.
- **Threads started after the first exec inherit the mask.** `tools/qwen4/session_prefill.py` starts a device worker and a host
  worker per run and calls `exec_only` from the main thread on some paths; I did not run it with the pin, and did not check that
  its host worker is not left sharing the pinned CPU. Its owner should run it once with `ANE_PIN_FAST=0` and once without.
- **Measurement tools that need an unpinned arm** (`tools/ane_gap_response.py` direct backend, `tools/ane_cpu_pin_ab.py`) now
  pin their submitting thread unless the environment says `ANE_PIN_FAST=0`; older receipts' unpinned arms were taken before this.
  The run scripts here set the kill switch explicitly for U. I did not change those tools.
- **Why the M1 Max does not gain more** and why a process-wide pin loses are not found. One boot per host.
- `scripts/run-pin-env.sh`, `run-block-pin.sh`, `analyze-all.py` and `placement.py` have self-contained checks only through the tools
  they call; the tools have the tests and mutants above.

## Reproduce

`scripts/analyze-all.py data` regenerates `data/analysis.txt` (it needs `tools/ane_burst_time.py`, `tools/ane_block_pin_ab.py` and
`tools/ane_gap_response.py` of this repo). `scripts/run-pin-env.sh` is the idle-gap run script and `scripts/run-block-pin.sh` the block
run script (stage `tools/` beside them as their headers say; the block run needs a tree with `libane.so`, `tools/ane-session` and
`tools/qwen4/`). Raw output dumps (`y*.npy`) are omitted; their sha256 is in each `runs.txt`.
