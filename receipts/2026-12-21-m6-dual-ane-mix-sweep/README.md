# M6 Dual-ANE batch size with the program mix held constant, 2026-12-21

Measured on the M6 Mac mini, boot `8a74c7bf`, kernel `7.3.0-m6-union+`, `ane_h18.ko` sha256
`95c5f3bd…`, module parameter `pmc_floor=1`. The loaded module has no `callm` verb, so every arm
here is plain serial calls. Bench `tools/ane_wavefront_bench.py` sha6 `53d395` (staged copy), spec
`spec32.json` sha6 `1c6f4e` (32 programs), engines 0 and 1, 6 pairs.

Two rows ran on this boot, 70 invocations in all, every one rc 0 with zero bad kernel lines, zero
engine firmware event-address warnings and zero held-engine lines.

## Result

Batch size does not change Dual-ANE efficiency on this boot. Programs per engine, program mix and
program-to-engine mapping are held constant across three levels, each covering all 32 programs
exactly once with 16 calls per engine, so a level's summed dual medians estimate the same work.

| level | specs | summed dual median (median of 5 reps) | per call | range across reps |
|---|---|---|---|---|
| n=4 | 4 specs of 8 programs | 5116 µs | 319.8 µs | 4996–5170 µs |
| n=8 | 2 specs of 16 programs | 5082 µs | 317.6 µs | 5053–5127 µs |
| n=16 | 1 spec of 32 programs | 5014 µs | 313.4 µs | 4973–5163 µs |

`n16/n4 = 0.980` and `n16/n8 = 0.987`: the three levels sit within 2%, inside the rep-to-rep range.

Program mix does not matter at n=4 on this boot. The four disjoint 8-program specs have median dual
walls of 1266, 1283, 1287 and 1277 µs, a spread of 1.017, and no spec's max/min across its five reps
exceeds 1.106. Position does not matter either: the sweep rotates the spec order by one position per
rep, and every position's normalised median is 1.000.

The n=16 dual/single ratio is 2.095–2.180 (dual 4973–5163 µs, single 10705–10844 µs), which
reproduces the 2026-12-17 baseline for this configuration (2.057, dual 5193 µs).

### The earlier receipt's design, re-run on this boot

The design of `receipts/2026-12-21-m6-dual-ane-n-sweep` (default n list 4 6 8 10 12 14 16, 5 reps,
nested program prefixes, same script sha6 `86f844`) was re-run unchanged. 35 runs, all measured.

| n | median ratio | range | median dual wall | median single wall | overhead |
|---|---|---|---|---|---|
| 4 | 2.054 | 1.854–2.097 | 1282 µs | 2633 µs | −0.026 |
| 6 | 2.115 | 2.065–2.166 | 1924 µs | 4109 µs | −0.054 |
| 8 | 2.113 | 2.057–2.189 | 2547 µs | 5407 µs | −0.053 |
| 10 | 2.140 | 2.100–2.216 | 3132 µs | 6772 µs | −0.065 |
| 12 | 2.172 | 1.942–2.212 | 3786 µs | 8222 µs | −0.079 |
| 14 | 2.111 | 2.034–2.152 | 4405 µs | 9328 µs | −0.053 |
| 16 | 2.181 | 2.116–2.227 | 4969 µs | 10839 µs | −0.083 |

`argmin_n=4`. Per-call cost (`dual/n`) is 310.6–320.7 µs at every n. The curve is flat within 6%.

### The two boots side by side

Same analyzer, same design, same module, bench, spec, script and `pmc_floor`. The single arm is
the same on both boots; the dual arm is not.

| n | ratio (boot `35cbef7c`) | ratio (boot `8a74c7bf`) | dual µs (`35cbef7c`) | dual µs (`8a74c7bf`) | single µs (`35cbef7c`) | single µs (`8a74c7bf`) |
|---|---|---|---|---|---|---|
| 4 | 1.956 | 2.054 | 1296 | 1282 | 2662 | 2633 |
| 6 | 1.379 | 2.115 | 2926 | 1924 | 4035 | 4109 |
| 8 | 1.191 | 2.113 | 4685 | 2547 | 5518 | 5407 |
| 10 | 1.386 | 2.140 | 4849 | 3132 | 6743 | 6772 |
| 12 | 1.503 | 2.172 | 5466 | 3786 | 8139 | 8222 |
| 14 | 1.602 | 2.111 | 5916 | 4405 | 9519 | 9328 |
| 16 | 1.653 | 2.181 | 6663 | 4969 | 10959 | 10839 |

The single arm differs by at most 2.1% at any n. The dual arm on boot `35cbef7c` is 1% slower at
n=4 and 34–84% slower at every n from 6 to 16. Boot `35cbef7c` had been up about 12 hours when those
runs were taken and took a resident-call timeout on both engines about four hours later, at about
16 hours of uptime.

## Predictions, scored

Both rows carried their predictions and falsifiers in the ticket label before the run.

Mix-controlled sweep:

| prediction | outcome |
|---|---|
| `sum(n4) <= 0.95 * sum(n16)` | **missed**: 1.020 |
| `0.75 <= sum(n4)/sum(n16) <= 0.98` | **missed**: 1.020 |
| n=4 per-spec median spread at least 1.2 | **missed**: 1.017 |
| at least one n=4 spec with max/min at least 1.3 across reps | **missed**: maximum 1.106 |

| falsifier | outcome |
|---|---|
| any invocation with rc≠0 or a bad kernel line | not fired |
| any held-engine line (sweep stops, row void) | not fired |
| `sum(n4) > 1.10 * sum(n16)` | not fired (1.020) |

Re-run of the earlier design:

| prediction | outcome |
|---|---|
| every n has a median ratio of at least 1.9 | held (minimum 2.054) |
| the per-n median ratio curve is flat within 10% | held (max/min 1.062) |
| per-call cost within 300–345 µs at every n | held (310.6–320.7) |

| falsifier | outcome |
|---|---|
| any rc≠0 or bad kernel line | not fired |
| any n with a median ratio below 1.8 | not fired |
| any n with a per-call cost above 360 µs | not fired |

## What this closes and what it opens

Closes:

- Whether programs per engine or batch size changes Dual-ANE efficiency on a healthy M6: no. With
  the mix and mapping held constant the three levels are within 2%; with the earlier design the
  curve is flat within 6%.
- Whether the n=8 collapse in `receipts/2026-12-21-m6-dual-ane-n-sweep` is a property of the host's
  engines: no. It does not reproduce here, and the single arm is identical across the two boots, so
  the difference was in dual-engine overlap on that boot. That receipt now carries a correction.
- Whether `pmc_floor=1` explains the earlier gap: no. `pmc_floor` is 1 on both boots, and this boot
  reproduces the 2026-12-17 baseline.

Opens:

- What degrades dual-engine overlap on a boot. The earlier boot's dual arm was 34–84% slower for
  n≥6 while its single arm was not, and it later took a resident-call timeout on both engines. The
  mechanism is not identified.
- Whether the same degradation appears on other long-uptime boots. That needs a boot-age axis,
  which no current row measures.

## Related measurement on the same host

`receipts/2026-12-21-w70-m6-dual-ane-scaling` (merged as #906) measures a different workload on an
earlier boot, `0d833ec9`, the clean reboot that restored the engines after the 14:14 timeout: a
~429 MiB whole-encoder program at 81–91 ms per call, reported as a two-engine call-rate gain of
1.7–1.85×, with each call 13–23% slower under dual contention. This receipt measures 32 small
programs at about 0.31 ms per call, reported as a dual-wall to single-wall ratio of 2.05–2.18.

The two figures are different metrics on different program sizes, and neither is a general
two-engine scaling number. That receipt attributes the per-call slowdown to shared memory
bandwidth; at 0.31 ms per call this receipt sees no such penalty, and the dual arm is slightly
faster than half the single wall.

`receipts/2026-12-21-w82-m6-dual-ane-abba` (merged as #907) measures the same quantity on the same
boot as this receipt, `8a74c7bf`, with the same module build and the same serial mode: dual wall
against single wall, six alternating pairs per run, two reps per n, giving 1.81–2.20 across
n = 4–16. It reaches this receipt's conclusion independently, that the n = 8 collapse in #900
belonged to that boot's engine state rather than to the program count. Its per-point ratios and
this receipt's per-n medians (2.054–2.181) differ most at n = 4, where it reads 1.806 and 2.019
against a median of 2.054 here; the two designs differ in pairs per run and in reps, and neither
set is a general two-engine scaling number.

That receipt also settles what this receipt left open about the n = 32 failure: above 16 resident
programs per engine the bench cannot retain the working set at all, and n = 17, 18, 20, 24 and 32
all fail `EBUSY` inside `retain_all` on engine 0's first arm, so the resident table is the binding
resource. The n = 32 `EBUSY` seen on the earlier boot is that residency ceiling, not a fault. This
receipt's n = 16 level sits exactly at the ceiling, which is why no larger level was measured.

## Limits

- The re-run used the earlier receipt's script unmodified, for comparability. That script has no
  stop on an unrecoverable engine state, so after a wedge its remaining invocations fail fast
  instead of stopping. This receipt's own sweep script stops at once.
- The RX 7600 was 80–100% busy with another host's work during both rows. The ANE figures were
  stable across all 70 invocations, but GPU load was not controlled.
- Per-call cost is the dual median divided by n. It is a transform for comparison, not a measured
  per-call time.
- The two boots differ in uptime and in whether a resident-call timeout had occurred. Module, bench,
  spec, script and `pmc_floor` are identical; no other difference was identified.
- 70 invocations on one boot. The flat curve is established for this boot, not for every healthy
  boot.

## Files

This pull request carries the receipt and its data. The harness that produced the data is the
layer below it in the same stack, so the three scripts are not in this diff: they are committed in
the pull request this one is stacked on.

- `data/mix-m6-8a74c7bf-201624.tsv`: the mix-controlled sweep, 35 invocations.
- `data/nsweep-rerun-m6-8a74c7bf-202101.tsv`: the re-run of the earlier design, 35 runs.
- `scripts/ane-mix-sweep.sh`, `scripts/mk-mix-specs.py`, `scripts/analyze-mix.py`: the harness, in
  the layer below. The n-sweep script and analyzer are the ones in
  `receipts/2026-12-21-m6-dual-ane-n-sweep/scripts/`, unchanged.
