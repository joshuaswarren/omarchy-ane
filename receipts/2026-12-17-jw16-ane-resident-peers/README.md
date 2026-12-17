# The program-switch remap on a 16-inch M1 Max (T6001) and the exact-head re-run on the 13-inch M1 for the final #836 code

Follow-up to the receipt `2026-12-17-jwm1-ane-resident-peers` (omarchy-ane#836, `ane_resident_link`). Receipts only, no
code. Scripts are the ones committed with #836 (`wide-abba.sh`, `run-switch-cost.sh`, `analyze-wide.py`), run
by the idle-guard from committed copies.

Hosts: jw16-linux, 16-inch M1 Max (T6001, ABI 1), `accel0`, kernel 7.3.0-6-2-egpu-ARCH, boot 183f8cee; and jwm1-linux,
13-inch M1 (T8103), kernel 7.3.0-6-1-ARCH, boot 11a39461.

## jw16: the same mechanism, a smaller win

Program-switch cost, wall per call minus the driver's `busy_ns/jobs` over the same loop, three interleaved rounds of
2000 calls, microseconds (`data/jw16-switch`; the tree was built at libane `c8726810`, and its `HEAD` file reads
`38e7ccd1`, the branch tip then, which differs only by receipt files):

| pair | repeat one program | alternate (2 fds) | alternate (1 fd) | raw-ioctl keep-resident | libane `ane_resident_group` |
|---|---|---|---|---|---|
| matvec + add (about 60 us of device work) | 13.5 | 78.3 | 78.5 | 13.4 | 13.2 |
| gate16 + gu64 (about 600 us) | 13.3 | 98.0 | 94.9 | 14.1 | 13.4 |

Output digests are identical between alternate, 1-fd, keep-resident and libane-resident in every row of both pairs.
On the base M1 the same table reads 8.6 / 59 / 59.8 / 9.1 / 9.1 and 9.1 / 87.6 / 86.8 / 9.8 / 10.3, so the remap is
about 80-100 us on the M1 Max against 60-90 us on the M1 and the repeat floor is about 13 us against 9 us.
The ~64 us/submit that #820 left unexplained on this chip is the same order as the alternating tax measured here.

S=128 Qwen4 MLP block, in-process pipelined arm, 12 interleaved runs `O R R O O R R O R O O R`, 400 rounds
(`data/jw16-wide`):

| arm | mean block time per run (ms) | average |
|---|---|---|
| O (`QWEN4_ANE_RESIDENT=0`) | 1.032 1.028 1.048 1.021 1.011 1.035 | 1.029 |
| R (`=1`) | 0.874 0.866 0.868 0.868 0.868 0.871 | 0.869 |

R is 0.845x the time of O (15.5% less, 1.18x), the arms do not overlap (slowest R 0.874 ms, fastest O 1.011 ms), all 12
`y` digests are identical, and device busy per job is equal (412.9 vs 411.5 us).

The win is smaller than on the base M1 (34%) because the M1 Max spends about 413 us of device time per job against
137 us, so the roughly 90 us remap is a smaller share of each block. The filed prediction was 15-45% less; 15.5% sits at
its lower edge, so the prediction was right only barely. The falsifiers (under 10%, a digest mismatch, busy per job
differing by more than 5%, nonzero rc) did not occur.

## jwm1: the final #836 code

#836 changed after its first measurement: review found that the first version retried a refused submit (the retry could
run a job twice, and a transient `-EINVAL` silently dropped the links). The final head is `78b49d86` (no retry, a
borrowed peer output named once, one free-slot predicate). The wide ABBA was re-run on jwm1 at that exact head
(`data/jwm1-wide-78b49d86`):

| arm | mean block time per run (ms) | average |
|---|---|---|
| O | 0.524 0.489 0.498 0.540 0.492 0.548 | 0.515 |
| R | 0.319 0.353 0.337 0.323 0.337 0.370 | 0.340 |

R is 0.660x (34.0% less, 1.52x), no overlap, 12/12 digests identical, busy per job 136.8 vs 137.8 us. The first
measurement at `c8726810` was 0.514 -> 0.337 ms (34.4%), so the fix cost nothing visible.

## Limits

- jw16 was run at `c8726810`, not at the final `78b49d86`; the difference is the removed retry and the borrow dedupe,
  neither of which runs in this loop (no stale handle, no borrow). I re-ran only jwm1 at the final head.
- Both chips are ABI 1. Neither the M2 family (ABI 2) nor M3 and later (ABI 3) has this path.
- The benchmark repeats one gu/down pair, so a loop through many distinct buffer sets still pays the remap.
- Not measured: aurora-silicon/linux#5904 (kernel-side batching). Benchmarking a kernel-side residency change needs a
  patched `ane.ko` loaded on a host that may be reloaded; I have not done that.
