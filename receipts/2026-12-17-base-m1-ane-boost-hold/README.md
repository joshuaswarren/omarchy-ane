# Base M1: holding the CPU clusters at their top p-state across the gap does not remove the start-of-burst penalty

The 13-inch M1 (in-tree `ane` module, `boost_idle_ms=100`, `schedutil`, two clusters: policy0 on the efficiency cores at up to
2064 MHz, policy4 on the performance cores at up to 3204 MHz). After an idle gap the first 50 ms of a burst of S=128 Qwen4 block
passes run 15 to 19 percent slower than the burst's last quarter. `2026-12-17-ane-idle-gap-response` showed that this is the same
after a 0.2 s gap (when the ANE never suspends) as after 3, 10 or 30 s, `2026-12-17-ane-gap-cpu-placement` showed that an
unpinned submitter wakes on an efficiency core and leaves it within 65 to 190 ms, and `2026-12-17-ane-submitter-cpu-cluster`
that a pass on the efficiency cores is 16.7 percent slower than on the performance cores. What was not separated: the module also holds every cluster's minimum frequency
at its top while a submit runs and `boost_idle_ms` (default 100 ms) after the last one, and every gap in those receipts is longer
than that. So the held p-state and the core placement were not yet told apart. This receipt does it with the module's own
parameter, which is 0644 and needs no reload.

Two guarded runs, both with the parameter read back after every write and restored to 100, rc 0, and no new kernel-log line.

## 1. Sweep: boost_idle_ms 100 against 1000

Eight unpinned idle-gap runs (libane direct backend, the two lean 144 Qwen4 programs per pass, 0.8 s bursts, CPU of every pass
recorded) in the order 100 1000 1000 100 100 1000 1000 100, each with gaps of 0.2, 0.5, 3, 0.2, 0.5 and 3 s. Per setting and gap
length, eight bursts (four runs, two bursts each). The excess is the first-50-ms window's median pass over the same burst's final
quarter, as in the earlier receipts.

| boost_idle_ms | gap | bursts | excess in the first 50 ms: median (min to max) | passes on the slow cluster in that window |
|---|---|---|---|---|
| 100 | 0.2 s | 8 | +16.9 % (+9.1 to +25.4) | 89 % |
| 1000 | 0.2 s | 8 | +16.9 % (+10.7 to +25.3) | 89 % |
| 100 | 0.5 s | 8 | +11.7 % (+3.3 to +24.0) | 81 % |
| 1000 | 0.5 s | 8 | +15.6 % (+1.3 to +22.6) | 80 % |
| 100 | 3 s | 8 | +16.7 % (+1.5 to +23.0) | 86 % |
| 1000 | 3 s | 8 | +16.0 % (-0.1 to +21.2) | 91 % |

At 1000 the boost never drops across the 0.2 s and 0.5 s gaps (section 2 shows that), and the penalty is the same as at 100,
where it drops about 100 ms into each of them. The 3 s gap is longer than both settings, and is unchanged. In every cell 80 to 91
percent of the first-50-ms passes ran on the efficiency cluster. Burst-to-burst spread is large (the 0.5 s cell at 100 runs from
+3.3 to +24.0), so a difference of a few points between the two settings, such as 11.7 against 15.6, is not resolved here.

## 2. Mechanism probe: was the hold really in effect?

The sweep itself only read the parameter back; it never saw the held minimum frequency. The probe runs four short idle-gap runs
(gaps 0.5, 0.5 and 1.5 s) at 100 1000 1000 100 and samples both policies' `scaling_min_freq` and `scaling_cur_freq` every 10 ms
from before the tool starts until 2.5 s after it exits. A policy is held in a sample when its minimum equals its `cpuinfo_max_freq`
(`scaling_max_freq` equals it on both policies). Both policies behave identically in every run.

| run | boost_idle_ms | not-held stretches inside the held span | hold tail after the last ANE call | held samples with cur at max |
|---|---|---|---|---|
| 01 | 100 | 398 ms and 1403 ms | 72 ms | 261 of 261, on both policies |
| 02 | 1000 | 483 ms | 988 ms | 477 of 477 |
| 03 | 1000 | 452 ms | 1024 ms | 483 of 483 |
| 04 | 100 | 389 ms and 1399 ms | 73 ms | 263 of 263 |

The first gap (before the first burst) is outside the held span, so the stretches are the second gap (0.5 s) and the third (1.5 s).
At 100 both drop, by the gap length minus about 100 ms (398 and 1403 ms). At 1000 the 0.5 s gap has no stretch at all and the
1.5 s gap has one of 452 to 483 ms, the gap length minus the 1 s hold. In the samples that are not held, the median current
frequency is 0.6 to 1.5 GHz; in every held sample it is the maximum (3204 MHz on policy4, 2064 MHz on policy0).

## Predictions, as filed before each run

Sweep:

| prediction | result | |
|---|---|---|
| at 100, the first-50-ms excess after the 0.2 s and 0.5 s gaps is 8 percent or more | +16.9 % and +11.7 % | held |
| at 1000 it stays at 50 percent or more of the 100 value | 100 % and 133 % | held |
| the 3 s gap is unchanged by the setting | +16.7 % against +16.0 % | held |

Falsifier (at 1000 the excess after the 0.2 s and 0.5 s gaps under 5 percent, which would make the held p-state the lever): did
not fire.

Probe:

| prediction | result | |
|---|---|---|
| at 1000, zero not-held samples between the first and last held sample, across both 0.5 s gaps | one stretch of 452 to 483 ms (42 and 45 samples) | missed, see below |
| at 1000, hold tail 700 to 1000 ms | 988 ms and 1024 ms | one inside, one 24 ms above |
| at 100, at least 20 not-held samples inside the span on each policy | 168 and 169 | held |
| at 100, hold tail 0 to 100 ms | 72 and 73 ms | held |

The probe's falsifier (more than 5 not-held samples at 1000 between the first and last held sample, or a tail under 500 ms, which
would void the sweep) fired as I wrote it, and I am reporting that as written. The cause is the design of the row: the third
gap is 1.5 s, longer than the 1 s hold, so about 0.5 s of drop is expected in it, and I counted it inside the span. The run
lengths show what I meant to test: nothing drops across the 0.5 s gap at 1000, and the one stretch that does appear is the 1.5 s
gap after the hold expired. The tail of 1024 ms is 24 ms past the setting; the delayed work that drops the hold runs on a jiffy
timer, which I have not verified as the cause. The sweep's gaps (0.2 and 0.5 s) are shorter than the hold at 1000, so for them the
hold was in effect.

## What this leaves

- The held p-state is not the cost. With every cluster at its top frequency across a 0.2 or 0.5 s gap the first 50 ms still run
  about 16 percent slower, with 80 to 91 percent of the passes on the efficiency cluster, and a performance-core pin removes it
  (the pinned arms in `2026-12-17-ane-idle-gap-response`). So raising `boost_idle_ms` is not a speedup for a bursty caller on this chip, and
  costs holding both clusters at top frequency for a second after every submit.
- The lever that does work is placement. Where a submitter should be placed (a libane-side pin of a bursty caller to the fastest
  cluster, or a scheduler hint from the driver) is not tested here.

## What this does not show

- `scaling_cur_freq` is the cpufreq driver's reported frequency, not a hardware measurement. It agrees with the held minimum in
  every sample, which is what the cpufreq interface can show.
- The sweep has four runs per setting on one boot; the probe has two runs per setting. No power was measured.
- Only two settings (100 and 1000) were tried. The code path is the same for any value, and the 0.2 s and 0.5 s gaps are both
  inside 1000.
- The analysis scripts have self-checks (`--selftest`, and an end-to-end run of the sampler against a fake cpufreq directory when
  the sampler was written), not unit tests with mutants.

## Reproduce

`scripts/aggregate-boost.py data/boost-sweep <repo root>` regenerates `data/aggregate.txt` (it needs `tools/ane_gap_response.py`);
`scripts/probe-stretches.py data/boost-probe policy4` regenerates `data/probe-stretches.txt`, and `scripts/probe-cur.py
data/boost-probe` regenerates `data/probe-cur.txt`. `scripts/freq-probe.py analyze` on a `*.freq.tsv` reproduces the per-run
summary lines in `data/boost-probe/summary.txt`. `scripts/run-boost.sh` and `scripts/run-boost-probe.sh` are the run scripts
(stage `tools/` beside them, plus `freq-probe.py` for the second).
