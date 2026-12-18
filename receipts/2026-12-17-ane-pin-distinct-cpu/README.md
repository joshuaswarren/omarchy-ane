# One CPU per submitting thread is slower than the whole-cluster mask (-15.4 % on the base M1, -5.5 % on the M1 Max); all threads on one CPU is faster (+7.6 %, +2.2 %)

The merged default (#855) gives every submitting thread the whole fast cluster. It leaves part of the one-CPU pin's gain on the table
on the base M1 (+11.83 % against no pin, +14.78 % here, against +19 to +21 % for one CPU in #852), and #855 listed "a per-thread
distinct CPU" as untested. This receipt tests it, and then tests the inference its result points at.

Two A/B rows per host on the S=128 Qwen4 MLP block (`session_wide_block.py`: double-buffered pipelined dispatch through submitting
threads, resident linking, lean 144 rung), 4000 rounds per run, output digest identical in every run:

| arm | what the threads get | how |
|---|---|---|
| U | nothing (kill switch) | `ANE_PIN_FAST=0` |
| C | the whole fast cluster, the shipped default | environment untouched |
| D | one CPU each, round robin over the fast cluster | `ANE_PIN_FAST=distinct`, a mode written for this test (`data/distinct-mode.patch`, not merged) |
| S | every thread of the process on one CPU of the fast cluster | `taskset -c <cpu>`; the in-process pin leaves a narrowed mask alone, so no code differs from C |

## Result

Paired by run order (each test run against the mean of its nearest base runs before and after it), positive = the test arm is faster:

| host | row | median | pairs faster | per pair |
|---|---|---|---|---|
| base M1 | D against C | -15.37 % | 0 of 6 | -12.11 -22.77 -17.17 -18.69 -13.58 -10.24 |
| base M1 | C against U | +14.78 % | 6 of 6 | +13.51 +16.49 +15.74 +16.89 +13.81 +13.83 |
| base M1 | D against U | +2.03 % | 5 of 6 | +4.70 -4.36 +1.95 +0.67 +2.12 +4.99 |
| base M1 | **S against C** | **+7.58 %** | 6 of 6 | +4.75 +7.39 +10.29 +11.46 +7.06 +7.78 |
| M1 Max | D against C | -5.51 % | 0 of 6 | -4.29 -6.45 -6.10 -4.03 -5.74 -5.28 |
| M1 Max | C against U | +0.58 % | 6 of 6 | +0.22 +0.52 +0.48 +0.63 +0.63 +0.84 |
| M1 Max | D against U | -4.73 % | 0 of 6 | -3.91 -6.05 -5.51 -3.45 -4.96 -4.51 |
| M1 Max | **S against C** | **+2.21 %** | 6 of 6 | +2.09 +2.33 +2.40 +2.25 +2.16 +2.18 |

Where the time goes (medians over the runs of each arm; `busy` is the driver's `busy_ns` over the run divided by the rounds, so it is
the device's time per block, and `gap` is wall minus busy, the time the device waits for the host):

| host | arm | runs | wall us/block | busy us/block | gap us/block | busy share |
|---|---|---|---|---|---|---|
| base M1 | U | 4 | 340.9 | 272.7 | 68.2 | 80.0 % |
| base M1 | C | 6 + 6 | 293.1 / 293.9 | 245.7 / 244.9 | 47.4 / 49.0 | 83.8 % / 83.3 % |
| base M1 | D | 6 | 338.5 | 269.3 | 69.2 | 79.6 % |
| base M1 | S | 6 | 267.7 | 246.8 | 20.9 | 92.2 % |
| M1 Max | U | 4 | 869.0 | 824.4 | 44.6 | 94.9 % |
| M1 Max | C | 6 + 6 | 864.6 / 864.7 | 822.2 / 822.3 | 42.4 / 42.4 | 95.1 % |
| M1 Max | D | 6 | 912.1 | 828.8 | 83.3 | 90.9 % |
| M1 Max | S | 6 | 845.5 | 819.2 | 26.3 | 96.9 % |

(The two C figures are the C runs of the distinct row and of the co-location row, taken a few minutes apart: 293.1 and 293.9 us on
the base M1, 864.6 and 864.7 us on the M1 Max.)

Read straight off the tables:

- All threads on one CPU (S) takes the base M1 block from 293.9 to 267.7 us with the device's own time unchanged (244.9 to 246.8 us):
  the whole gain is the host gap, 49.0 to 20.9 us per block, and the device is busy 92 % of the wall instead of 83 %. On the M1 Max
  the same move is 16 us of gap (42.4 to 26.3 us), 2.2 % of a block that is 95 % device time.
- One CPU each (D) is worse than the cluster mask on both chips. On the base M1 it adds 21.8 us of gap and 23.6 us of device busy time
  per block; it lands where no pin at all does (D against U +2.03 %, busy and gap both close to U's). On the M1 Max it adds 40.9 us of gap.
- The kernel log of every run is free of Oops, BUG, KASAN, slab and Unable-to-handle lines; the M1 Max log carries unrelated
  NVIDIA-client driver-version messages and firewall lines. Three firewall lines (distinct row) and two (co-location row), which held
  LAN addresses and a MAC address, are removed from the two M1 Max `dmesg-delta.txt` files; nothing else is edited (the `dmesg_delta_lines=` in those two `summary.txt` files, 120 and 68, counts the lines before that removal: 117 and 66 remain; the run directory path in the last line of each `summary.txt` and a tree path in some stderr warnings are replaced by `<run dir>` and `blocktree/`). Every run exited 0
  and all 16 (distinct row) and 12 (co-location row) `y_sha256` values on each host are equal.

## Predictions, scored

Filed in the ticket labels before each run.

| row | prediction | result | |
|---|---|---|---|
| distinct, base M1 | D beats C by 3 to 10 %, faster in at least 5 of 6 pairs | -15.37 %, 0 of 6 | **missed** |
| distinct, base M1 | D against U +15 to +24 % | +2.03 % | **missed** |
| distinct, base M1 | the thread snapshots show three different single CPUs of 4 to 7 under D | the four or five threads that appear sit on 4, 5, 6, 7 with CPU 4 shared by the main thread and one worker (more threads than CPUs) | **partly missed** |
| distinct, M1 Max | D within 3 % of C either way | -5.51 %, 0 of 6 | **missed** |
| co-location, base M1 | S beats C by 3 to 10 %, faster in at least 5 of 6 pairs | +7.58 %, 6 of 6 | held |
| co-location, M1 Max | S within 3 % of C either way | +2.21 %, 6 of 6 | held (a small gain, every pair the same sign) |

Falsifiers: both distinct-row falsifiers fired (D slower than C by 2 % or more on the base M1 and by 3 % or more on the M1 Max; D
under +8 % against U on the base M1). Neither co-location falsifier fired. No digest mismatch, no nonzero rc, no kernel-log line.

## What this does and does not show

- Measured: placement alone moves the block by +7.6 % to -15.4 % on the base M1, and it does so through the host gap (and, in D, also
  through the device's busy time), at identical output. Spreading the block's threads over the cluster is the worst placement tried
  here, keeping them on one core the best.
- Inferred, not measured: the reason. The block hands work between threads, and a hand-off to a thread on another core pays a
  remote wake, so threads on one core hand off cheaper. The data fit that reading (the gap grows with spreading and shrinks with
  co-location) but nothing here times a wake or a hand-off; a cause that also moves the device's busy time (the D arm's +23.6 us on
  the base M1, where S has none) is not explained by it.
- D was not a clean "one CPU each" on the base M1: the block runs four submitting threads plus the main thread, so five threads
  shared four CPUs and CPU 4 held two. The M1 Max snapshots of D show ten threads, all on CPU 2, and no worker rows, so where the
  workers ran there is not verified; the -5.5 % is for "the mode as implemented", and a reading that threads started after the
  main thread's pin inherited its single CPU (the #852 failure mode) is a guess.
- Thread snapshots are one per 0.25 s while the run is alive and the last one is kept; worker rows appear in some runs only (base M1:
  C 1 of 6, S 6 of 6, U 2 of 4, D 4 of 6; M1 Max: C 6 of 6, S 6 of 6, U 4 of 4, D 0 of 6).
- One boot per host, six paired runs per row, 128,096 driver jobs per host in the distinct row and 96,072 in the co-location row.
  Run-to-run spread inside an arm is small (base M1 C 282.8 to 297.5 us, S 263.3 to 280.0 us), the pairs all share a sign in every row
  but D against U on the base M1.
- Not tested: S on a CPU other than the lowest-numbered fast one; other consumers (`session_prefill`'s one-CPU result in #855 was a
  13 % regression on the M1 Max, so co-location is not free for a consumer with real parallel work); the M1 Pro and M2-and-later
  hosts.

## What follows

The block consumer would take +7.6 % (base M1) and +2.2 % (M1 Max) from co-locating its own threads, on top of the cluster mask. It
cannot be the process-wide default: the one-CPU pin made `session_prefill` 13 % slower on the M1 Max (#855). A per-consumer pin
(`session_wide_block.py` narrows its own mask before its workers start; the in-process pin leaves a narrowed mask alone) keeps the
default where it is and changes only the block. That is a code change with its own before/after and is not in this PR.

This PR changes `tools/ane_block_pin_ab.py` only: `--base` and `--test` name the two arms to compare when a run directory holds more
than one (the digest check still covers every run), so the three-arm and co-location runs here are analysed by the repo's tool. The
distinct-CPU mode itself is not merged: it measured worse, and `data/distinct-mode.patch` (against the tree of #855, source and 8
tests) is what the D arm ran.

## Reproduce

- `scripts/run-block-distinct.sh` (arms U, C, D) and `scripts/run-block-colocate.sh` (arms C, S) wrote `data/*/runs.txt`; `ane_block_pin_ab.py <dir> --base C --test D`
  regenerates every `summary.txt` line from the `run<N>-<arm>.txt` files and `runs.txt`. `scripts/tables.py` regenerates the two tables above.
- `data/distinct-mode.patch` applied to the tree of #855 gives the D arm.
- Tests: `tests/test_ane_block_pin_ab.py` (21), five added for named arms, failing first; 7 mutants killed.
