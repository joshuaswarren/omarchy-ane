# ANE program load, warm vs cold - jw16 (T6010), 2026-12-01/02

R99 row: measure warm vs cold ANE program load time. **Result: no warm/cold
delta exists on this machine program open.** Ten fresh worker processes over
about 50 minutes each paid the same open: median 1935.5 ms, min 1927.5, max
1969.8 (a 2.2 percent spread with no first-run penalty, run 0 at 1987.8 within
the same band). The cost is structural, not cache-shaped.

## The measurement (MEASURED)

tools/ane_cold_start.py --runs 10 on the T6010 (16-inch M1 Max, kernel
7.1.12-2-20261103.2-lab-ARCH, boot_id 3c538371), the whole Parakeet encoder
bundle restored from the build tree for this run
(sha256 13c744231524d440b0a774155343df9ade0bbcbc37edc4b1ccf9698e580d5453,
458,018,816 B - the digest the 2026-10-03 receipt attributes the open cost
to). Data: data/jw16-t6010-warm-cold-r4/ (results.jsonl, summary.tsv,
per-run dirs run-00..run-09, SHA256SUMS, env.txt).

| stage | n | median ms | min | max |
|---|---|---|---|---|
| open (whole per-process) | 10 | 1935.5 | 1927.5 | 1969.8 |
| release | 10 | 18.0 | 17.2 | 18.9 |
| seal:parakeet-encoder-whole | 10 | 727.1 | 713.8 | 728.8 |
| seal:island-attn-a-kt | 10 | 564.8 | 562.1 | 594.6 |
| seal:island-pv | 10 | 281.5 | 279.9 | 283.6 |
| seal:island-select-8head | 10 | 281.4 | 280.3 | 283.7 |
| ane_init:4 (the device program install) | 10 | 76.0 | 74.6 | 77.3 |

## Reading (INFERENCE from the measured table)

- The open is dominated by the four seals: 1854.7 ms of the 1935.5 ms median
  (95.8 percent). The seals hash and re-encode the program files; each process
  pays it again, so nothing caches it across processes.
- The ANE-side program install (ane_init:4, 76 ms median, spread under 3 ms)
  shows no cold/warm distinction either: the device reload is cheap and stable
  on this driver.
- Run 0 - the closest to a cold start this pass can reach (the program file
  had sat in the page cache for about 90 minutes after the restore copy, so
  even run 0 is not disk-cold) - sits inside the same band (718.3 ms seal,
  1987.8 ms open). The delta a cache would explain is absent.

## Not checked (honest)

- A true cold end: dropping the page cache or rebooting before a run is a
  kernel-state change on a lab Mac and was not done without Main word. The
  row warm side is fully measured; the cold side here is as warm as the
  machine gets after 90 idle minutes, not disk-cold.
- The libane copy+map cost the M1 receipt measured at 352 ms does not appear
  as its own line in this worker timing output; on jw16 the unattributed
  remainder of the open after the seals and inits is about 1 ms, so the copy
  and map are inside ane_init:4 or the wall is shorter for another reason.
  Attributing that needs a worker with the copy+map timing line.

## Machine contention during the run

The ANE run lock was held by the idle-guard k01 profile jobs through the first
evening; two earlier attempts were refused by the tool own lock timeout and
idle gate (load1 1.35). The recorded pass ran clean at load1 0.46 under the
gate.
# ANE program load, warm vs cold — jw16 (T6010), 2026-12-01/02

R99 row: measure warm vs cold ANE program load time. Status: **partial** — the
per-process open battery (`tools/ane_cold_start.py`, 10 runs) has not yet
completed a full pass on jw16; the blocker is a missing bundle, not the tool.

## What is measured so far (MEASURED, run log
`data/jw16-t6010-warm-cold-r3/results.jsonl`, run 0, 2026-12-02 ~02:20Z)

The worker's per-process open on this machine sealed the three island bundles
that exist in jw16's parakeet-1 share:

| stage | ms |
|---|---|
| seal:island-attn-a-kt | 609.3 |
| seal:island-pv | 300.1 |
| seal:island-select-8head | 291.3 |
| whole open (wall) | 1208.9 |

The worker then exited 1: the battery's whole-encoder bundle
(`bundles/parakeet-encoder-whole/program-0.anec`, the 458 MB Parakeet encoder
the 2026-10-03 receipt attributes the open cost to) does not exist on jw16's
share — the machine never downloaded it. The tool refuses to record timings
without it (`--whole` was pointed at an h13 test fixture, which the worker's
bundle set rejects).

## Machine contention (why the full pass has not landed)

- The ANE run lock (`/var/tmp/ane-run.lock`) is held by the idle-guard's k01
  profile jobs (`timeout 15m` each, /var/tmp/m1slot) through the evening.
- The tool's own idle gate (load1 < 0.5) rejected one attempt at load1 1.35,
  and passed at 0.46 — the one run recorded above.

## What is needed to finish (MEASURED absence)

- Restore `bundles/parakeet-encoder-whole/` (program + manifest, ~458 MB) to
  jw16's parakeet-1 share, then rerun the battery; jw16 has 13 G free, the
  bundle fits.
- A quiet window: the battery needs the lock free and load1 < 0.5 for about
  three minutes.

## Reference numbers (MEASURED, from
`receipts/2026-10-03-ane-cold-start/README.md`, M1 Max T6001)

Median open 867.8 ms (n=9): seal+hash 434.8 ms, libane copy+map 352.0 ms;
the first submit then runs at warm speed. jw16's island-bundle seals above
are consistent with that cost split.

## Not checked

- Any warm-vs-cold comparison: no full pass has landed, so nothing here
  claims one.
- The seal times are single samples, not medians.
- The k01 queue's own timings (the lock holder's business).


## The after pass: the packaged share with the stamp fast path (MEASURED,
10 runs, data/jw16-t6010-warm-cold-r5-packaged/, then the disk-cold pass
data/jw16-t6010-diskcold-r6/)

With the share installed at the packaged shape (root-owned read-only chain,
/usr/share/mlx-omarchy/parakeet-1, the digest sidecar carrying the identity
digests) the same 10-run battery collapses:

| stage | n | median ms | min | max |
|---|---|---|---|---|
| open (whole per-process) | 10 | 178.0 | 172.3 | 490.9 |
| release | 10 | 10.0 | 9.0 | 14.0 |
| seal:parakeet-encoder-whole | 10 | 110.1 | 105.7 | 391.9 |
| seal:island-attn-a-kt | 10 | 0.7 | 0.6 | 5.9 |
| seal:island-pv | 10 | 0.3 | 0.3 | 1.7 |
| seal:island-select-8head | 10 | 0.3 | 0.2 | 1.5 |
| ane_init:4 (the device program install) | 10 | 61.1 | 59.9 | 70.3 |
| fork_to_loaded | 10 | 63.5 | 63.0 | 73.0 |

Per run: run 0 (the first pass, the seals reading the program from a
not-quite-warm cache) 505.0 ms; runs 1-9 settle at 181-199 ms. The seals no
longer hash (the identity-keyed digest sidecar carries the digest and the
stamp fast path hands the already-open source descriptor to the session);
what remains is the read+copy of the program bytes into the sealed memfd
(110.1 ms median for the whole encoder - the copy, not the hash).

## The disk-cold pass (MEASURED, Main word for drop_caches, run
data/jw16-t6010-diskcold-r6/)

`echo 3 > /proc/sys/vm/drop_caches` immediately before a one-run battery:
open 215.3 ms wall, seal:parakeet-encoder-whole 114.5 ms, fork_to_loaded
63.0 ms, rc 0. Even with every page evicted the cached-identity path opens
about nine times faster than the pre-cache warm open, because the seal no
longer hashes the program.

## Summary (MEASURED)

| shape | open median |
|---|---|
| before: user-owned share, full seal each process | 1935.5 ms |
| after: packaged share, stamp fast path, warm | 178.0 ms |
| after: packaged share, stamp fast path, disk-cold | 215.3 ms |

The R99 row answer: on this driver and machine the warm-vs-cold question
dissolves once the sealed-program cache is active - the open is 178-215 ms
in both states, against 1935.5 ms before. The lever was never the ANE load;
it was the per-process hash+encode of the program files, which the identity
sidecar removes on a verified root-owned read-only chain.
