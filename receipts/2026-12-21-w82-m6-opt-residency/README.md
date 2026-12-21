# M6 plan-aware residency (`eviction: "opt"`): the mechanism works, the serial wall is conserved

Question: an engine's resident table caps at 16 handles and a `free` ioctl costs ~25 ms of kernel
time (measured here, med 24.997 ms, n=6). A chain spec knows its own step order, so the runner can
pick a better eviction victim than LRU and can submit a program's FREE right after its last use -
off the next retain's path - because the free overlaps concurrent calls on the same engine (0 of 12
calls inflated during a 26 ms free). Does a plan-aware policy beat LRU on real churn specs?

Answer: the mechanism works and the digests stay identical, but on strictly serial chains the wall
is conserved, not saved. `eviction: "opt"` ships **opt-in**; `eviction: "lru"` stays the default.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE via /dev/accel/accel0 + accel1 sessions) |
| kernel | 7.3.0-m6-union+ |
| boot | 8a74c7bf-1da2-4460-9d2d-f90480833484 |
| `ane_h18` module | build-id 179644ff1bdc2629b2743605cc48fdd60ed7ee8b (readelf note, `/lib/modules/7.3.0-m6-union+/updates/ane_h18.ko`) |
| fixture | programs from `receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json` (16 IOVA classes x 2 twins); embedded calls (no host surfaces) |
| harness | `data/w82-churn-abba.py` (linear 32-program churn on one engine), `data/w82-tail-abba.py` (18 programs, round 2 reuses the first 16); interleaved A-B-B-A legs; all runs under `flock /var/tmp/ane-run.lock` |

## Measured driver facts behind the design

- Per-call cost decomposes to ~255 us driver latency + ~21-43 us host overhead; the python share is
  ~3.6 us - the call path is kernel-bound (matches the jw16 falsification receipt).
- `free()` costs ~25 ms - about 80x a call - and **serializes per engine in-kernel**: three parallel
  frees on one engine take 74.9 ms vs 74.8 ms serial.
- A free does **not** inflate concurrent calls on the same engine (0/12 calls slowed during a 26 ms
  free), so issuing frees ahead of need is free slack - if the plan has any.
- Retain refuses `EBUSY` on **any** resident IOVA-range overlap (kernel-side rule:
  `ane_h18_main.c` `ane_h18_hs_alloc_at` checks `iommu_iova_to_phys` per 16 KiB page of the fixed
  alias range). The runner's `(bufs, text, kern)` class tuple is exact for emitter-layout specs but
  under-approximates hand-built layouts: a synthetic spec that overrode `bufs` only left twin pairs
  sharing text/kern and EBUSY'd at step 20. The legs below are valid only because their step order
  frees each twin before its aliased twin retains.

## The legs

Linear churn - 32 distinct-class steps on one engine, no reuse:

| arm | wall med (n=2) | retained | evicted | prefreed | calls |
|---|---|---|---|---|---|
| lru | 0.854 s | 32 | 16 | 0 | 32 |
| opt | 0.900 s | 32 | 0 | 31 | 32 |

Digests identical. `opt` converts all 16 on-path evictions into ahead-of-time frees and pays a
~5 % bookkeeping tax - on a strictly serial chain there is no slack for the frees to hide in, so
the serialized 25 ms x N free time is conserved either way.

Tail-reuse - 18 programs, round 2 reuses p0..p15 (LRU's worst shape: it evicts exactly what round
2 reloads):

| arm | wall med (n=2) | retained | evicted | prefreed | calls |
|---|---|---|---|---|---|
| lru | 0.544 s | 20 | 4 | 0 | 34 |
| opt | 0.542 s | 20 | 2 | 17 | 34 |

Digests identical. Belady's victim choice halves the evictions (it frees the farthest-next-use
resident, not the oldest) and prefrees hide the rest - but the walls match: freeing ahead moves the
25 ms, it does not remove it.

## What this is and is not

- `eviction: "opt"` reads the spec's step order once at `run()` start (pool steps count as used on
  every engine), submits a program's FREE on a worker after its last planned use, keeps tombstone
  slot entries until the free lands, and drains lazily: a retain waits only tombstones that collide
  with the incoming class (or are the name itself), then oldest-first until the table fits the cap.
  A failed free halts the engine exactly like an on-path eviction failure.
- The Belady victim (`farthest next use` at an overflow) is strictly no-worse than LRU in miss
  count on any reuse plan; dict order keeps the LRU tiebreak.
- Where it pays: plans with slack - producer waits on cross-engine chains, hit streaks under cap
  pressure - absorb the 25 ms frees where `lru` pays them on-path on the next miss.
- Where it does not pay: strictly serial chains past the cap. Frees serialize per engine in-kernel,
  so total free time is conserved and `opt` adds ~5 % bookkeeping on the measured 32-program churn.
  That is why the default is `lru`.
- Scope limit: the win needs distinct programs past the 16-slot cap. Cyclic churn past the cap is
  impossible on this ABI anyway - a >16-class spec aliases IOVA windows and EBUSYs (see the EBUSY
  rule above), so `opt`'s reachable advantage is reuse-order quality, not cyclic working sets.

## Tests

`tests/test_ane_chain.py`: Belady picks the farthest-next-use victim; prefrees reclaim slots so a
past-cap linear spec sees `evicted == 0`; a failed ahead-of-time free halts the engine; the three
LRU-specific tests pin `eviction: "lru"` explicitly. 56/56 pass at the PR head; the rest of the
suite's numpy-dependent files do not collect in this venv (pre-existing, unchanged).
