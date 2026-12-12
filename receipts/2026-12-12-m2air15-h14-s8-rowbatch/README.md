# H14 (T8112, m2air15) S-row matvec amortization — first H14 structural win

m2air15 is the MacLab V2 MacBook Air 15 (M2, T8112, j415): the first H14
row on the libane chip table (#748). This is the same amortization ladder
the H18 receipt `2026-12-11-m6-h18-batched-prefill` proved on T8152 — on
H14 the fixed cost is a ~0.17 ms synchronous `DRM_IOCTL_ANE_EXEC` (the
ABI-2 EXEC guarantees terminal completion on return), and rows ride
inside the same call for free.

## libane ABI-2 verified on origin/main (833cc0d)

- `test_libane_t6050`: all 14 chip-table cases pass, including
  T8112 accepts ABI-2/H14 and refuses ABI-3/H14 and ABI-2/H16.
- Live probe `ane_device_info(0)` on `/dev/accel/accel0`: **abi=2,
  chip_family=14** (kernel `ane_t6021` on 7.3.0-11-1-ARCH bound
  `26a000000.ane`, firmware handshake complete per dmesg).
- `ane-selfcheck`: PASS (2 optional fixtures skipped).

## Baseline and candidates measured

`fixtures/h14-anec/matvec/program-0.anec`, `ane-run --repeat 40 --time`:

- exec median **0.126 ms/call** (min 0.122, p90 0.243, mean 0.144).

Two candidate levers falsified before the row result:

- **Kernel batched exec** (`drm_ane_exec.pad` = 2..16, documented for
  t6021): `DRM_IOCTL_ANE_EXEC` returns EINVAL at `pad >= 2` on this
  kernel — the batch path documented in `ane_accel.h` is not implemented
  in the running `ane_t6021`. Kernel-side; out of userspace reach.
- **Zero-copy borrow chaining** (`ane-chain` self-chain, 100 hops,
  16 KiB edge): 0.179 vs 0.160 ms/hop staged — **-11.5%**, borrow setup
  costs more than the copy saves at this edge size. 100/100 digests
  equal.

## Result: S=8 rows per exec — 8.0x per-row throughput

mil-hwxc `--target H14` matmul envelope admits rows {1, 2, 8, 64} with
K, N in {256, 512, 1024}. Programs compiled on x86-64 Linux
(mil-hwx-compiler @ `c964c3e`) for `x[M,1024] @ w[1024,1024]^T`, shipped
to the Mac, run via `tools/ane-run` on the real device.

4-pair interleaved ABBA (A=M1, B=M8; 40 calls per leg, same weights,
same program family — the anecs differ only in the M parameter):

| pair | M1 median ms/call | M8 median ms/call | per-row ratio |
|------|-------------------|-------------------|---------------|
| 1    | 0.178 / 0.177     | 0.178 / 0.177     | 8.03x         |
| 2    | 0.178 / 0.177     | 0.177 / 0.178     | 8.00x         |
| 3    | 0.177 / 0.178     | 0.181 / 0.180     | 7.84x         |
| 4    | 0.177 / 0.177     | 0.181 / 0.181     | 7.79x         |

Per-exec wall is flat in M (0.177-0.181 ms at every M) — the ~0.17 ms
synchronous exec floor dominates completely, and the eight rows ride
free. Per-row cost falls 0.178 -> 0.0223 ms: **~8x per-row throughput
(+700%)**, far over the 10% structural bar.

## Parity

`ane-run --check matvec` (fp16 rounding + condition-normalized error
bound; device accumulation order unknown so the band is 2 ulp or 4
cond-units):

- M=1: 1024/1024 lanes in band (969 bit-exact), max 0.096 cond-units — PASS
- M=8: 8192/8192 lanes in band (7696 bit-exact), max 0.122 cond-units — PASS
- Padding lanes zero in both. dmesg clean across all runs.

## Scope and next rungs

- Measured at the unit level on a real FFN-geometry matvec (K=1024,
  N=1024 — inside the envelope). Qwen/Inkling FFN shapes exceed the
  envelope (e.g. 512->2048), so a layer folds as K-tiled/N-tiled M8
  programs — the same accounting the H18 shexp receipt used for its
  6-call layer.
- M=64 at K,N in {2048,4096}x{2048} is the next envelope cell
  (pre-fill scale); not measured here.
- The M=2 arm measured flat too (0.178 ms), so any S>1 batching wins;
  S=8 is the largest row count in the small-K/N envelope.

## Reproduce

`gen.sh` here writes the MIL + weights; `mil-hwxc --target H14` compiles;
ship the anec to the Mac, then:

    ane-run --anec program-0.anec --repeat 40 --time            # timing
    ane-run --anec program-0.anec --in 0=x.bin --out 0=y.bin \
        --weights w-raw.bin --check matvec                    # parity

`--weights` wants the raw `[N,K]` fp16 blob from byte 0 (no BLOBFILE
header); input surfaces are tile-padded (min 16 KiB, dense-packed rows).
