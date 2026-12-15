# jw16 H13 batch-K verify: new S=144 lean envelope rung (-12 to -24% block wall)

Lane: w7S. Date: 2026-12-15. Host: jw16 `accel0` (H13 / T6001,
flock `/var/tmp/ane-run.lock`), libane ctypes binding
(`ANE_LIBANE=~/scratch/w7s-ane2/libane/libane.so`), `verify_batch_k.py`.

## What this adds

- `envpack_guN144` + `envpack_downK144` minted on the bench host with
  the real Qwen4 shared-expert weights (1 program each,
  `apple-parity-matvec`; 4.2 MB / 2.1 MB anec). S=144 is mil-hwxc's
  envelope floor -- `apple-parity-matvec` only engages at rows >= 144
  (receipt 2026-12-12-jw16-h13-batched-ffn). Until now the rung was a
  table entry with no packs on the verify host, so K <= 144 work fell
  back to the fat `envpack_{gu,down}{64,128}` family (~8.4 MB krns).
- `tools/qwen4/verify_batch_k.py`: the 4th positional arg now accepts
  `auto` (and defaults to it) -- `pick_envelope_s` returns the
  smallest minted rung covering K, probing the lean guN/downK pairs
  {144,256,512,1024,2048} before the fat rungs {64,128,256,512}. A
  `K > S` misuse now exits instead of silently truncating the real
  rows. Stale docstring ceiling note (S<=128) removed -- falsified by
  the guN/downK 256/512 verification in #794/#796.
- `session_prefill.py` picks the new rung up for free: its
  `envelope_plan` already probes every ENVELOPE_ROWS size
  (144..2048) on disk, so `--rows <= 144` now gets a lean envelope
  block instead of degrading to the fat path.

## Measured (K=128, interleaved 3x ABBA, same host/process)

| arm | median block | us/cand | parity |
|---|---|---|---|
| S=144 lean (`envpack_guN144`+`downK144`) | 1.100-1.119 ms | 8.59-8.74 | PARITY-OK |
| S=128 fat (`envpack_gu128`+`down128`) | 1.455-1.523 ms | 11.36-11.90 | PARITY-OK |

**-24% block wall at K=128**, parity vs the fp64 oracle on both arms
(S=144 maxdiff 0.0049).

## Auto-S sweep (same run)

| K | auto->S | median block | us/cand | parity |
|---|---|---|---|---|
| 64 | 144 | 1.120 ms | 17.50 | PARITY-OK (fat S=64 arm: 1.466-1.482 ms, 22.9-23.2 us) |
| 96 | 144 | 1.116 ms | 11.62 | PARITY-OK |
| 128 | 144 | 1.118 ms | 8.73 | PARITY-OK |
| 144 | 144 | 1.107 ms | 7.69 | PARITY-OK |
| 200 | 256 | 1.251 ms | 6.25 | PARITY-OK |
| 512 | 512 | 2.475 ms | 4.83 | PARITY-OK |

The lean 144 rung beats the fat 64/128 rungs even below its capacity:
the constant-folded krn (2.1/4.2 MB) dominates the smaller fat krn
(~8.4 MB) despite the padded rows. Exec walls are ~flat in S, so the
smallest covering lean rung is always the right pick -- which is
exactly what `auto` encodes.

## Mint recipe

`~/scratch/w7s-mhc` on the bench host is a v0.1.0
mil-hwx-compiler clone built against the existing
`~/.local/mil-hwx-gnustep` toolchain (`make build/mil-hwxc`, one
compile+link, no bootstrap needed). Packs:

    python3 tools/qwen4/build_envpacks.py ~/scratch/w7s-mhc/build/mil-hwxc \
        WEIGHTS_DIR OUT_ROOT 144

which asserts `apple-parity-matvec` + 1 program per pack and emits
`envpack_guN144/` and `envpack_downK144/`.

## Reject: the `envpack_exp{gu,down}144` sweep packs

`~/qwen4-ane/` also carries `envpack_expgu144`/`envpack_expdown144`
plus a `t0e*_144` sweep from another lane. Same 4.2/2.1 MB sizes, but
their `model/weights.bin` payloads are that lane's synthetic weights,
not gate.npy/up.npy/down.npy -- verify_batch_k reports PARITY-FAIL
(maxdiff ~7.4) if they are linked into the guN144/downK144 names.
Mint from weights; do not repurpose the sweep packs.
