# The S=128 Qwen4 block is device-bound on both M1 chips; the pipelined default is neutral on the 13-inch M1 and a 3-4% win on the 16-inch M1 Max

Receipts and measurement scripts only. No code change: the profile found no host-side lever worth a default-on change, and the
measurements say why. It also corrects two things I expected: that the host side of this block is closed, and that the pipelined
dispatch behaves the same on both chips.

**Results.**

- The block is device-bound. On the 13-inch M1 the block wall is 324.9 us against a device floor of 265.7 us (the driver's own
  busy time for the block's two jobs): 82% device, 59.2 us (18.2%) above the floor. On the 16-inch M1 Max it is 871.8 us against
  824.7 us: 94.6% device, 47.1 us (5.4%) above.
- The pipelined default (double-buffered dispatch, on since #803) against the serial arm, 15 matched blocks of P S S P per
  chip and per resident-linking setting, 400 rounds a run, output digests identical in every run:

| chip, linking | median block delta, pipelined vs serial | pipelined faster in | driver busy per job, pipelined vs serial |
|---|---|---|---|
| 13-inch M1, on (default) | -0.52% (range -11.07% to +8.56%) | 8 of 15 | +6.2%, higher in 14 of 15 |
| 13-inch M1, off | **+11.42%** (+2.69% to +28.71%) | 0 of 15 | **+11.1%, higher in 15 of 15** |
| 16-inch M1 Max, on (default) | -3.73% (-5.83% to -2.71%) | 15 of 15 | +0.3%, higher in 9 of 15 |
| 16-inch M1 Max, off | -3.00% (-5.57% to -2.25%) | 15 of 15 | +0.3%, higher in 12 of 15 |

  On the M1 Max the default is a small, consistent win. On the M1 it saves nothing with linking on and costs 11% with linking off,
  and the cost is in the device: each job runs 6 to 11% longer while the pipelined arm is active, and the tails are far heavier (the
  median ring maximum of device busy is 825 us against 229 us linked, 1534 against 232 us unlinked). I did not measure why.
- No change to the default is warranted: it is right on the chip where it matters and neutral where it is not, in the default
  (linked) configuration. The unlinked M1 cost is real but sits in a non-default path.
- 5 of the 12 filed predictions were missed and one was not tested. The misses are the host-side bound, the sign of the pipelined
  effect with linking off on both chips, its size on the M1 Max with linking on, and the M1 device-time prediction (details below).

Hosts: a 13-inch M1 (T8103), kernel 7.3.0-6-1-ARCH, boot 11a39461, tree built at `78b49d86`; a 16-inch M1 Max (T6001), kernel
7.3.0-6-2-egpu-ARCH, boot 183f8cee, tree built at `fcce8325`. On both, `libane/libane.a` is byte-identical (sha256
`a737b8a6350d491f5e426b7f57d1d39e45562853c060ea0e00b3aea29c2c3e6a`) and the block code (`tools/qwen4/session_wide_block.py`,
`ane_direct.py`, `tools/ane_tl.py`) is byte-identical to origin/main (checked by checksum; `libane/` and `ane/` by `git diff`). Each run
was a guarded-queue ticket; the harness takes the ANE lock itself. The run files record a host label (`base-m1`, `m1-max`).

## Method

`scripts/profile-block.sh` runs `tools/qwen4/session_wide_block.py` (S=128, the lean 144-row rung, the NEON LUT bridge) 400 rounds
per run, two arms with the same execs, surfaces and bridge:

- `P` the default: double-buffered dispatch, gu_{i+1} submitted while the host runs block i's bridge.
- `S` `--no-pipeline`: the same work in strict series.

After every run the kernel timeline ring is decoded with `tools/ane_tl.py` (the last 256 calls, about 128 blocks): device busy per call
by task count, and the host gap between calls. Each run also records the driver's `busy_ns/jobs` over the run and the sha256 of the
dumped output; a digest that differs from the first run aborts. The device floor per block is 2 x `busy_ns/jobs` (two jobs per
block). `RESIDENT=0` turns resident linking off in both arms. The matched ABBA is 15 blocks of `P S S P` (60 runs); the block
delta compares the two P runs of a block against its two S runs.

Three datasets per chip class: an 8-run profile (13-inch M1 only, order `P S S P P S S P`), and the two 60-run ABBAs per chip. The
8-run profile and the first 60-run ABBA ran with an earlier version of the script that had linking hard-coded on and no `RESIDENT`
line in `runs.txt`; the analyzer treats a missing line as linking on, which is what ran.

## Where the time goes (60-run ABBA, linking on)

Microseconds per block unless stated. "above floor" is wall minus the device floor.

| chip, arm | wall | median round | device floor | above floor | ring host gap p50 per call | printed `device-sum` |
|---|---|---|---|---|---|---|
| M1, P | 324.9 | 292.7 | 265.7 | +59.2 (18.2%) | 22.5 | 788.3 |
| M1, S | 328.8 | 304.7 | 248.4 | +80.4 | 59.5 | 266.7 |
| M1 Max, P | 871.8 | 866.7 | 824.7 | +47.1 (5.4%) | 21.1 | 2724.0 |
| M1 Max, S | 908.3 | 902.3 | 823.4 | +84.9 | 60.8 | 852.2 |

The pipelined arm cuts the ring's host gap by 37 us (M1) and 40 us (M1 Max) per call. On the M1 Max device time is unchanged (+0.3%)
and the block gets 3.7% faster. On the M1 the device runs 6% longer in the same arm, which absorbs the gain and leaves the two arms
level.

**The harness's printed `device-sum` is not device time in the pipelined arm.** It prints 788 us on the M1 against a floor of 266 us
(2724 against 825 on the M1 Max), roughly three times too large. In the serial arm it is within 7% of the floor (267 against 248 on
the M1, 852 against 823 on the M1 Max). I did not trace the pipelined arm's accounting; the likely reading is that each worker's
measured exec time includes time spent waiting in the driver queue. This receipt uses the driver's `busy_ns/jobs` instead. I have
not changed the harness.

## The filed predictions

Each was written into the queue row before that run.

| run | prediction | result |
|---|---|---|
| M1 profile | pipelined wall within 15% of the device floor (host side closed) | **missed**: 19.5% over 8 runs, 18.2% over the 60 |
| M1 profile | serial arm above its floor by about the bridge time | not tested; the bridge was not timed separately |
| M1 profile | all digests identical | held |
| M1 ABBA, linked | median block delta inside 3% | held, -0.52% |
| M1 ABBA, linked | pipelined device busy per job higher in most blocks | held, 14 of 15, +6.2% |
| M1 ABBA, linked | pipelined ring tail larger | held, 825 against 229 us (busy), 397 against 87 us (gap) |
| M1 ABBA, unlinked | pipelined faster by 3% or more (it paid before linking and linking made it redundant) | **missed, opposite sign**: serial faster by 11.42%, 15 of 15 |
| M1 ABBA, unlinked | device busy per job within 3% between arms | **missed**: +11.1%, higher in 15 of 15 |
| M1 Max ABBA, linked | median inside 3% (the base-M1 result carries over) | **missed**: -3.73%, 15 of 15 faster |
| M1 Max ABBA, linked | pipelined busy per job higher in most blocks | held by count only (9 of 15) at +0.3%, which is no effect |
| M1 Max ABBA, unlinked | serial faster by 3% or more | **missed, opposite sign**: pipelined faster by 3.00%, 15 of 15 |
| M1 Max ABBA, unlinked | pipelined busy per job higher in most blocks | held by count only (12 of 15) at +0.3% |

The M1 Max unlinked median sits on the filed 3% boundary; the rule calls it by a hair, and I would not lean on it. The first M1
prediction came from numbers on record (about 137 us per job, about 0.30 ms per block); it missed because the block is 18% above its
device floor, not within 15%.

## What this means, and what it does not show

- The block spends 82% (M1) and 95% (M1 Max) of its wall on the device. Earlier receipts on the 16-inch M1 Max closed the host-side
  per-submit levers (batch and async submit, thread overlap, MIL fusion, weight packing, P-core pinning). This adds that, with linking
  on, the remaining host time is 59 us (M1) and 47 us (M1 Max) per block, and the pipelined dispatch does not reduce it on the M1.
- The device-time inflation in the pipelined arm on the M1 is a measured fact; its cause is not. A candidate is memory-bandwidth
  contention between the bridge running on the CPU and the ANE's weight stream, which would bite harder on the chip with less
  memory bandwidth. I did not test it (no bandwidth measurement, no run with the bridge pinned or slowed).
- The next lever is device time, not dispatch. This receipt does not size it; #835 points at the add trees in the gate pack.
- One block shape (S=128, two program shapes), 400 rounds, one boot per chip, 15 blocks per cell. Block-to-block spread on the M1
  runs from -11% to +9%, so a single paired comparison there says little. The ring holds the last 256 calls, so tails are
  sampled from about 128 blocks a run. I did not check which production paths run unlinked on this ABI.

## Reproduce

```
SRC=<tree with libane.so, tools/ane-session, tools/qwen4/, tools/ane_tl.py> ROOT=<output dir> HOSTLABEL=<label> \
  [ORDER="P S S P ..."] [RESIDENT=0] bash scripts/profile-block.sh
python3 scripts/analyze-profile.py <ROOT>/profile-*
```

`analyze-profile.py` exits 1 on a missing `DONE`, a nonzero rc, an unparsed file, a digest mismatch or fewer than four runs per arm,
prints both decision rules, and was checked on synthetic directories (a clean run, a planted digest mismatch, a planted bad rc, and
60-run ABBAs where pipelined is clearly faster, clearly slower, and level) before any host ran it. Data: `data/m1-profile`,
`data/m1-abba-linked`, `data/m1-abba-unlinked`, `data/m1max-abba-linked`, `data/m1max-abba-unlinked`, each holding `runs.txt` (the
per-run driver counters and output digests), `raw.txt` (every run's harness output and ring decode, in `##RUN <n> <arm>` and
`##RING <n> <arm>` sections, which is what the script writes as two files per run) and `analysis.txt`. The analyzer reads either
layout; point it at a `data/<name>` directory to rerun any analysis. In the harness output a Python warning's path was replaced by
`<tree>`; every measured line is unedited, and the analyses were regenerated from the consolidated files and are identical to those
computed from the per-run files. No kernel module was loaded or changed and no host was rebooted.
