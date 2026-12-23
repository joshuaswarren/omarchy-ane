# M6 Dual-ANE: the dual/single ratio does not decay with uptime at 11 h

## Result

The same sweep, on the same boot, at three uptimes. Nothing else changed: same
kernel, same loaded module (sha256 prefix `95c5f3bd9b546cb6`), same
`pmc_floor=1`, same bench hash, same spec, same script hash, same program list
(n = 4, 6, 8, 10, 12, 14, 16 at 5 reps).

| n | 2.1 h | 6.0 h | 11.0 h | change 6.0 h | change 11.0 h |
|---|---|---|---|---|---|
| 4 | 2.054 | 2.030 | 2.090 | −1.17% | +1.75% |
| 6 | 2.115 | 2.096 | 2.037 | −0.90% | −3.69% |
| 8 | 2.113 | 2.070 | 2.116 | −2.04% | +0.14% |
| 10 | 2.140 | 2.098 | 2.108 | −1.96% | −1.50% |
| 12 | 2.172 | 2.123 | 2.170 | −2.26% | −0.09% |
| 14 | 2.111 | 2.146 | 2.080 | +1.66% | −1.47% |
| 16 | 2.181 | 2.165 | 2.055 | −0.73% | −5.78% |

At every n the shift in the median is smaller than that run's own min-to-max
spread across its five reps: by a factor of 2.8 to 10.1 for the 6.0 h run
(for example n=12 spans 1.942–2.212 at 2.1 h, against a median shift of 0.049)
and by a factor of 1.7 to 62 for the 11.0 h run. The tightest case at 11.0 h is
n=4, where the shift of 0.036 sits against a spread of 0.062. All 35
invocations of the 6.0 h run and all 35 of the 11.0 h run returned rc 0 with no
bad kernel-log line.

**There is no measurable uptime decay in the dual/single ratio between 2.1 h
and 11.0 h on this boot.**

## What this closes

The degraded boot measured earlier in
`receipts/2026-12-21-m6-dual-ane-n-sweep` showed a dual arm 34–84% slower at
n ≥ 6, at roughly 12 h uptime. Uptime was the simplest available explanation.
These runs do not support it: a healthy boot shows no such decay at 6.0 h or at
11.0 h, and 11.0 h is close to the uptime at which the degraded measurements
were taken.

## What this does not close

- **Three points, all at or below 11.0 h.** The degraded measurements were
  taken at about 12 h, so a threshold between 11.0 h and 12 h is not excluded,
  although a decay that switches on inside a one-hour window would be a strange
  shape for a clock-driven effect.
- **One boot.** This is a single boot, not a population.
- **The host was not quiet during the 11.0 h run.** Firmware event-address
  warnings were already arriving at about 65 per minute before the run started
  and stopped when it ended, from activity this receipt does not identify (see
  the second finding). The measured ratios were unaffected, but the run was not
  taken on an idle machine.
- **The RX 7600 was in use by other work in all three runs**, with busy
  readings ranging from 0% to 100% before and after each invocation. GPU load is
  therefore uncontrolled, and it varied within each run rather than sitting
  at one level.
- **The cause of the degraded boot is still unknown.** These runs remove uptime
  as a sufficient explanation; they do not identify the actual cause.

## Predictions, scored

Both were filed in the guard ticket label before the run they describe.

**6.0 h run.** No uptime decay, so the n=16 median ratio stays at or above 1.95
and the n=8 median at or above 1.90. Falsifiers: n=16 median below 1.90, n=8
median below 1.80, any invocation rc nonzero, or any bad or wedge line in a
kernel-log delta.

**Held.** n=16 median 2.165, n=8 median 2.070, all 35 invocations rc 0, no bad
or wedge line. No falsifier fired.

**11.0 h run.** Still no uptime decay, so every n median ratio stays within 10%
of the 2.1 h value for that n, n=16 median at or above 1.95, n=8 median at or
above 1.90. Falsifiers: any n median more than 10% below its 2.1 h value, n=16
median below 1.90, n=8 median below 1.80, any invocation rc nonzero, or any bad
or wedge line in a kernel-log delta.

**Held.** The largest fall is n=16 at −5.78%, against a 10% bound. n=16 median
2.055, n=8 median 2.116, all 35 invocations rc 0, no bad or wedge line. No
falsifier fired.

## Second finding: event-address warnings do not track wedging

The 6.0 h and 11.0 h runs logged firmware event-address warnings ("the event
address … is not in a buffer the firmware was given, slot given back unread")
where the 2.1 h run logged none. The measured ratios were unaffected in both.

**The per-invocation counts are a lower bound, and a loose one.** The 11.0 h
run's own kernel-log deltas total 57 warnings, all attributed to n=4. The
journal for the same 27-second window records 562. The deltas therefore miss
about nine warnings in ten, and the per-n attribution drawn from them ("all at
n=4", "none at n ≥ 8") is not reliable. The earlier 6.0 h figures of 47 at n=4
and 95 at n=6 carry the same weakness.

**The warnings around the 11.0 h run did not come from that run alone.** In the
journal:

| window | warnings |
|---|---|
| 05:00:00–05:06:29, before the row started | 426 |
| 05:06:29–05:06:56, the run itself | 562 |
| 05:06:57–05:12:00, after it ended | 0 |

So warnings were arriving at about 65 per minute before the guarded row began
and stopped when it ended. Checked after the run, no process held
`/dev/accel/accel0` or `accel1`, and `ane_stats` `busy_ns` and `jobs` did not
move over five seconds, so the emitter was no longer running. It is not
identified here. Two explanations fit: another client's ANE work that ended at
about the time this row ran, or delayed emission from earlier work. The count
before the run started favours a separate emitter.

Counted per boot over the whole kernel log:

| boot | event-address warnings | slots held | call timeouts |
|---|---|---|---|
| `8a74c7bf` (this boot, at 11.0 h) | 4550 | 0 | 0 |
| `e48ded52` | 0 | 0 | 0 |
| `0d833ec9` | 0 | 1 | 1 |
| `35cbef7c` | 3827 | 2 | 2 |

**These warnings are neither necessary nor sufficient for a wedge.** One boot
wedged with zero warnings; this boot carries 4550 and has not wedged.

This corrects an earlier suggestion that the warnings on the degraded boot
might be a precursor to the wedge: with two wedged boots and four boots
counted, there is no correlation in either direction.

They are not confined to one engine. Measured on this boot at the 6.0 h point,
when the total was 3547, the journal recorded 838 on `419600000.ane` and 2709
on `481600000.ane`.

## Files

- `data/nsweep-uptime-m6-8a74c7bf-000724.tsv`: the 6.0 h run, 35 invocations.
- `data/nsweep-uptime-m6-8a74c7bf-0011.tsv`: the 11.0 h run, 35 invocations.
- `data/nsweep-earlier-m6-8a74c7bf-202101.tsv`: the 2.1 h run from the same
  boot, copied here so the comparison is self-contained. It is also in
  `receipts/2026-12-21-m6-dual-ane-mix-sweep/data/`.
- `data/boot-kernel-counters.tsv`: per-boot event-address, slot-held and
  call-timeout counts.
- `scripts/compare-uptime.py`: per-n medians for two runs and the relative
  change in the ratio median. A row is used only when it has a dual median, a
  zero rc and no bad kernel-log line.
- The sweep itself is `ane-n-sweep.sh` from
  `receipts/2026-12-21-m6-dual-ane-n-sweep/scripts/`, byte-identical (sha256
  prefix `86f844a4eca6d3d4`) to the copy that ran on the host for all three
  runs. It is not duplicated here.
- `tests/test_compare_uptime.py` (repository `tests/`): 9 tests on synthetic
  TSVs, covering medians against means for the dual time and for the ratio, the
  ratio spread, the firmware-warning sum, exclusion of a failed invocation, of
  an invocation with a bad kernel line and of one with no dual median, the
  relative-change arithmetic, an n present in only one run, and the command-line
  path.
