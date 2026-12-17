# ANE per-call time after an idle gap: absent on the M6 and the M1 Max, tied to the submitter's CPU on the base M1

Receipt plus one new tool (`tools/ane_gap_response.py`, 16 tests; the companion receipt's pin tool has 7 more). No driver or runtime default is changed.

Question from the previous M6 profile (PR 842): device time per job was 8 to 17% higher in the first 0.7 s of that run. Is
that an idle-gap effect (the ANE or the SoC clocking up after a pause) that a warm-up call could remove?

Answer: not on the M6 and not on the M1 Max. On the base M1 there is a start-of-burst penalty, but it does not follow the
length of the gap, and pinning the submitter to a performance core removes it. See the companion receipt
`2026-12-17-ane-submitter-cpu-cluster` for the pin A/B that measures the cluster difference directly (efficiency cores 16.7%
slower per call than performance cores on that chip).

## Method

`tools/ane_gap_response.py` runs bursts of back-to-back passes over a fixed program set, each burst after an idle gap. Per
call it records the offset from the burst start and the wall time around the call. `analyze()` takes the mean call wall of
each whole pass (a pass is two programs of different length on the M1, eight on the M6), compares the median pass in four
windows after the burst start (0-50, 50-200, 200-400, 400-800 ms) with the median over the last quarter of the same burst,
and gives a settle time (end of the last 25 ms block more than 3% above that final level; noisy, so the windows carry the
conclusions). Every pass's digest must equal the first pass's, and a call cap bounds the run.

- M6 Mac mini, kernel 7.3.0-m6-union+, `ane_h18` sha256 prefix `95c5f3bd`, `pmc_floor=0`, engine 0 only: eight programs of
  the 32-program spec used in PR 841 and 842, plain debugfs calls, `--no-lock` because the run is under `sudo`.
- Base M1 (T8103, performance cores 4-7 at 3204 MHz, efficiency cores 0-3 at 2064 MHz, governor `schedutil`): the lean 144-row
  gu and down programs of the S=128 Qwen4 block through libane (`ane_exec` only, no surface traffic), the same programs the
  block profile in PR 840 used.
- M1 Max (T6001, governor `performance`, efficiency cores 0-1 at 2064 MHz, performance cores at 3228 MHz): the same programs
  and the same direct backend as the base M1. Other jobs were running on that host during the run (the kernel log delta has
  periodic memory-log lines naming `llama-server`, `cc1plus` and `python`, and 18 lines from an unrelated `nvidia-smi` version
  mismatch); nothing about them is controlled. Three firewall-log lines that carried LAN addresses were removed from that
  `dmesg-delta.txt` before it was committed; nothing else in the file was edited.
- Gaps 10, 0.2, 3, 30, 0.2, 3 and 10 s, 0.8 s bursts. Every run: rc 0, digests equal, no Oops, BUG, KASAN, slab or
  Unable-to-handle line in the kernel log delta (the M6 delta has 146 lines of ordinary retain/free command traffic from
  opening and closing the session).
- The analysis was changed after the first runs: the first version took medians over single calls and a 21-call rolling median
  for the settle time, which on the M1's alternating two-program passes swung between two levels. The tables below are the
  final analysis applied to the raw `result.json` of every run (`data/*/summary-corrected-analysis.txt`); the as-run output is
  next to it (`gap.log`). Both are scored below where they disagree.

## Results

Excess of the median pass over the final quarter, in percent, by window after the burst start (`data/*/summary-corrected-analysis.txt`):

| run | gap (s) | 0-50 ms | 50-200 ms | 200-400 ms | 400-800 ms |
|---|---|---|---|---|---|
| M6, unpinned | 10 / 0.2 / 3 / 30 / 0.2 / 3 / 10 | -0.8 / -0.7 / +1.7 / +2.9 / +0.4 / -0.1 / +2.9 | -2.1 / -1.0 / -0.5 / +2.3 / +1.3 / -0.5 / +0.7 | +0.5 / **+24.6** / 0 / -2.3 / -3.1 / -5.1 / +0.4 | +0.3 / **+22.1** / 0 / -0.1 / -0.3 / -0.2 / +0.4 |
| M1 Max, unpinned | same | -1.8 / +0.3 / +0.7 / -1.0 / +1.2 / +1.2 / +0.7 | -1.8 / +0.3 / +0.4 / -1.0 / +1.0 / +0.8 / +0.9 | -0.1 / -1.0 / +0.2 / +0.2 / +0.3 / -0.2 / -0.1 | -0.2 / 0 / -0.5 / +0.3 / +0.1 / +0.1 / 0 |
| base M1, unpinned | same | **+16.8 / +18.1 / +18.8 / +15.9 / +15.3 / +14.4 / +16.5** | +16.8 / +16.8 / +16.5 / +5.0 / +13.2 / +14.8 / +15.5 | +0.6 / +1.7 / +0.3 / +1.3 / -1.3 / +0.9 / +0.7 | 0 / +0.6 / -0.2 / +0.2 / -0.7 / -1.3 / -0.1 |
| base M1, pinned to CPU 5 (performance core) | same | +2.5 / -0.2 / +1.4 / **+11.4** / +4.0 / -4.0 / -0.5 | +2.1 / -0.5 / +2.5 / **+10.1** / -1.2 / -3.8 / 0 | +3.0 / -0.6 / -0.4 / +2.2 / +5.9 / -3.1 / -0.4 | +0.1 / -0.2 / -0.5 / +0.2 / +1.1 / -0.9 / -0.1 |
| base M1, pinned, repeat on 30, 30, 30, 10, 30 s | 30 / 30 / 30 / 10 / 30 | +1.5 / -3.2 / -0.8 / +0.3 / -2.5 | +0.2 / -3.3 / -1.2 / 0 / -1.9 | +1.1 / -3.4 / +0.2 / -0.6 / -0.6 | 0 / -0.9 / +0.1 / -0.2 / -0.1 |

Wall time above the final level in the first 400 ms of a burst, with a control over 400-800 ms (`data/abs-cost.txt`; the
control is not zero because a mean over a right-skewed set of passes sits above its median, about +10 ms here):

| run | per burst, first 400 ms (ms) | median | control median |
|---|---|---|---|
| base M1, unpinned | +39.4 +42.2 +42.4 +26.4 +30.4 +37.2 +34.8 | +37.2 | +10.1 |
| base M1, pinned | +21.7 +6.6 +17.4 +38.5 +29.5 -3.4 +10.3 | +17.4 | +9.6 |
| base M1, pinned, repeat | +12.2 -4.0 +10.3 +15.2 +5.6 | +10.3 | +11.4 |
| M6, unpinned | -4.5 +48.1 -6.3 -2.4 -3.8 -18.7 -3.2 | -3.8 | -2.4 |
| M1 Max, unpinned | -2.4 -0.2 +2.4 +0.2 +3.6 +2.4 +3.1 | +2.4 | +1.5 |

Base M1: unpinned, all 7 bursts start 14 to 19% above their final level for the first 50 ms, and 6 of 7 stay there through
200 ms (the 30 s gap falls to +5.0% in 50 to 200 ms), whatever the gap (0.2 s gaps +18.1 and +15.3, a 30 s gap +15.9). That is about 27 ms of wall time per burst above
the control. Pinned to a performance core the 0-50 ms excess is within +-4.0% in 11 of 12 bursts (the exception is the 30 s
gap of the first pinned run, +11.4%, which did not repeat: the four 30 s gaps of the repeat give +1.5, -3.2, -0.8, -2.5)
and the extra wall time is the control's, about 0 to 8 ms above it.

M1 Max: flat. Every window of every burst is within +-1.8% of the final level, the final level is 504.9 to 508.0 us per
call in all 7 bursts, and the driver's device time per job is 412.1 to 413.6 us in all 7. The first-run output of the tool
(`gap.log`) shows +44.4% and +55.3% in the 0-50 ms window and final levels of 410 to 629 us. That was an artifact of the
first analysis: a pass here is a program of about 637 us and one of about 362 us (even-index calls median 639 us, odd-index
369 us in the 30 s burst), so a median over single calls sits on the boundary between two modes and jumps between them.
The whole-pass analysis has no such jump.

M6: no start-of-burst excess (0-50 ms: -0.8 to +2.9% over all 7 bursts, the 30 s and 10 s gaps +2.9%). One burst, after a
0.2 s gap, ran 24.6% and 22.1% above its final level in 200 to 800 ms: it began at about 277 us per call, went to about 350 us
at 150 ms and returned to about 279 us for the last 100 ms (50 ms medians). The call level of this engine is not constant across bursts either:
final-quarter medians 355, 281, 352, 366, 367, 367, 364 us. A second, independent run on the same boot (`2026-12-17-ane-submitter-cpu-cluster`)
shows the same two levels (about 285 us and 353 to 371 us) alternating at a 50 to 1300 ms scale, with the submitter pinned to
either CPU cluster.

## Predictions, written into the queue labels before each run

| host | prediction | result | |
|---|---|---|---|
| M6 | 0-50 ms excess at least 5% after the 10 s and 30 s gaps, settle 100 to 700 ms; under 2% after the 0.2 s gap | -0.8%, +2.9% (as run: +0.1, +2.1), settle not meaningful; the 0.2 s gap burst has +24.6% later in the burst | missed |
| M6 | falsifier: 0-50 ms excess under 3% in all three cold bursts (the 10, 30 and 10 s gaps) | corrected analysis -0.8, +2.9, +2.9: fires. As run, with the first analysis: +0.1, +2.1, +4.3: did not fire | fired on the corrected analysis |
| M1 Max | CPU governor `performance`, so no idle-gap effect from the CPU side: 0-50 ms excess under 3% after the 10 s and 30 s gaps | -1.8, -1.0, +0.7 (corrected). As run: +9.2, +44.4, +22.3, which would have scored it as missed | held on the corrected analysis |
| M1 Max | falsifier: 5% or more in two of the three cold bursts | corrected: none. As run: all three, an artifact of the first analysis (see above) | not fired |
| base M1 | 0-50 ms excess 10% or more after the 10 s and 30 s gaps, under 3% after the 0.2 s gap | +16.8 and +15.9 held; the 0.2 s gaps +18.1 and +15.3 | half held, half missed (gap length does not predict) |
| base M1 | falsifier: under 3% in all three cold bursts | did not fire | not fired |
| base M1, pinned | 0-50 ms excess under 3% in all 7 bursts; final level within 2% of 211 us | 5 of 7 as run (+7.3 and -4.0 outside), 4 of 7 corrected (+11.4, +4.0, -4.0 outside); final levels 185.6 to 192.5 us on the corrected per-call basis (211 us was the median of single calls, a number that mixes the two programs) | missed |
| base M1, pinned | falsifier: 2 or more of 7 bursts at 5% or more | 1 of 7 (+11.4) corrected, 1 of 7 (+7.3) as run | not fired |
| base M1, pinned repeat | 30 s excess reproduces (5% or more in at least 2 of the 4 bursts after a 30 s gap); burst after the 10 s gap under 3% | +1.5, -3.2, -0.8, -2.5; the 10 s burst +0.3 | missed |
| base M1, pinned repeat | falsifier: 0 or 1 of the 4 at 5% or more | 0 of 4 | **fired** (the 11.4% was a single-sample outlier) |

## What this closes and what it does not

- A warm-up call or keep-alive to avoid an idle-gap penalty is not worth building on the M6: there is none to remove.
- On the base M1 the penalty exists, is gap-length independent (a 0.2 s gap has it) and is removed by pinning the submitter
  to a performance core. Its size is about 27 ms of wall time per wake (about 7% of the first 400 ms), and nothing after
  200 to 400 ms. For sustained work it does not matter, which agrees with the M1 Max receipt that found pinning is not a
  speedup in steady state. For a workload that wakes the ANE from sleep many times a second it could. Nothing here measures
  such a workload, and nothing here recommends pinning as a default (an earlier receipt found it unsafe as one).
- Not measured: the CPU the submitter actually ran on after each wake in the unpinned runs (the gap tool does not record
  it; the pin A/B tool does). That the unpinned penalty is a wake onto an efficiency core is an inference from two measured
  facts, the 14 to 19% excess and the 16.7% efficiency-core penalty in the companion receipt, and from pinning removing it.
  A run that records the CPU per pass in this tool would test it directly.
- The M1 Max run is a single unpinned pass over the gap list on a host with other jobs running; it shows no effect and was
  not repeated or pinned.
- The cause of the M6's two levels is not identified. It is not the idle gap (this receipt) and not the submitter's CPU
  cluster (companion receipt).

## Reproduce

Stage `tools/ane_gap_response.py`, `tools/ane_run_lock.py`, and for the M1 `tools/qwen4/ane_direct.py` (with
`ANE_LIBANE` pointing at libane) or for the M6 `tools/ane_chain.py`, `tools/ane_wavefront.py`, `tools/ane_wavefront_bench.py` and
`spec32.json`, next to `scripts/run-gap.sh`, and run it (`BACKEND=direct` or `resident`; `PIN=<cpu>` for the pinned runs, which
the earlier unpinned runs predate; `GAPS=...` overrides the gap list). `python3 tools/ane_gap_response.py --summarize
data/<run>/result.json` reproduces `summary-corrected-analysis.txt`; `python3 scripts/abs-cost.py data` reproduces `abs-cost.txt`.
`python3 -m pytest tests/test_ane_gap_response.py tests/test_ane_cpu_pin_ab.py` needs no hardware.
