# The S=128 block narrows its own mask to one fast CPU: +8.64 % on the base M1, +1.26 % on the M1 Max, default on

The measured lever of `receipts/2026-12-17-ane-pin-distinct-cpu` as shipped code. `session_wide_block.py` calls
`ane_direct.colocate_fast_cpu()` before it starts its four submit workers: the calling thread's mask becomes one CPU (the lowest
numbered) of the fast cluster, the workers inherit it, and the per-thread pin (#852/#855) leaves a narrowed mask alone. The
process-wide default does not change (the whole fast cluster): the one-CPU pin made `session_prefill` 13 % slower on the M1 Max
(#855), so only the block narrows.

## Result

S=128 Qwen4 MLP block, double-buffered pipelined dispatch, resident linking, lean 144 rung, 4000 rounds per run, twelve runs per host
in the order K P P K K P P K K P P K. K is `ANE_BLOCK_COLOCATE=0` (the block as it was, the whole-cluster mask), P is the environment
untouched (the block as changed). Each P run is paired with the mean of its nearest K runs before and after it. All twelve output
digests on each host are equal, every run exited 0, and no kernel-log line matches Oops, BUG, KASAN, slab or Unable-to-handle.

| host | K us/block | P us/block | P faster by | pairs faster | per pair |
|---|---|---|---|---|---|
| base M1 | 294.9 | 268.2 | **+8.64 %** | 6 of 6 | +10.28 +9.72 +8.17 +7.14 +9.10 +5.76 |
| M1 Max | 864.8 | 853.6 | **+1.26 %** | 6 of 6 | +1.17 +1.18 +1.26 +1.48 +1.27 +1.32 |

Where the time goes (medians over the six runs of an arm; `busy` is the driver's `busy_ns` over the run divided by the rounds, the
device's time per block; `gap` is wall minus busy):

| host | arm | wall | busy | gap | busy share | wall range |
|---|---|---|---|---|---|---|
| base M1 | K | 294.9 | 244.3 | 50.6 | 82.9 % | 289.2 to 298.2 |
| base M1 | P | 268.2 | 247.1 | 21.1 | 92.1 % | 266.0 to 278.0 |
| M1 Max | K | 864.8 | 822.8 | 42.0 | 95.1 % | 863.0 to 867.1 |
| M1 Max | P | 853.6 | 827.3 | 26.3 | 96.9 % | 853.4 to 855.5 |

The gain is host gap (base M1 29.5 us per block; M1 Max 15.7 us, of which 4.5 us come back as device busy time); the device's own
time per block moves by 1.1 % and 0.5 %. The same placement done with `taskset` in the previous receipt gave +7.58 % and +2.21 %
against the same baseline; the in-process version is within the base M1 spread of that and 1 point under it on the M1 Max. Why it is
under there is not known.

Thread placement, from a snapshot of every thread's CPU list taken every 0.25 s while a run is alive (the last one is kept; worker
rows are in some runs only): under P on the base M1 the main thread is on CPU 4 (5 of 6 runs) and every worker row is on CPU 4 (20
rows in 5 runs); under K the main thread is on 4-7 and no run caught a worker. On the M1 Max every thread of the P runs is on CPU 2
(51 rows) and the K workers are on 2-9 (20 rows in 5 runs). Threads that already exist when the mask is narrowed (the numpy and BLAS
pool threads created at import) keep their mask: 35 rows on 0-7 under both arms on the base M1. The block does not use them.

## Predictions, scored

Filed in the ticket labels before the runs.

| host | prediction | result | |
|---|---|---|---|
| base M1 | P beats K by 5 to 10 %, faster in at least 5 of 6 pairs | +8.64 %, 6 of 6 | held |
| base M1 | device busy time per block within 3 % of K's | 247.1 against 244.3 us, +1.1 % | held |
| base M1 | main thread and every worker on one CPU of 4 to 7 under P, 4-7 under K | workers all on 4, main on 4; K main on 4-7 (K workers not caught) | held |
| M1 Max | P beats K by 1 to 4 %, no pair slower than K by more than 1 % | +1.26 %, no pair slower | held |
| M1 Max | every thread on CPU 2 under P, 2-9 under K | 51 rows on 2 under P; K workers 2-9 | held |

Falsifiers (P slower than K by 2 % on the base M1 or by 3 % on the M1 Max, fewer than 4 of 6 pairs faster on the base M1, a digest
mismatch, a nonzero rc, a kernel-log line): none fired.

## What this does and does not show

- Measured: the shipped change, in the shipped block, against its own kill switch, on one boot of each host, six pairs per row.
  Output is bit-identical in all twelve runs per host. 96,072 driver jobs per host.
- Not measured here: any consumer other than `session_wide_block.py` (`session_prefill` and the rest keep the whole-cluster mask and
  are untouched); the M1 Pro, M2 and later hosts, where the lowest-numbered CPU of the fast set is picked by the same rule but nothing
  was run; the +1.26 % on the M1 Max is small and every pair has the same sign (spread 1.17 to 1.48 %), but it is one boot.
- The one-CPU choice is the lowest-numbered CPU of the fast set. Another CPU of the set was not tried.
- Kernel-log note: the M1 Max log carries unrelated messages from a user-space NVIDIA client and firewall lines. Two firewall lines
  (which held LAN addresses) are removed from the M1 Max `dmesg-delta.txt` (the `dmesg_delta_lines=100` in its `summary.txt` counts
  the lines before that, 97 remain); the run directory in each `summary.txt` and a tree path in stderr warnings are replaced by
  `<run dir>` and `blocktree/`.

## Code and tests

- `tools/qwen4/ane_direct.py`: `colocate_fast_cpu()`, 24 lines with its comment. Off with `ANE_BLOCK_COLOCATE=0` or `ANE_PIN_FAST=0`;
  does nothing when there is one CPU class, no cpufreq tree, no `sched_getaffinity`, or the caller's mask is already narrower than
  every CPU the policies list; a refused pin prints one stderr line and returns None.
- `tools/qwen4/session_wide_block.py`: one call at the top of `main()`, before any worker exists.
- `tests/test_ane_direct.py`: 9 tests added, failing first (pin to the lowest CPU, tied policies, both kill switches, the switch is
  on unless exactly 0, a caller's own mask, no CPU classes, no getaffinity, a refused pin, and the per-thread pin leaving the
  inherited mask alone). `tests/test_session_wide_block.py`: one test that `main()` calls it before the first `SubmitWorker`.
  10 mutants killed (each switch, highest CPU, the caller-mask guard, the whole cluster instead of one CPU, refusal handling, the
  return value, the no-tree guard, and the call placed after the workers start).

## Reproduce

`scripts/run-block-colocate-default.sh` wrote `data/*/runs.txt`; `scripts/tables.py` regenerates both tables and every summary line
from `data/` (it calls `tools/ane_block_pin_ab.py --base K --test P`).
