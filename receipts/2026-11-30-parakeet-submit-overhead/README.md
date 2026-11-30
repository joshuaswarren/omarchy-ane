# Parakeet encoder submit overhead: the submission-vs-kernel split from the driver timeline

Date: 2026-11-30. Owner lane: wAN. Machine: 13-inch M1 (T8103), kernel
7.3.0-2-20261110.1-lab-ARCH, boot 3ae1af3f. Harness: the 2026-10-11
parakeet-cell.sh protocol (one ane-run process, 20 timed calls, `--tile-shift
9`, the shipped Parakeet whole-encoder program, 458,018,816 bytes), with the
driver's `ane_timeline` debugfs ring captured before and after the run so each
submission's `submit_ns / start_ns / end_ns` gives the split directly.

## The overhead table (20 encoder calls, one submit each)

| metric | value |
| --- | --- |
| wall per call (ane-run `--time`), median | 137.844 ms |
| wall per call, min to max | 137.284 to 142.315 ms |
| ANE kernel per call (timeline `start_ns` to `end_ns`), median | 137.7 ms |
| submission gap per call (timeline `submit_ns` to `start_ns`) | 0.0 us on every row |
| submission-vs-kernel ratio | below the ring's resolution; bounded by wall minus kernel, about 0.1 ms per call, under 0.5 percent |
| busy_ns delta | 4,852,791,098 ns over 220 jobs (mixed with other lanes' rows on the shared ring) |

Per-call rows, in call order (the encoder calls are the 137 to 142 ms rows;
the 10 to 11 ms rows on the same ring are other lanes' small dispatches - the
ring is system-wide):

| call | kernel us (start to end) |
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

The RTFx wall on the 13-inch is kernel-dominated: the driver's own timeline
puts the entire per-call time inside the ANE execution window, with the
submit-to-start stamps coinciding on every row of ane.ko (the driver records
them at the same point, so the submission overhead is not resolvable below the
stamp granularity from the ring). The wall-minus-kernel bound - about 0.1 ms
per call, under 0.5 percent of the 137.8 ms call - is the upper bound on the
submission overhead in these RTFx runs. Nothing in the RTFx gap between Linux
and macOS is explained by submit overhead on this chip.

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
