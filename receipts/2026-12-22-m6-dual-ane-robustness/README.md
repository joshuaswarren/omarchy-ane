M6 Dual-ANE: per-call time moves up to 38 percent with host state and run length,
while the dual ratio stays near 2x (2026-12-22)

Four checks on whether the merged dual-engine numbers describe what the engines do.
The dual ratio held between 1.98 and 2.19 in every pooled measurement. Per-call time did not
hold: the same 6-pair burst measured 11.6 percent slower at 21:27 UTC than at 20:26 UTC,
a 300-pair run measured 23.5 percent slower than a 6-pair burst taken in the same minutes,
and one 7200-pair run sat 33.4 percent above the evening baseline for most of 144 s. A
per-call time in a burst receipt describes the state the host was in, not the workload.

| measurement (UTC) | runs | dual median (us) | single median (us) | single / dual |
|---|---|---|---|---|
| 15:13 sweep, 4 pairs | 5 | 4946 | 10849 | 2.193 |
| 15:13 sweep, 8 pairs | 5 | 4951 | 10864 | 2.194 |
| 20:26 A/B, disjoint arm, 6 pairs | 5 | 5010 | 10683 | 2.132 |
| 21:17 sustained, 7200 pairs | 1 | 6685 | 14255 | 2.132 |
| 21:27 control, 6 pairs | 15 | 6019 | 11927 | 1.982 |
| 21:27 control, 300 pairs | 10 | 6828 | 14724 | 2.157 |

All at n=16 programs per engine. The single median rises 35.7 percent from the first row
to the largest and 37.8 percent from the smallest to the largest, which is 334 against 460
us per call.

## Questions

1. Run length. Every dual-engine ratio in the merged receipts is a median over six
   per-pair walls. Does that median depend on how many pairs the bench draws?
2. Program split. Every run gives engine 0 `progs[:n]` and engine 1 `progs[n:2n]`. Does
   the speedup depend on that?
3. Sustained load. Every ratio on main comes from a burst of 13 to 40 seconds. Does it
   hold when the engines never cool?
4. Control. Is the level the sustained run measured still there minutes later, in a
   standard burst?

The second question replicates a result that was already merged. The third and fourth
produced the finding this receipt is named for.

## Machine and state

- M6 Mac mini, boot `8a74c7bf`, kernel `7.3.0-m6-union+`, `ane_h18.ko` sha256
  `95c5f3bd9b546cb6`, `pmc_floor=1`, both engines present, no held slots on any run.
- Every run used the same bench (`ane_wavefront_bench.py`, sha256 `53d395ef7484626e`) and
  the same 32-program spec (`spec32.json`, sha256 `1c6f4ee5040184af`). The bench pins
  itself to the performance cores and checks each engine's per-pair digest against its
  own serial run; every digest matched.
- The RX 7600 was 93 to 100 percent busy in every sample of the sustained run, and 0 to
  100 percent across the control. GPU load is not controlled.

## Result 1: run length did not move the ratio at 15:13 UTC

`ane-pairs-sweep.sh`, pairs 1/2/4/8/16, 5 reps each. 25 invocations, all rc 0, zero bad
lines, zero firmware warnings.

| pairs | reps | dual median (us) | single median (us) | ratio median | ratio min | ratio max |
|---|---|---|---|---|---|---|
| 1 | 5 | 5090 | 10769 | 2.116 | 1.881 | 2.188 |
| 2 | 5 | 5001 | 10413 | 2.044 | 1.942 | 2.141 |
| 4 | 5 | 4946 | 10849 | 2.181 | 2.133 | 2.243 |
| 8 | 5 | 4951 | 10864 | 2.188 | 2.085 | 2.221 |
| 16 | 5 | 4941 | 10659 | 2.148 | 1.981 | 2.182 |

Ratio medians span 1.070 across a 16x change in run length. Short runs are noisier rather
than biased: the within-group spread is 1.163 at one pair and 1.052 at four pairs.

**Prediction (filed in the ticket label before the run):** the ratio at pairs=1 is within
5 percent of the ratio at pairs=16. **Held**: 2.116 against 2.148, a difference of -1.5%.
**Falsifiers:** a difference above 10 percent in either direction, any invocation rc
nonzero, or any bad or wedge line in a kernel-log delta. None fired.

**This result is specific to the state the host was in.** Six hours later the ratio of
medians was 1.982 at 6 pairs and 2.157 at 300 pairs (Result 4), a move of 8.8 percent
with run length. Run length did not matter at 15:13 and did at 21:27.

## Result 2: the program split does not matter (a replication)

**This is not a new conclusion.** The matched-split pass in
`2026-12-21-w82-m6-dual-ane-abba` (merged the day before) retained the identical program
set on both engines with the bench's `--same-progs` flag and reported unchanged ratios at
n=4 to 12. I had not read that receipt when this was designed. What this run adds is a
second construction and a scored forecast: the bench copy staged on this host predates the
flag, so the identical arm is built as a spec whose halves are the same 16 programs.

`ane-diversity-ab.sh`, both arms n=16 per engine at 6 pairs, 5 reps each, arm order
alternating by rep so drift cannot favour one arm. 10 invocations, all rc 0, zero bad
lines, zero firmware warnings.

| arm | reps | dual median (us) | dual min | dual max | ratio median |
|---|---|---|---|---|---|
| disjoint (the design of every earlier run) | 5 | 5010 | 4941 | 5092 | 2.113 |
| identical (both engines, same 16 programs) | 5 | 4963 | 4575 | 5046 | 2.079 |

identical / disjoint dual median = 0.9906, so the identical arm is 0.94 percent faster,
and the two ranges overlap.

**Prediction (filed in the ticket label before the run):** the identical-set median dual
wall is at least 10 percent above disjoint, from contention on shared resources when both
engines run the same program. **Missed.** The falsifier "the two medians within 5 percent"
fired, which is the answer: the split does not matter.

The statistic compared here is the dual wall, which is matched between arms (16 calls per
engine in both). The single arm is not matched: with the identical spec it runs the first
16 programs twice, with the disjoint spec it runs all 32 once.

## Result 3: no drift over 144 s, but a level far above the bursts

`ane-sustain-probe.sh`: one run of 7200 pairs at n=16, both engines open throughout,
144.5 s of loop, sampled every 2 s. rc 0, 146 s wall, jobs added 345616 on engine 0
against 345600 expected and 115216 on engine 1 against 115200, zero kernel bad lines,
zero wedge lines, zero digest mismatches. Engine 0 was busy for 97.4 percent of the loop
and engine 1 for 23.5 percent (it idles through each pair's serial arm).

Pairs in execution order, cut into ten equal bins:

| bin | dual median (us) | single median (us) | ratio | dual p90 (us) |
|---|---|---|---|---|
| 0 | 6726 | 14417 | 2.144 | 6864 |
| 1 | 6796 | 14629 | 2.153 | 6932 |
| 2 | 6738 | 14397 | 2.137 | 6848 |
| 3 | 6015 | 11946 | 1.986 | 6744 |
| 4 | 6680 | 14266 | 2.136 | 6826 |
| 5 | 6713 | 14305 | 2.131 | 6874 |
| 6 | 6736 | 14418 | 2.140 | 6868 |
| 7 | 6730 | 14455 | 2.148 | 6844 |
| 8 | 6039 | 12053 | 1.996 | 6778 |
| 9 | 6741 | 14406 | 2.137 | 6864 |

**Prediction (filed in the ticket label before the run):** the last bin's median dual wall
is within 5 percent of the first bin's, and every bin ratio lies in 1.95 to 2.30.
**Both held**: drift +0.2 percent, bin ratios 1.986 to 2.153. **Falsifiers:** drift worse
than 10 percent, any bin ratio under 1.80, peak temperature 90 C or more, a jobs count
that does not match, a digest mismatch, any kernel bad line, any wedge line, or rc
nonzero. None fired. Peak temperature was 89 C, one degree under the bound.

**Not predicted: the level.** The run sits at about 14.3 ms single and 6.7 ms dual per
pair, 33.4 percent above the 20:26 baseline, and it is slow from its first pair at 61 C,
before any heat has built up. It alternates between that level and a faster one near
12.0 ms and 6.0 ms.

**The faster intervals are the hot ones.** Two episodes, 8.4 s and 9.0 s long, begin 49 s
and 117 s into the run. Each lines up, to within the 2 s sampling, with one of two
temperature spikes (50 to 58 s and 119 to 127 s on the 2 s samples). Banding every pair by
the temperature at its own time:

| temperature at the pair | pairs | single median (us) | dual median (us) |
|---|---|---|---|
| below 70 C | 6059 | 14404 | 6729 |
| 70 to 75 C | 133 | 13234 | 6406 |
| 75 to 80 C | 132 | 12015 | 6035 |
| 80 to 85 C | 206 | 11919 | 6003 |
| 85 C and above | 670 | 11966 | 6013 |

The trend is monotonic: the hotter the sample, the faster the pair. That is the opposite
of thermal throttling, and it says the temperature is a marker of a faster state, not its
cause. A pair's time is the loop start plus the walls of every pair before it, so the
banding is accurate to about 2 s.

The run also emitted 1185 firmware event-address warnings, against at most 142 in any
burst. I did not investigate them.

## Result 4: the control, ten minutes later

`ane-pairs-sweep.sh` again, 6 pairs and 300 pairs (about 6.4 s of loop each). The ticket
asked for one rep of each; the harness keeps its default of five, so this is 15 bursts and
10 long runs. 25 invocations, all rc 0, zero bad lines, zero firmware warnings.

| run | reps | dual median (us) | dual min | dual max | single median (us) | single min | single max |
|---|---|---|---|---|---|---|---|
| 6 pairs | 15 | 6019 | 5972 | 6740 | 11927 | 11829 | 14324 |
| 300 pairs | 10 | 6828 | 5973 | 6917 | 14724 | 11739 | 14953 |

The single walls are not spread evenly. Of the 15 bursts, ten sit at 11.83 to 11.96 ms,
one at 13.00 ms and four at 14.01 to 14.32 ms. Of the 10 long runs, two sit at 11.74 to
11.94 ms, one at 14.03 ms and seven at 14.66 to 14.95 ms.

**Prediction (filed in the ticket label before the run):** the 6-pair single median is
within 10 percent of 10.7 ms, so the fast state is intact and the slow state was tied to
that window rather than to run length. **Missed**: 11927 against 10683 is 11.6 percent.
**Falsifier:** within 10 percent of 14.4 ms, meaning the slow state persists. **Did not
fire**: 17 percent short of it. The answer was a level between the two I filed.

What the control does establish is a within-row comparison, minutes apart, with nothing
between the runs but the guard's settle gate: a 300-pair run is 23.5 percent slower than
a 6-pair burst. Run length moves the level on its own.

## What this closes and what it opens

Closed:

- At 15:13 UTC the six-pair median was representative of runs 1 to 16 pairs long. That
  conclusion is state-bound; see Result 4.
- The program split does not change dual-engine throughput. Confirmed by a second
  construction.
- One 144 s run shows no monotonic drift. Its end state equals its start state.
- The dual ratio is between 1.98 and 2.19 across every level, so "two engines roughly
  double throughput" survives all of this.

Opened:

- Per-call time on this host has at least three levels, about 10.7, 11.9 and 14.7 ms per
  pair at n=16, 38 percent apart at the extremes. A burst receipt records only the level
  it happened to catch, so no per-call number in a merged m6 receipt should be read as
  sustained throughput. They stand as ratio measurements.
- What sets the level is unidentified. This data cannot separate the power floor setting
  (`pmc_floor=1`), the RX 7600's load, and time since the last heavy ANE job. The
  temperature coincidence argues against simple thermal throttling.
- The dual ratio tracks the level: about 1.98 when the engines are faster, about 2.13 to
  2.19 when slower. A ratio quoted to three figures inherits that state.
- Why an earlier boot lost dual-engine overlap for about seven hours remains a comparison
  across boots without a mechanism.

## A failed first attempt

The first split ticket ran 10 invocations that all returned rc 2 with no data. The cause
was in this harness, not the hardware: it passed `--mode serial`, which the bench revision
on this host does not accept, and it parsed standard output while that bench writes its
result as a log line plus a JSON file. No kernel-log damage occurred (zero bad lines in all
ten). The harness was corrected against the bench's real interface, smoke-tested against a
fake bench, and re-run; Result 2 is from the corrected run.

## Limits

- One boot. One sustained run, not repeated. One control row.
- The sustained run and the control are ten minutes apart with different GPU load (93 to
  100 percent against 0 to 100), so the control does not reproduce the sustained run's
  conditions. Its within-row comparison does not depend on that.
- GPU load was uncontrolled throughout, though the guard's settle gate prevented
  overlapping ANE rows.
- Only the maximum over about thirty thermal zones was sampled. Which zone spiked was not
  recorded.
- Engine 1 ran at about a quarter duty in the sustained run, so nothing here describes
  engine 1 under continuous load.
- Pair-to-temperature alignment is accurate to about 2 s.
- The split comparison varies the split at one n and one pair count.

## Files

- `data/pairs-summary.tsv`, `data/diversity-summary.tsv`, `data/control-summary.tsv`: the
  per-invocation records of the three sweep runs.
- `data/sustain-summary.txt`: the probe's output as it ran.
- `data/sustain-result.json`, `data/sustain-samples.tsv`: the 7200 per-pair walls and the
  2 s samples.
- `data/sustain-analysis.txt`: the committed analyzer's output on those two files. The
  analyzer copy that ran on the host predates the temperature-band table.
- `data/sustain-bench-head.txt`: the first lines of the bench log.
- `scripts/ane-pairs-sweep.sh` (`e17889edc97b0e77`), `scripts/ane-diversity-ab.sh`
  (`754b8b8346c5782b`) and `scripts/ane-sustain-probe.sh` (`b2a4a3786af39d07`): the
  harnesses as they ran.
- `scripts/compare-runlength-diversity.py` (`ec8c817fcf156a7d`) and
  `scripts/sustain-analyze.py` (`4d9534a926238d5d`): recompute every number above from
  the data. `tests/test_compare_runlength_diversity.py` and
  `tests/test_sustain_analyze.py` cover them.

## Reproduce

```
python3 scripts/compare-runlength-diversity.py data/pairs-summary.tsv \
    data/diversity-summary.tsv data/control-summary.tsv data/sustain-result.json
python3 scripts/sustain-analyze.py data/sustain-result.json \
    --samples data/sustain-samples.tsv --bins 10
```

The comparison counts a row only when its bench exit code is 0 and its kernel-log delta
added no bad line, and exits nonzero if any row is unusable. A wedged engine fails the
bench, so it arrives as a nonzero exit code.
