# M1 and M1 Max ANE: what a list submit could save, and what the one batch ioctl does

2026-12-18. Base M1 (13-inch, `apple,t8103`, stock in-tree `ane` driver) and M1 Max (16-inch, `apple,t6001`; the loaded driver was the repo's own `ane/src` build, see the correction below), Linux 7.3. One boot each.

## Correction (2026-12-18, after merge): which driver the M1 Max numbers came from

I did not record the loaded module's identity during the M1 Max runs, and it was not the stock in-tree `ane.ko`. `data/m1-max/module-provenance.txt` has the evidence. The kernel log shows the ANE driver loading at 14:34:42 UTC (boot, stock), 14:35:50, **16:25:02** and 17:03:51; the M1 Max runs here were between 16:40 and 16:54 UTC, so the module in force was the 16:25:02 load. That load matches `/tmp/ane-repo.ko` by file time: the repo's own `ane/src` build (parameters `dvfs_level`, `tm_timeout_ms`, `allow_unqualified`), loaded by another session for #870. Supporting it: the patched in-tree build logs "performance controller not running" at its first power-up after each of its loads, and no such line follows the 16:25:02 load although these runs powered the engine; and #870's own receipt measures about 40 us per serial `add` call on the repo driver, which is what the M1 Max rows here show. This is inference from times, file dates, parameter lists and the log. A read of the loaded module during the runs (its parameter list or `srcversion`) would have settled it, and the run scripts did not take one.

What it changes:

- The stock in-tree driver has no list submit (the base M1's refused the batch ioctl). The M1 Max rows are the repo driver's: its batch ioctl is real, its fenced exec is accepted, and its host cost per call is 13.6 us. They are not measurements of the stock in-tree driver on the M1 Max, which this receipt never ran.
- The same-program result stands for the driver that was loaded (2.4 to 4.7% against a bound of 30%). #870 measured the distinct-program case this receipt did not: on a two-program chain a batch saved 54% against a patched in-tree build and about 3% against the repo driver, which fits the repo driver's persistent-iova model leaving little for a batch to remove.
- The chip comparison mixes two drivers (base M1: stock in-tree; M1 Max: the repo driver), so the 8.0 against 13.6 us host cost may reflect the driver and not only the chip.
- Clock level: the repo driver asks for level 5 by default. The device busy per job on the M1 Max here is 1.7 to 2.3 times the base M1's for the same program, where the repo's ladder predicts about 2 times less busy time at level 5 than at level 0 (the Parakeet encoder: 438.75 to 199.04 ms). That suggests the clock was not raised, but `perf_state` was not read, so it is not established.

From now on the run scripts record the loaded module's parameter list and size.

## Result

#866 added a list submit (`DRM_IOCTL_ANE_EXEC_LIST`) to the M2 Max driver and saved 24% at n=8. The stock in-tree M1-family driver has no list submit (the repo's own driver adds one, #870, merged the same hour). This receipt bounds what one could save and tests the batch ioctl that was loaded; on the M1 Max that was the repo's driver (see the correction above). **A same-program batch saves 0 to 1% on the base M1 and 2.4 to 4.7% on the M1 Max, against an upper bound of 30%. The lever is closed for same-program batching; the host cost moves into the driver path instead of leaving it.**

### 1. The bound: host share of a repeated one-program loop

`add` and `matvec` H13 fixtures, 5000 calls per run, 3 runs per visit, 4 visits in alternating order (12 runs per fixture), pinned to the first CPU of the fastest cluster. Wall is the loop time over calls; busy is the driver's `busy_ns` delta over its `jobs` delta, and `jobs` equalled the call count in every run. Medians over runs.

| chip | fixture | wall us/call | device busy us/call | host us | host share (run range) | ceiling at n=8 |
|---|---|---|---|---|---|---|
| base M1 | add | 22.9 | 14.9 | 8.0 | 35.0% (34.7-35.5) | 30.6% |
| base M1 | matvec | 34.4 | 26.9 | 7.6 | 22.0% (21.8-23.2) | 19.3% |
| M1 Max | add | 39.4 | 25.7 | 13.6 | 34.9% (33.8-35.2) | 30.5% |
| M1 Max | matvec | 76.9 | 63.0 | 13.7 | 17.9% (16.7-18.2) | 15.7% |

The host cost is flat per call (8.0 us base M1, 13.6 us M1 Max) whatever the program, so the share falls as the program gets longer. The ceiling is (n-1)/n of the share, an upper bound that assumes the whole host cost is removable.

### 2. The test: `ane-run --batch K` against serial exec

`add` fixture, K in 2, 4, 8, 16. Per K: S B B S S B B S S B B S, 4000 calls per run, pinned as above, the same deterministic inputs every run, `--check add` on every run (all 256 checked positions bit-exact against the add reference, padding zero), and every output file byte-identical across arms, K and chips (one sha256, `3d5bcd739cffa405`, over all 120 runs: the 96 in this table and the 24 of round 1, every one with its `--check` PASS line and rc 0). Each batched run is compared with the mean of its two neighbouring serial runs. Positive is faster.

| chip | K | wall us/call serial → batched | saving (median, 6 pairs) | faster in | driver took the batch ioctl | busy us/call serial → batched | host share serial → batched |
|---|---|---|---|---|---|---|---|
| M1 Max | 2 | 39.7 → 38.7 | +2.59% | 6 of 6 | 6 of 6 | 26.0 → 38.0 | 34.5% → 1.7% |
| M1 Max | 4 | 39.2 → 37.9 | +2.61% | 6 of 6 | 6 of 6 | 25.5 → 37.5 | 34.9% → 1.2% |
| M1 Max | 8 | 39.0 → 37.6 | +2.37% | 6 of 6 | 6 of 6 | 25.5 → 37.3 | 34.5% → 1.0% |
| M1 Max | 16 | 38.9 → 37.6 | +4.71% | 6 of 6 | 6 of 6 | 25.5 → 37.3 | 34.3% → 0.9% |
| base M1 | 2 | 22.2 → 22.6 | -0.62% | 3 of 6 | 0 of 6 (fell back) | 14.6 → 14.7 | 34.6% → 35.3% |
| base M1 | 4 | 21.6 → 21.8 | -0.46% | 2 of 6 | 0 of 6 (fell back) | 14.2 → 14.2 | 34.5% → 34.8% |
| base M1 | 8 | 22.4 → 22.4 | -0.22% | 1 of 6 | 0 of 6 (fell back) | 14.6 → 14.5 | 34.6% → 35.0% |
| base M1 | 16 | 22.0 → 21.7 | +0.91% | 5 of 6 | 0 of 6 (fell back) | 14.4 → 14.2 | 34.6% → 34.6% |

What the driver did, from the `jobs` counter (one job per submit) and from `strace -e ioctl` of a 16-call run of each arm:

- **M1 Max** (the repo's driver, see the correction): a batched run counted calls/K jobs, and the strace shows the 12 setup ioctls plus one batch ioctl per K calls (20, 16, 14, 13 ioctls for K = 2, 4, 8, 16, against 28 for 16 serial calls). The batch is real and cheap to submit.
- **Base M1**: a batched run counted one job per call, and the strace shows the serial run's 28 ioctls plus one extra per batch (36, 32, 30, 29). The driver refuses the batch ioctl once per batch and libane then submits the K calls singly; `ane_exec_batch` returns 0 either way. A 0 from `ane_exec_batch` therefore does not show the driver batches.

**Why the M1 Max saves so little (inference).** In a batched run the wall per call (37.6 us at K=8) is almost the driver's busy per call (37.3 us), while serial busy is 25.5 us. The 13.5 us of host cost per call that a batch removes from the host side reappears as about 11.8 us more time per call inside the driver's busy window. The counter may cover the gaps between the calls of a batch, so it is not necessarily device-active time; this receipt does not look inside the driver, so the cause (per-call setup in the batch path, for example) is not identified.

The driver loaded on the M1 Max (the repo's, see the correction) also accepted a fenced exec (`ane_exec_sync` with `ANE_SUBMIT_SYNC_OUT_FENCE` returned 0) where the base M1 refused it (`EINVAL`). That is only the return value of one call; no overlap of host work with the device was tried.

## Predictions, scored as filed

Each row was written into its queue ticket before the run.

| round | prediction | result | |
|---|---|---|---|
| 1 | base M1 host share 15-25% (wall 40-50 us, busy 32-42 us per job) | add 35.0%, matvec 22.0%; wall 22.9 / 34.4 us, busy 14.9 / 26.9 us | share held for matvec only; wall and busy missed |
| 1 | M1 Max host share 12-25% | add 34.9%, matvec 17.9% | held for matvec only |
| 1 | list-submit ceiling at n=8 at most 22% | add 30.6% / 30.5%, matvec 19.3% / 15.7% | held for matvec only |
| 1 | both drivers answer batched exec with ENOSYS and fenced exec with EINVAL | batched returned 0 on both (fallback on the M1, real on the M1 Max); fenced EINVAL on the M1, 0 on the M1 Max | missed |
| 1 | falsifier: host share above 30% on either chip, or a driver that accepts batched or fenced submit | both fired | fired |
| 2 | M1 Max: saving grows with K, stays under 6% at K=16, batched host share under 5% | 2.59, 2.61, 2.37, 4.71%; batched host share 0.9-1.7% | under 6% and under 5% held; "grows with K" missed (flat to K=8, a step at 16) |
| 2 | base M1: every K falls back and stays within 3% of serial | fell back 6 of 6 at every K; medians -0.62 to +0.91% | held |
| 2 | falsifier: M1 Max saving of 10% or more at any K | largest 4.71% | not fired |

The round 1 batch row's analysis assumed one driver job per call and refused the M1 Max batched runs (jobs delta 500 for 4000 calls). That was a design error in the analysis, and it is what revealed the batch was real. The tool now reads the jobs delta as calls/K (took the batch ioctl) or calls (fell back) and refuses anything else. The round 1 numbers are in `data/*/round1-numbers.txt`, read from the raw files: M1 Max serial 39.2 us/call against batched 38.1 (2.8%), jobs 4000 against 500 per run.

## Limits

- Two tiny fixtures (`add`, `matvec`) for the host share and `add` only for the batch test. Real consumers run programs of hundreds of microseconds, so their host share is lower; the S=128 Qwen4 block was 82% (base M1) and 95% (M1 Max) device-bound in receipt 2026-12-17-ane-block-host-headroom, which was not re-measured here. That is an inference for them, not a result.
- The one existing batch ioctl posts the same program K times. A list submit for distinct programs, which is what #866 is, was not tested and would need a driver change. The result says a batch at this driver layer does not pay on the M1 Max; it does not prove a distinct-program list submit would not.
- The cause of the M1 Max batch cost is not identified (see above).
- The M1 Max runs on the `performance` governor and the base M1 on `schedutil` (`data/*/hostshare/cpufreq-before.txt`); the 8.0 against 13.6 us host cost is not explained by this receipt.
- On the M1 Max the pin chose CPU 6; the two fastest clusters tie at 3228 MHz and the script takes the first of the sort.
- The base M1 K=16 pairs +14.40% and +14.00% share the first serial run, which took 28.5 us per call against 21.6 to 22.3 for the other serial runs (a cold first run, inferred, not isolated). They do not move the median.
- One boot per chip, 4000 calls per run, 12 runs per fixture and 12 per K. K above 16 and other program sizes were not tried.

## Defects found on the way

- The first M1 Max host-share row failed in 0 s: the probe refused to run because the guard had not exported `ANE_LOCK_HELD_FD`. The guard does not always export it, and `ane-run` and `ane-session` then take the lock themselves. The probe now does the same (`data/m1-max/hostshare-attempt1`, kept as the failure record).
- The guard marked both host-share rows failed although both completed with data: `klog_delta bad` and `delta` printed one blank line when there was nothing to report, and the run script counted lines. The exit code was right. The tool is fixed in this PR (2 tests, failing first). The two host-share runs used the pre-fix tool (`dac7f9fc`), which is why their `summary.txt` ends `bad_lines=1`; the base M1's delta was that blank line only, and the M1 Max's was one firewall line, removed (below). The batch rounds used the fixed tool and report `klog_bad_rc=0`.

## Reproduce

```
python3 receipts/2026-12-18-m1-dispatch-ceiling/scripts/check-regen.py   # every analysis line against the host's summary
python3 tools/ane_hostshare.py --summarize receipts/2026-12-18-m1-dispatch-ceiling/data/m1-max/hostshare/runs.txt
python3 tools/ane_batch_ab.py receipts/2026-12-18-m1-dispatch-ceiling/data/m1-max/batch-round2/k8
python3 -m pytest tests/test_ane_hostshare.py tests/test_ane_hostshare_probe.py tests/test_ane_batch_ab.py tests/test_klog_delta.py
```

On a host: build libane (`make -C libane libane`), compile the probe (`gcc -I libane -I ane/src/uapi/drm -I /usr/include/libdrm -O2 -std=gnu99 -o hostshare-probe scripts/hostshare-probe.c libane/libane.a -lm`) and `ane-run` (`gcc -I libane -I ane/src/uapi/drm -I tools -I /usr/include/libdrm -O2 -std=gnu99 -o ane-run tools/ane-run.c libane/libane.a -lm -lpthread`), then run `scripts/run-hostshare.sh` and `scripts/run-batch-ab.sh` inside a guarded ANE row. Hashes that ran: probe `f8fa02c2`, `ane-run` `bf7c3e8d`, `run-hostshare.sh` `3957b5e4`, `run-batch-ab.sh` `72306376`, `ane_batch_ab.py` `0b828a0e`, `ane_hostshare.py` `c38b924c`.

## Files

- `data/base-m1/`, `data/m1-max/`: `hostshare/` (runs, summary, cpufreq before and after, kernel-log delta), `batch-round1/` (K=8, old analysis), `batch-round2/` (`k2` to `k16`: runs.txt, run-N.txt, strace of both arms; summary), `round1-numbers.txt`; `m1-max/hostshare-attempt1/`.
- `scripts/`: the probe, the two run scripts, `check-regen.py`, `round1-numbers.py`.
- Input and output binaries are not kept: the inputs are regenerated by `run-batch-ab.sh` and each run's output sha256 is in its `runs.txt`.
- One firewall (UFW) kernel-log line was removed from `data/m1-max/hostshare/klog-delta.txt` because it names LAN addresses, and the host name was replaced by `m1max` in `data/m1-max/batch-round2/klog-delta.txt` (a version mismatch message from another process's `nvidia-smi`, and a memory-log line; none is an ANE line).
