# RSI-1 follow-up: envelope row-count sweep on T6001 (M1 Max)

Lane: w70. Date: 2026-12-14. Host: 16-inch M1 Max MacBook Pro (T6001,
kernel 7.3.0-6-2-egpu-ARCH, upstream-style ane.ko — ABI-1 TQ/TM submit
path). Re-run of merged #778 plus the S sweep this receipt adds.

## Question

#778 verified batch-K verify rides ONE S=16 envelope block (gate16/
up16/down16) for ~4.6x @ K=4 / ~9x @ K=8 vs the serial strided block.
The same `~/qwen4-ane/envpack_{gate,up,down}` packs exist at S = 64,
128, 256, 512 rows. If the ~2 ms envelope block cost stays flat while
S grows, per-candidate cost divides further.

## Result — verified win extends to S=128 (27.9 us/candidate, ~90x serial)

24-round medians, same session harness, same fp64 oracle
(gate.npy/up.npy/down.npy), real rows padded into the S-row input
exactly as #778:

| arm | K | S | median block (ms) | device_sum (ms) | us/candidate | parity |
|-----|---|---|-------------------|-----------------|--------------|--------|
| serial (strided chained, #778 control) | 1 | — | ~2.5 | ~2.4 | ~2500 | 0.00119 |
| batched | 8 | 16 | 2.15 | 2.03 | 268.5 | 0.00119 |
| batched | 8 | 64 | 2.45 | 2.09 | 305.7 | 0.00119 |
| batched | 16 | 64 | 2.54 | 2.06 | 158.9 | 0.00165 |
| batched | 32 | 64 | 2.44 | 2.10 | 76.3 | 0.00212 |
| batched | 64 | 64 | 2.46 | 2.10 | **38.4** | 0.00219 |
| batched | 128 | 128 | 3.56 | 2.10 | **27.9** | 0.00492 |

At K=128 the shared-expert MLP verify stage runs ~35,900
candidates/second — about 90x the ~2.5 ms serial strided arm and 9.7x
the merged S=16/K=8 point, with parity held at the fp16 accumulate
floor (maxdiff <= 0.005 vs fp64 oracle, gate 0.05; the statistic is a
max over K real rows and grows mildly as K samples more rows).

The block wall stays ~2.1-2.5 ms device time from S=16 to S=128 —
envelope execution amortizes rows inside one call, confirming the
mechanism scales. Wall medians at S=128 rise to 3.6 ms only because
host-side silu_mul + repack between the 3 CALLs processes 8x the rows;
device_sum stays ~2.10 ms.

## Falsified: envelope row ceiling between 128 and 256 on T6001

The envpack_*{256,512} programs produce wrong outputs independent of
batching: K=1 already diverges at maxdiff 0.920 (S=256) and 0.920
(S=512) — identical signature, likely the same stale-pack defect (the
packs were minted in the Dec-4 envelope series and never individually
verified; the envelope's internal tiling exceeds a resource bound
between 128 and 256 rows). Do not use the >=256 packs; the verified
ceiling on this host/ABI is S=128.

## Commands

```
# S-parameterized arm (this commit): K, base, wdir, S
python3 tools/qwen4/verify_batch_k.py 128 ~/qwen4-ane ~/qwen4-ane 128
# merged-head reproduction (S=16 default)
python3 tools/qwen4/verify_batch_k.py 8 ~/qwen4-ane ~/qwen4-ane
```

## Provenance

Bench driver: `tools/qwen4/verify_batch_k.py` with the added positional
S arg (envpack_*{S} pack selection). Envelope packs:
`~/qwen4-ane/envpack_{gate,up,down}{16,64,128,256,512}` (real Qwen4
shared-expert weights). Per-run JSONs on the bench host:
`/tmp/rsi1-batched-S{S}-K{K}.json`. Serial control figures carried from
the #778 receipt (same host, same harness, same packs).
