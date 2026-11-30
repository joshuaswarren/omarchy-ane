# Parakeet encoder: wall versus driver window on the ane_timeline ring

Date: 2026-11-30. Owner lane: wAN. Machine: 13-inch M1 (T8103), kernel
7.3.0-2-20261110.1-lab-ARCH, boot 3ae1af3f. Harness: the 2026-10-11
parakeet-cell.sh protocol (one ane-run process, 20 timed calls, `--tile-shift
9`, the shipped Parakeet whole-encoder program, 458,018,816 bytes), with the
driver's `ane_timeline` debugfs ring captured before and after the run.

## What the ring can and cannot say

The ring's three stamps do not measure a submission-vs-kernel split. Per
ane_stats.h (the begin path, lines 305-316) and ane_drv.c (the hot path,
line 667): `submit_ns` is the caller's ktime sample, `start_ns` is the
busy-period latch (for the first submission of a period it equals the submit
sample), and `end_ns` is initialized to the submit sample and stamped again at
completion. No execution-start stamp exists anywhere in the path, so the
window `submit_ns` to `end_ns` is the driver's busy-period accounting, not an
execution interval, and the `submit_ns` to `start_ns` gap of 0.0 us on every
row is a stamping artifact, not a measured zero.

## The table (20 encoder calls, one submit each)

| metric | value |
| --- | --- |
| wall per call (ane-run `--time`), median | 137.844 ms |
| wall per call, min to max | 137.284 to 142.315 ms |
| driver window per call (`submit_ns` to `end_ns`), median | 137.7 ms |
| wall minus driver window, per call | about 0.1 ms, under 0.5 percent of the wall |
| `submit_ns` to `start_ns` | 0.0 us on every row (the stamping artifact above) |
| busy_ns delta | 4,852,791,098 ns over 220 jobs (mixed with other lanes' rows on the shared ring) |

Per-call driver-window rows, in call order (the encoder calls are the 137 to
142 ms rows; the 10 to 11 ms rows on the same ring are other lanes' small
dispatches - the ring is system-wide):

| call | driver window us (`submit_ns` to `end_ns`) |
| --- | ---: |
| 1 | 137926.8 |
| 2 | 137516.0 |
| 3 | 138199.6 |
| 4 | 142301.6 |
| 5 | 137657.4 |
| 6 | 138993.6 |
| 7 | 138701.0 |
| 8 | 139421.9 |
| 9 | 137701.4 |
| 10 | 137571.1 |
| 11 | 137432.7 |
| 12 | 139063.8 |
| 13 | 138475.5 |
| 14 | 137272.5 |
| 15 | 137568.0 |
| 16 | 137276.0 |
| 17 | 137432.7 |
| 18 | 140309.0 |
| 19 | 137834.4 |
| 20 | 137435.7 |

## What this answers

The driver window covers the wall within about 0.1 ms per call, under 0.5
percent: the host-side cost of an encoder call that sits outside the driver's
own accounting is at most half a millisecond. Whether any of the window is
submission rather than execution is not measurable with the current stamps -
the real split needs an execution-start stamp in the driver, taken where the
firmware reports the job started, with a test that `submit_ns` and `start_ns`
differ. That driver change is the follow-up; until it lands, nothing in the
RTFx gap between Linux and macOS can be attributed to submit overhead from
ring data.

## What this does not show

- The output digest this run prints (8d8c6692128dcc11 over the first 240,128
  fp16 words) does not match the recorded gold prefix (fca96f13): the box runs
  a newer kernel (7.3.0 lab build) than the October gold runs (7.1.12-sep) and
  the gold-hidden.f16 fixture was not on the box, so bit-exactness is NOT
  verified here. The timing rows stand on their own; re-run the digest against
  the October gold fixture before citing output equivalence.
- llama-server held 95 percent of one CPU during the run (the load snapshot is
  in the receipt); the wall median still matches the October 138.65 ms cell,
  so the timing reads clean despite the desktop load.
- The timeline ring is system-wide: the 10 to 11 ms rows interleaved with the
  encoder calls are other lanes' ANE dispatches, and the busy_ns delta counts
  220 jobs including those.

## Files

- `data/results.txt` - the full run log (the harness header, the ane_stats
  before and after, the wall quantiles, the digest print, the timeline parse)
- `data/timeline-before.txt`, `data/timeline-after.txt` - the driver ring
  captures (the new rows are the seq values absent from the before capture)

## Reproduce

Build ane-run from this tree (`make tools`), then run the cell script with
`ROOT_TOOLS` pointed at the built binary; the script is
`wAN-r67/wan-r67-cell.sh` on the 13-inch (jwm1), derived from the
2026-10-11 parakeet-cell.sh harness with the gold file gate replaced by the
digest print and the ane_timeline captures added.
