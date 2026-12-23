# M1 Max: every job wrote 32 queue base-address words, 27.5 of them for channels it does not use; skipping those takes 15 to 17 percent off a lean chain pass, bit-exact

2026-12-23, 16-inch M1 Max (T6001, H13), Linux `7.3.0-6-2-egpu-ARCH`, one boot. Installed driver `updates/ane.ko`
0.5.15.be0e5dc at clock level 5. Four guarded runs. Two are userspace only; two load a build of this branch in place
of the installed module and put the installed module back. Other people's jobs ran on the machine the whole time.

The change is a driver parameter, `tq_bar_cache`, default 0. Nothing changes for anyone until it is set to 1.

## What was found

`ane_tm_enqueue()` writes 36 registers for every job through a non-posted mapping: TQ_STATUS, the 32 TQ_BAR1
base-address words (one per channel, `ANE_TILE_COUNT` is 0x20), TQ_SIZE1, TQ_ADDR1, TQ_NID1. A channel the job has no
buffer on gets 0.

- One enqueue takes 12.3 to 12.8 us on this machine (30 leg pairs across the three runs that measured it), 0.35 us
  per write. A one-task job of the MLP chain is about 45 us from doorbell to completion, so the enqueue is about a
  fifth of what a lean job costs.
- For a member of the 20-program MLP chain 27.5 of the 32 words, on average, are 0 and were 0 in the job before.
  The other 4.5 are in use or have just been cleared.
- On this chip the queue file keeps its values between jobs: with every word still written, 363,773 unchanged words
  were read back before the next write and all agreed, 6,733 of them non-zero, in each of the two runs.

## The change

`tq_bar_cache` (0644):

| value | what a job writes |
|---|---|
| 0 (default) | all 32 words, as before |
| 1 | not the words that are 0 in this job and were 0 when the driver last wrote them |
| 2 | all 32 words; before each, the driver reads back the word if it equals its copy, and counts agreement or mismatch |

Mode 1 only leaves a 0 unwritten over a 0. If the queue file keeps its values between jobs, the registers at the
doorbell are then word for word what mode 0 leaves; mode 2 is the measurement of that "if" on a chip, and the two
runs below are that measurement for the M1 Max. Apart from it, a skipped word belongs to a channel that neither the
last job nor this one has a buffer on; that such a word cannot matter to the job is an argument, not something
measured here. Words of channels in use are written for every job. The driver drops its copy when the task manager is armed (every
runtime resume and every recovery), before a partition cycle or a quiesce, and after a job that did not complete
cleanly; the next job then writes all 32. The counts are in the device's `tq_bar` file.

Mode 2 is for checking another chip before mode 1 is used there: the engine sees exactly the writes of mode 0.

## Results

Two runs of the same sequence. Run 1 used the first commit of the branch (d0658ea3), which also had a mode that
skipped unchanged non-zero words (value 2 there; the audit was value 3, which is what its files call it). Its audit
showed that mode would save half a word per job, so it was removed; run 2 is the code as proposed (e03e3b5f, audit
is value 2) and repeats everything. All seven registered criteria passed in both.

Sequence: build the module and two tools; the installed module (2 MLP legs, the fixture pair, the encoder); swap;
mode 0 (1 leg); audit (3 MLP legs, the fixture pair, the encoder, a runtime suspend in between); 16 MLP legs in the
order 0 1 1 0 four times; the fixture pair at 0 and at 1; the encoder at 0 1 1 0; restore; 1 leg. An MLP leg is 200
passes of the 20-member chain with the session confined to cpus 2-5; the first 5 passes are dropped.

| | run 1 (d0658ea3) | run 2 (e03e3b5f) |
|---|---|---|
| audit: unchanged words read back / non-zero / mismatch | 363,773 / 6,733 / 0 | 363,773 / 6,733 / 0 |
| MLP job at mode 1: words written / skipped | 4.50 / 27.50 | 4.50 / 27.50 |
| MLP wall per pass, mode 0, leg medians (ms) | 1.31 to 1.39 | 1.34 to 1.40 |
| MLP wall per pass, mode 1, leg medians (ms) | 1.11 to 1.17 | 1.09 to 1.17 |
| mode 1 against mode 0, median of leg medians | -15.24 % (-17.65 to -13.53) | -17.09 % (-19.00 to -15.24) |
| pooled passes, mode 0 to mode 1 (ms) | 1.35 to 1.14 | 1.37 to 1.14 |
| ring, first submit to last end of a pass | -16.46 % (-18.66 to -14.37) | -17.03 % (-20.11 to -13.93) |
| ring, end of one member to submit of the next (us) | 13.83 to 4.17 | 13.84 to 4.21 |
| ring, sum of doorbell-to-completion per pass, mode 0 and mode 1 (us) | 893.5 and 897.5 | 900.7 and 900.3 |
| one enqueue, installed module (us) | 12.34 to 12.61 | 12.29 to 12.44 |
| one enqueue, mode 0 (us) | 12.29 to 12.63 | 12.42 to 12.79 |
| one enqueue, audit (us) | 14.42 to 14.81 | 14.42 to 14.54 |
| one enqueue, mode 1 (us) | 2.92 to 3.02 | 2.92 to 3.17 |
| fixture CHAIN (2 jobs), session exec, mode 0 to mode 1 (us) | 109.0 to 90.0 | 109.0 to 90.5 |
| encoder median, installed module (ms) | 198.981 | 198.984 |
| encoder medians, mode 0 (ms) | 198.967, 198.983 | 198.943, 198.950 |
| encoder medians, mode 1 (ms) | 198.951, 198.963 | 198.961, 198.938 |

The intervals are 95 percent, from 10,000 resamples of the 8 legs per mode.

Same bytes in every arm of both runs: digest `715b3244779915ac` in all 46 MLP legs, outputs `5fdcffd63b7127fb` and
`c05bc26754851723` in all 12 encoder runs, `2aae7dc846aaf25f` in all 96 fixture legs. The device time of a pass (the
sum of doorbell-to-completion) does not move; what goes is the time between two members. The encoder, one job of
199 ms, does not move either.

After each run the installed module was loaded again (build id f6797638..., parameters equal to the ones saved
before the swap, `wedged` 0) and a leg on it gave the digest. The kernel log of each run has the driver's load
messages for the two insmods and nothing else from the driver (`dmesg-ane-lines.txt`).

## How the enqueue was found

Two userspace rows earlier the same afternoon, both through `ane-session` of origin/main.

Row 1 asked whether the 20-member MLP pass is shorter as one SUBMIT_BATCH. It did not get an answer and failed four
of its five criteria. 18 of its 28 legs never started: the row script passed `env` an option after an assignment.
In the legs that ran, the patched session still issued 20 SUBMITs per pass. The session takes its list path only for
chains of 2 to 16 members (16 is the t6021 ring depth; SUBMIT_BATCH takes 64), and only when no two members share a
program: `mm_gate` and `mm_up` programs 4, 5 and 6 are one file, so the 20 members are 15 programs. The patch
removed the first gate only. It is not part of this change (branch `g3/session-list-cap`, 1385ec62).

So the 20-member MLP chain has never run as a batch. The sentence in
`receipts/2026-12-23-jw16-repo-driver-mlp-speedup` that SUBMIT_BATCH adds nothing for this shape compared two serial
arms; a correction is added there.

Row 2 ran the 2-member fixture chain (add, matvec), where the list path is taken (the ring shows one entry of two
tasks per CHAIN), serial against list, 12 legs of 40 calls. A batch saves nothing: session exec time 108.75 us
serial and 108.5 us list, pipe round trip 147.9 and 147.4 us. The row script's own line "a batch removes 13.37 us
per member boundary" is a quantity registered before the run that does not mean what it was registered to mean: in
the serial arm that window holds the session's reading of the first member's output, which the list arm does after
the ioctl. What the row does show is in the ring's submit-to-start time, 2.54 us serial and 15.08 to 15.25 us list.
The two paths differ between those two stamps by one call of `ane_tm_enqueue` (the serial path stamps after it, the
batch before its loop): 12.54 to 12.71 us in six leg pairs.

## What this does not show

- Any other chip. T8103, T6000 and T6002 run the same code and were not run. Mode 2 is the check for each.
- A soak. Each run is 83,052 jobs under the new build (80,000 of the MLP chain in 20 legs, 2,952 of the fixture
  pair, 100 of the encoder) in under a minute.
- A fault or a wedge at mode 1. None happened. That the copy is dropped on the two failure exits of
  `ane_tm_execute`, at arming, at a partition cycle and at a quiesce is checked on the host only.
- A decode. The workloads are the MLP chain, the 2-member fixture chain and the Parakeet encoder.
- The gap to macOS on the encoder (199.0 against 137.4 ms). This does not touch it.
- The mode 0 legs here (1.31 to 1.40 ms) are slower than the confined legs of the same afternoon (1.24 to 1.32 ms,
  `receipts/2026-12-23-m1max-submitter-cluster`). The two modes are interleaved, so the comparison holds; the
  absolute pass time depends on what else the machine is doing.
- The module on the machine is the installed one. No package was built and no default was changed.

## Tests

- `ane/test/tm_bar_cache_test.py`: the real `ane_tm_enqueue` over a fake queue file. Write and read counts per
  mode; the registers equal the request after each of 200,000 random steps of requests, dropped copies, queue
  changes and mode switches; the parameter's range; the five places that drop the copy. 15 mutants of `ane_tm.c`
  each fail it.
- `ane/test/tm_transient_fault_test.py`: both failure exits of the real `ane_tm_execute` drop the copy and a clean
  completion keeps it. Three mutants fail it.
- The run scripts were run in a sandbox of shims before each hardware run (full sequence; an audit with
  mismatches; wrong bytes at mode 1). The first sandbox run found two bugs in the script.

## Reproduce

```
echo 2 | sudo tee /sys/module/ane/parameters/tq_bar_cache    # audit: run any workload, then
cat /sys/devices/platform/soc/285c04000.ane/tq_bar           # mismatch must be 0
echo 1 | sudo tee /sys/module/ane/parameters/tq_bar_cache
```

`data/scripts/g3bar2-run.sh` is the whole second run as an idle-guard ticket; `g3bar2-verdict.py <run dir>` scores
it.

## Data

`data/` (389 files, `SHA256SUMS`): `row1-chain-list-20`, `row2-fixture-pair`, `run1-d0658ea3`, `run2-e03e3b5f`, and
`scripts`. Each run directory has its log, `results.tsv`, the verdict, the per-leg pass stamps and ring snapshots
(gzip), the module identities and parameters before and after. The saved output tensors are left out (their
digests are in `results.tsv`), and so is the kernel log delta, which holds other processes' lines; the driver's
lines from it are in `dmesg-ane-lines.txt`.
