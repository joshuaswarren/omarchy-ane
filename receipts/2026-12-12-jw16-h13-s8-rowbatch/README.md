# H13 (T6001, jw16) S-row matvec amortization — #750's H14 result transfers to the M1 Max die

jw16-linux is the 16-inch M1 Max (T6001, H13 die), kernel
`7.3.0-6-2-egpu-ARCH` — the same host class the H13 MLP chain receipt
(`2026-12-12-m1max-h13-mlp-chain-abba`) ran on. This is the S-row
amortization ladder the H14 receipt `2026-12-12-m2air15-h14-s8-rowbatch`
proved on T8112 and the H18 receipt proved on T8152: the synchronous
`DRM_IOCTL_ANE_EXEC` floor dominates, and extra rows ride inside the
same call for free. On H13 the floor is ~0.076 ms — lower than H14's
~0.17 ms, but the amortization math is identical.

## Setup

- Device `/dev/accel/accel0` (H13, `ane 285c04000.ane`), all runs under
  `flock /var/tmp/ane-run.lock`; no other accel users during the run.
- `tools/ane-run` on the bench host (r100 checkout), exec-path timing
  via `--repeat 40 --time`.
- Programs compiled on x86-64 Linux (mil-hwx-compiler) for
  `x[M,512] @ w[512,512]^T`, `--target H13`, one program each at
  M ∈ {1, 2, 8} — the H13 encoder emits the dense-row surface layout
  for M>1 (`[1,1,M,512]` nchw, 1024 B/row) and the channel-plane layout
  for M=1. `gen.sh` reproduces; raw `[N,K]` fp16 blob `w-raw.bin`.

## Baseline

H13 `matvec` M1 (K512 N512): exec median **0.076 ms/call** across the
ABBA legs (min 0.068, p99 0.118 over 160 samples).

## Result: S=8 rows per exec — ~8x per-row throughput

4-pair interleaved ABBA (A=M1, B=M8; 40 calls per leg, same weights,
same program family — the anecs differ only in the M parameter):

| pair | M1 median ms/call | M8 median ms/call | per-row ratio |
|------|-------------------|-------------------|---------------|
| 1    | 0.077             | 0.068             | 9.06x         |
| 2    | 0.075             | 0.076             | 7.89x         |
| 3    | 0.075             | 0.077             | 7.79x         |
| 4    | 0.081             | 0.071             | 9.13x         |

Per-exec wall is flat in M (0.068–0.081 ms at every M) — the ~0.076 ms
synchronous exec floor dominates completely and the eight rows ride
free. Per-row cost falls 0.076 -> ~0.0094 ms: **~8x per-row throughput
(+700%)**, far over the 15% structural bar. M=2 measured flat too
(0.075 ms/call), so any S>1 batching wins; S=8 is the largest row count
compiled for the K=N=512 envelope here.

## Parity

- M=8: `ane-run --check matvec` — **4096/4096 lanes within 2 ulp / 4
  cond-units** (3805 bit-exact, max 0.134 cond-units); padding lanes
  zero: PASS.
- M=8 direct fp64 check: max |Δ| 0.0079 (the fp16 rounding band this
  fixture documents as 0.00755).
- M=1 (channel-plane layout, not the checker's dense shape — `--check
  matvec` reports "unexpected io shape" on it, matching the H13
  fixture's documented caveat): repacked strided input, output vs fp64
  max |Δ| 0.0073.
- dmesg after all runs: no ane faults or fence timeouts (only the
  standing "performance controller not running" notice).

## Scope and next rungs

- Measured at the unit level on the H13 K=N=512 matvec — the same
  accounting the H14 receipt used: a real layer folds as K-tiled/N-tiled
  M8 programs.
- Larger envelopes (M=64, larger K/N) not exercised; the H13 encoder
  accepted M=2 and M=8 without complaint — the envelope edge is
  unexplored.
- Do NOT feed `--check matvec` an H13 M=1 (channel-plane) anec; the
  M>1 dense-row layout is what the checker expects.

## Reproduce

`gen.sh` here writes the MIL + weights; `mil-hwxc --target H13` compiles;
ship the anec to the Mac, then:

    ane-run --anec program-0.anec --repeat 40 --time            # timing
    ane-run --anec program-0.anec --in 0=x.bin --out 0=y.bin \
        --weights w-raw.bin --check matvec                    # parity (M>1 dense layout)

Inputs are surface-padded (M8 input: 8192 logical bytes in a 16384-byte
surface; M1 input: 512 values strided one per 64-byte plane).
