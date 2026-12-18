# Default-on fast-cluster pin: the binaries are the lever (BASE CAND CAND BASE)

Date: 2026-12-18. One Apple M2 Max (`jwm2-linux`), one boot across all four
arms, governor `performance`. No other ANE user during the run. Program:
`/var/tmp/w73-m2/matvec-h14.anec` (one matvec, 4096x4096 f16 in, w73's
fixture), one `ane-run` process per arm, `--repeat 200000` calls, arms in the
fixed order BASE CAND CAND BASE with 60 s idle between arms.

- Arm BASE: `ane-run` built from pristine main `2bc71948` (no C pin),
  sha256 `a274d5fd841b...`.
- Arm CAND: `ane-run` built from the pin patch `8b83d283`
  (`ane_cpu_affinity.h` default-on fast-cluster pin), sha256 `d6f5ddb52cf6...`.
- Nothing pins anything externally: the harness (`tools/ane_pin_default_ab.py`)
  does not import `pcore_mask`, and the only difference between the arms is
  which binary executes the same workload.

## Gates (all hold)

| Gate | Result |
|---|---|
| Output sha256 identical in all four arms | PASS: `e6f67d3cb152e6b9...` |
| Base and cand binary shas differ | PASS (`a274d5fd841b` / `d6f5ddb52cf6`) |
| Every arm exits 0 with exactly 200000 walls | PASS (200000 in each) |
| CAND arms hold the fast mask | PASS: arm 2 1161/1161 samples on `4-11`; arm 3 1160/1161 (`4-11`) plus one pre-pin sample on `0-11` (0.086 percent, the window between Popen and main()'s pin call) |
| BASE arms never show the fast mask as the only mask | PASS: 1163/1163 and 1151/1151 samples on `0-11` |
| No EXCH/STOP line in the driver dmesg tail around any arm | PASS |
| One boot id across the run | PASS |

## Speed (reported, not gated)

400000 calls pooled per side:

- base: mean 0.2892 ms, p50 0.2553 ms, p99 0.4801 ms
- cand: mean 0.2905 ms, p50 0.2559 ms, p99 0.4810 ms

The cand side is +0.45 percent on the mean, +0.21 percent at p50, +0.19
percent at p99. The workload is call-dense (a call every ~0.15 ms of wall
including host work, no sleep between calls), so the scheduler never
migrated the base arms' call thread off the performance cores in this
window, and no speed difference is measurable. This receipt does NOT
reproduce the migration effect: the motivating evidence is the sleep-heavy
decode of `receipts/2026-10-15-m2-qwen-pin-pcores`, where an unpinned
decoder's call thread and its ane-session child moved to the efficiency
cores mid-run and every call cost +0.72 ms (11 of 16+16 steps, all 38 calls
on E-cores, exec unchanged). That receipt's numbers are cited, not
re-measured here; what this receipt adds is the pin's guarantee under the
new code path: the fast mask is applied and held for the process lifetime,
a narrower caller mask is never widened, and the pre-pin window is the only
place the scheduler's choice is still visible.

## Data

- `data/report.json`: the harness report (per-arm mask histograms, last-ran
  CPU histograms, wall times, shas, gate failures empty).
- `data/abba.log`: the run's stdout.

## Limits

One boot, one program, one call shape, a call-dense window. The decode
migration the pin exists to prevent was not reproduced here (no sleeps
between calls); the speed gate of the Oct receipt stays failed there and no
speed credit is claimed from this run either.
