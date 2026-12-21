# M6 Dual-ANE efficiency against programs per engine, 2026-12-21

Measured on the M6 Mac mini, boot `35cbef7c`, kernel `7.3.0-m6-union+`, `ane_h18.ko` sha256
`95c5f3bd…`. The loaded module has no `callm` verb, so every arm here is plain serial calls.

## Result

Dual-engine scaling is near ideal at 4 programs per engine, collapses at 8, and partly recovers
toward 16. The collapse point is the same in all three runs on this boot.

| n (programs per engine) | median dual/single ratio | range | median dual wall | median single wall | overhead |
|---|---|---|---|---|---|
| 4 | 1.956 | 1.773–2.114 | 1296 µs | 2662 µs | 0.022 |
| 6 | 1.379 | 1.272–1.720 | 2926 µs | 4035 µs | 0.450 |
| 8 | 1.191 | 1.127–1.203 | 4685 µs | 5518 µs | 0.679 |
| 10 | 1.386 | 1.318–1.448 | 4849 µs | 6743 µs | 0.443 |
| 12 | 1.503 | 1.437–1.605 | 5466 µs | 8139 µs | 0.331 |
| 14 | 1.602 | 1.568–1.657 | 5916 µs | 9519 µs | 0.248 |
| 16 | 1.653 | 1.551–1.659 | 6663 µs | 10959 µs | 0.210 |

Overhead is `2/ratio − 1`: 0 means the two engines scaled ideally (dual wall = half the single
wall), 1 means the dual arm bought nothing. It is a transform of the measured ratio and assumes
nothing about how many calls an arm makes. The table is the 35-run sweep in
`data/nsweep-100219.tsv`; 33 runs measured, 2 failed (see Failures).

Agreement across three independent runs on this boot, median ratio:

| n | direct run | guarded run | this sweep |
|---|---|---|---|
| 4 | 1.971 | 1.957 | 1.956 |
| 8 | 1.194 | 1.186 | 1.191 |
| 16 | 1.640 | 1.668 | 1.653 |

`argmin_n=8` in all three.

## What ran

- `scripts/ane-n-sweep.sh ROOT 4 6 8 10 12 14 16`, 5 reps per point, sha6 `86f844`.
- Bench `tools/ane_wavefront_bench.py` sha6 `53d395` (staged copy), spec `spec32.json` sha6 `1c6f4e`
  (32 programs), engines 0 and 1, 6 pairs.
- Around every run: the kernel-log delta, a count of engine firmware event-address warnings, and
  RX 7600 busy percent before and after.
- 35 runs, 0 runs with a bad kernel line (oops, BUG, KASAN, "Unable to handle", panic, slab).
- Arm semantics, from the bench: engine 0 receives the first n programs of the spec and engine 1 the
  next n, so the spec must hold at least 2n programs. Per pair the dual arm runs n calls on each
  engine and the single arm runs 2n serial calls on engine 0, and the reported medians are taken
  over the 6 pairs.

## Predictions, scored

Pre-registered in the ticket label before the sweep ran.

| prediction | outcome |
|---|---|
| lowest median ratio falls at n=8 or within 6..10 | held (n=8) |
| n=4 median ratio at least 1.8 | held (1.956) |
| n=16 median ratio at least 1.5 | held (1.653) |
| every run rc 0 with zero bad kernel lines | **missed**: 2 of 35 runs returned rc 1 |

| falsifier | outcome |
|---|---|
| a median ratio at n=10, 12 or 14 at or above 1.9 | not fired (1.386, 1.503, 1.602) |
| n=8 median ratio at or above 1.5 | not fired (1.191) |
| n=16 median ratio below 1.45 | not fired (1.653) |
| any nonzero rc or any bad kernel line | **fired**: 2 runs |

The missed prediction and the fired falsifier are the same event.

## Failures

Two runs at n=8 (reps 3 and 4, consecutive) failed with
`OSError: [Errno 16] Device or resource busy: '/sys/kernel/debug/ane/resident'` while opening
engine 0's resident node. Their kernel-log deltas hold only ordinary surface-setup lines, so this
is not a driver fault. n=8 therefore has 3 measured reps, not 5.

An earlier direct run also failed at n=32, with `EBUSY` raised by a **write** in `ane_chain.py`
(line 561) while the single-engine arm retained 32 programs on one engine. Two things follow. The
dual arm at n=32 would need 64 programs in the spec and the spec holds 32, so that size is out of
range for this spec whatever the write error means. And the write `EBUSY` alone still does not
distinguish a residency limit from a transient busy condition, so my earlier "capacity limit"
description was too strong.

## What this closes and what it opens

Closes: the dual-engine efficiency profile across the usable range on this host, with the collapse
at n=8 reproduced in three independent runs.

Opens:

- Why n=8. The engines are healthy at every n: dividing the single-arm wall by the 2n programs that
  arm runs (the arm structure recorded in the earlier receipt) gives 333–345 µs per program at every
  n from 4 to 16. The loss is therefore in how the two arms overlap, and it is worst in the middle
  of the range rather than at the top.
- Whether the two n=8 open failures and the efficiency minimum share a cause. They coincide; I
  have no evidence they are related.
- Whether dispatching the same total work as several small batches beats one large batch. Per call
  (`dual_median / n`, the n calls each engine makes in one pair) the sweep gives 324.0 µs at n=4,
  487.7 at n=6, 585.6 at n=8, 484.9 at n=10, 455.5 at n=12, 422.6 at n=14 and 416.4 at n=16, so
  n=4 looks about 1.29× more efficient than n=16. That is a hypothesis, not a result: these are
  steady-state medians and exclude per-batch open, load and teardown, and a fair test also needs
  each batch to cover different programs rather than repeating the same four.

## Limits

- Not a regression test against the 2026-12-17 receipt that recorded dual 2.057× at n=16. This host
  runs `pmc_floor=1` (`/etc/modprobe.d/ane-union.conf`, with `hs_irq_en=0`, `max_resident=160`);
  that receipt ran at `pmc_floor=0`. The parameter is mode 444, so it cannot be changed at runtime
  and the comparison needs a boot.
- One boot, one module build.
- 5 reps per point, except n=8 with 3.
- The RX 7600 was 76–100% busy with an unrelated workload during most points. A quiet-GPU run on
  the previous boot gave the same n=16 band (1.477–1.565 against 1.551–1.659 here), so contention
  does not explain the profile.
- The staged bench predates the merged change that parallelizes engine teardown in
  `ChainRunner.run`, which is directly relevant to both the open failures and the batching
  question above.
- The engine firmware event-address warnings seen in an earlier sweep on this boot did not recur in
  any of these 35 runs, so they are intermittent rather than tied to n.

## Files

- `data/nsweep-100219.tsv` — the 35-run sweep, 10 columns.
- `data/guarded-051036.tsv`, `data/direct-050731.tsv` — the two earlier runs, 9 columns (no
  firmware-warning column).
- `scripts/ane-n-sweep.sh` — the sweep runner, as staged and run.
- `scripts/analyze-sweep.py` — per-n medians, overhead, failure and warning totals, collapse point.
- `tests/test_analyze_sweep.py` at the repository root — 8 tests; 9 mutants of the analyzer, all
  killed against a green baseline.

Raw per-run logs and JSON stayed on the host; only the summaries are committed here.
