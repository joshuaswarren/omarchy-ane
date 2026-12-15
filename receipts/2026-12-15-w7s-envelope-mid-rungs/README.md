# H13 envelope mid-rungs {160,176,192,224} + big-K coverage {1024,2048}

Lane: w7S. Date: 2026-12-15. Hosts: jw16 `accel0` (H13/T6001) and
jwm1 `accel0` (H13/T8103), `verify_batch_k.py` over the libane ctypes
binding, `flock /var/tmp/ane-run.lock`.

## What this adds

- `tools/qwen4/verify_batch_k.py`: `pick_envelope_s` lean list grows
  {160,176,192,224} between the 144 and 256 rungs. The packs are
  minted and deployed on both bench hosts (`envpack_guN<S>`/
  `envpack_downK<S>`, 1-program `apple-parity-matvec`, real weights).
- `envpack_{guN,downK}{1024,2048}` also minted: `auto` previously
  returned no rung for K>512 (the pick tuple listed them but no host
  carried the packs), so K=768..2048 verify now runs at ~1.8-5.6
  us/cand instead of erroring out.
- Same mint recipe as the S=144 receipt
  (`receipts/2026-12-15-w7s-jw16-s144-envelope-rung/`):
  `build_envpacks.py <hwxc> WEIGHTS_DIR OUT_ROOT 160 176 192 224 1024
  2048`; both .anec are byte-identical across hosts (jw16-built packs
  run PARITY-OK on jwm1 -- the H13 envelope table is chip-shared).

## Measured -- mid-rungs vs the S=256 spillover

jw16, K set to the rung, alternating arms, median of 24 rounds:

| K | rung us/cand | S=256 us/cand | delta |
|---|---|---|---|
| 160 | 6.82 | 7.50 | -9.1% |
| 176 | 6.34 | 6.92 | -8.4% |
| 192 | 5.90 | 6.40 | -7.8% |
| 224 | 5.18 | 5.36 | -3.4% |

jwm1 (same packs, host noisier):

| K | rung us/cand | S=256 us/cand | delta |
|---|---|---|---|
| 160 | 3.00 | 3.41 | -12.0% |
| 192 | 2.82 | 2.86 | -1.4% |
| 224 | 2.59 | 3.00 | -13.6% |

All PARITY-OK vs the fp64 oracle (same 0.0049 maxdiff family).

## Measured -- K>512 coverage (new; auto previously errored)

| host | K | auto->S | us/cand | parity |
|---|---|---|---|---|
| jw16 | 768 | 1024 | 5.62 | PARITY-OK |
| jw16 | 1024 | 1024 | 4.22 | PARITY-OK |
| jw16 | 1536 | 2048 | 5.63 | PARITY-OK |
| jw16 | 2048 | 2048 | 4.21 | PARITY-OK |
| jwm1 | 768 | 1024 | 2.51 | PARITY-OK |
| jwm1 | 1024 | 1024 | 1.84 | PARITY-OK |

## Cross-host note (measured, not explained)

Identical packs run ~2x faster on jwm1's T8103 than jw16's T6001:
S=144 block 0.51-0.63 ms vs 1.10-1.12, S=1024 1.88 vs 4.32,
S=2048 ~4.3 vs 8.6. Both are H13/ABI-1 single-engine. The krn is
byte-identical, so this is a host/device difference (clock, SRAM
geometry, or driver), not a pack effect -- flagged for the DVFS lane;
no action taken here.

## Why mid-rungs are the pick despite small deltas

Exec wall scales sub-linearly with rows (the 4.2/2.1 MB krn is
fixed-size), so the smallest covering rung always wins and the
"auto" rule stays a pure smallest-cover search -- no model-fitting,
no host table. The 1024/2048 rungs additionally un-break `auto` for
K>512.
