# How many programs one `ane_resident_group` can hold, and what the link buys as the group grows (13-inch M1 and 16-inch M1 Max)

Follow-up to #836 (`ane_resident_link`) and #837. Receipts only, no code. #836's block has two programs (gate-up and
down), so it never asked how the link behaves with more. This measures K = 2..8 programs on one fd on both M1-family
ANE hosts.

Hosts: a 13-inch M1 (T8103, ABI 1), kernel 7.3.0-6-1-ARCH, boot 11a39461, and a 16-inch M1 Max (T6001, ABI 1),
kernel 7.3.0-6-2-egpu-ARCH, boot 183f8cee. Each ran as one guarded-queue ticket. In the raw run files the host name and
the scratch directory were replaced by a label (`base-m1`, `m1-max`, `<scratch>`); every measured line is unedited.
The tree was built at `53f310ab`; `libane/` and `ane/` are byte-identical to `1a33f6af`, the #836 merge, so this is the
shipped code. The harness `scripts/ane-scale.c` is `ane-alt.c` from the #836 receipt with two changes: a group that
returns `-ENOSPC` is reported and the loop still runs, and each line also prints the group's return code and every
program's linked-handle count.

## Method

K programs on one fd: the two Qwen4 S=128 envelope programs (gate-up `guN144`, down `downK144`) cycled to length K,
every entry its own `ane_nn` with its own buffers, called in strict round-robin, 2000 calls per run. Per K, eight runs
in the order `s g g s s g g s`: `s` is nothing linked (the driver remaps the DART on every program switch), `g` is
`ane_resident_group()` first. Each adjacent pair is one `s` and one `g`. Four `r` runs (repeat program 1, no switching)
bracket the sweep as the no-switch floor. Every line carries the driver's own `busy_ns/jobs` over the same loop, an
FNV digest of every output channel, the group's return code and each program's linked-handle count (`nres`). Tax is wall
per call minus driver busy per job. 60 runs per host, all rc 0, all digests identical within each K (`s` and `g`).

## Results

Microseconds per call. "Wall change" is the median of the four `g`-vs-`s` pair deltas; all four pair values are in
`data/*/analysis.txt`. `nres` is handles each program names from its peers: a peer costs 5 handles (4 tiles plus the
bootstrap buffer) and the programs have 4 own tiles, so about 26 slots are free.

13-inch M1 (`data/m1`), repeat floor 8.6:

| K | group_rc | nres per program | tax unlinked | tax linked | wall change |
|---|---|---|---|---|---|
| 2 | 0 | 5 | 71.2 | 8.4 | -29.5% |
| 3 | 0 | 10 | 73.6 | 8.4 | -30.3% |
| 4 | 0 | 15 | 76.5 | 9.2 | -31.1% |
| 5 | 0 | 20 | 72.7 | 8.6 | -31.2% |
| 6 | 0 | 25 | 71.5 | 9.8 | -29.9% |
| 7 | -28 (`ENOSPC`) | 25 | 78.0 | 27.8 | -25.1% |
| 8 | -28 (`ENOSPC`) | 25 | 72.4 | 34.1 | -18.7% |

16-inch M1 Max (`data/m1max`), repeat floor 13.3:

| K | group_rc | nres per program | tax unlinked | tax linked | wall change |
|---|---|---|---|---|---|
| 2 | 0 | 5 | 91.4 | 13.1 | -15.7% |
| 3 | 0 | 10 | 93.4 | 13.4 | -14.4% |
| 4 | 0 | 15 | 90.1 | 13.7 | -14.8% |
| 5 | 0 | 20 | 94.5 | 14.1 | -14.9% |
| 6 | 0 | 25 | 95.9 | 14.0 | -15.9% |
| 7 | -28 (`ENOSPC`) | 25 | 90.9 | 36.5 | -10.0% |
| 8 | -28 (`ENOSPC`) | 25 | 93.0 | 43.6 | -9.4% |

1. **Up to six programs link in full on one fd.** Every program names all 5(K-1) peer handles for K = 2..6 and the
   linked tax stays at the repeat floor (within 1.2 us on the M1, 0.8 us on the M1 Max). Naming up to 25 extra handles
   in every submit costs 0.2-0.4 us per added program, which is not measurable against the 70-95 us remap it removes.
2. **At seven programs the group runs out of slots.** `ane_resident_group` returns `-ENOSPC` and every program
   holds exactly 25 handles (5 of its 6 peers). The link still pays: the wall gain falls from about 30% to 25% (K=7) and
   19% (K=8) on the M1, and from about 15% to 10% and 9% on the M1 Max, instead of disappearing.
3. **Why it degrades that way (post-hoc, derived after seeing the data, not a prediction).** The group links each
   program to the lowest-index peers that fit, and a job names its own program's buffers as well as its linked peers'.
   With K=7, programs 0-5 each end up naming the same six programs' buffers {0..5}, while program 6 names its own plus
   peers 0-4, {0..4, 6}; only the switches 5 to 6 and 6 to 0 change the set, 2 of 7. With K=8 programs 6 and 7 each name
   {0..4, self}, so 5 to 6, 6 to 7 and 7 to 0 change it, 3 of 8. For K up to 6 no switch changes it, matching the
   floor-level linked tax. `scripts/link-order-sim.py` replays the group's loop and prints these counts
   (`data/link-order-sim.txt`). Fitting `tax linked = floor + (changing switches / switches) x (tax unlinked - floor)`
   gives, against measured: M1 Max K=7 35.5 vs 36.5, K=8 43.2 vs 43.6; M1 K=7 28.5 vs 27.8, K=8 32.6 vs 34.1. The fit is
   within 1.6 us in all four cells (the largest miss is the M1 at K=8, 1.57 us; the M1 Max's are 1.06 and 0.46 us); it
   has no free parameter beyond the two switch counts read from the link order. The inputs are the floor (8.64 and 13.30
   us), the unlinked tax at that K, and the switch counts, so `data/*/runs.txt` is enough to redo it.
4. Device work does not change: driver busy per job linked over unlinked is 0.951-1.010 on the M1 (medians 0.960-1.003)
   and 0.994-1.000 on the M1 Max.

## The filed prediction against the result

Prediction: the group links every program up to K=6 and returns `-ENOSPC` from K=7 (5 peers fit, 6 do not); linked tax
within 20 us of the floor up to K=6 with the unlinked tax flat near 55-90 us; busy per job equal within 5%; every digest
identical. Falsifiers: K=6 returns `-ENOSPC` or K=7 links fully; linked tax rising more than 10 us per added peer; a digest
mismatch; a nonzero rc.

- Frontier at K=6/7, tax within 20 us of the floor, digests identical, rc 0: held on both hosts.
- Unlinked tax flat near 55-90 us: held on the M1 (71-78) and **missed on the M1 Max (90-96)**, a few us above the band,
  which came from the earlier per-submit figure rather than from this data.
- Busy within 5%: held on the M1 on means (worst 0.951) and medians; held on the M1 Max.
- No falsifier occurred. The linked-tax growth is 0.2-0.4 us per added program against a 10 us limit.

## Noise

On the M1 two leading `s` runs were slow starts: K=4 run 1 (busy 164.5 us against 140.1 us for the other `s` runs) and
K=7 run 1 (164.5 against 147.0). They make the K=4 pair 1 read -43.3% against -26 to -33% for the other three pairs and
pull the mean busy ratio to 0.952 and 0.951 at K=4 and K=7. On the other five Ks the leading `s` run's busy is within
1.5% of its siblings (its wall within 4.2%, K=6 being the largest), and on the M1 Max every leading run is within 0.2%
on busy and 0.9% on wall.
The table uses medians for the wall change for that reason; the analyzer prints means, medians and every pair.

## What this does not show

- The cycled programs are two shapes in strict round-robin. Blocks with more than six distinct programs, other
  switch orders, and bigger per-program buffer sets are not measured.
- Only the DART-remap part of a program switch is measured. The S=128 block still has two programs per block, so the
  end-to-end figures stay #836's 1.52x (M1) and #837's 1.18x (M1 Max).
- Past six programs the link order matters (point 3), since programs that run back to back should share a link set. This
  receipt does not test any change to that; it is the hypothesis the numbers point at.
  **Update:** that hypothesis was tested afterwards (`receipts/2026-12-17-ane-resident-link-order-pin`) and failed on both
  chips: linking each program only to a contiguous block of at most six programs costs the same as not linking (within
  2.1 us), and 27 to 59 us more per call than `ane_resident_group`'s order. The cost of a switch follows how many programs' buffers it swaps,
  not whether the set changes, and `ane_resident_group`'s order is already the minimum under that measure. Point 3's
  counts and the fit above still describe the group's order correctly; they are not a general rule for other orders.

## Reproduce

```
bash scripts/build-scale.sh <tree with libane/, ane/ and scripts/ane-scale.c>
SRC=<tree> ROOT=<scratch dir> bash scripts/run-group-scale.sh
python3 scripts/analyze-scale.py <ROOT>/scale-*/runs.txt
```

The scripts were edited after the runs only to remove a lane name from their header comments; the binary that ran was
built from the version before that edit.

`run-group-scale.sh` stops on the first nonzero rc and writes its own `DONE` line into `runs.txt`; the analyzer exits 1 on
a digest mismatch, a nonzero rc, a missing `DONE` or a K with fewer than 8 runs. It was checked against a stub binary with a
planted digest mismatch and a planted nonzero rc before the hosts ran it. The two tickets ran from the guarded queue
(`holds-ane-lock`, so the guard held `/var/tmp/ane-run.lock` and the script does not lock). No kernel module was loaded or
changed and no host was rebooted.
