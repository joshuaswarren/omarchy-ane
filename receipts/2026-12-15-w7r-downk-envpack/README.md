# envpack_downK{S}: compact-input down envelope — -15%/-25% (M1), -37%/-40% (M1 Max) block wall

Lane: w7R. Date: 2026-12-15. Hosts: 13-inch M1 MacBook Pro (T8103,
jwm1) and 16-inch M1 Max MacBook Pro (T6000, jw16-linux), both on the
upstream-style ane.ko submit path.

## Question

#795 leaned the gu side of the envelope block (guN{S}: ~4.2 MB krn,
picked ahead of gu{S}/envpack_gu{S}). The down side still ran
envpack_down{S}: a [S,2048] padded-input program with an ~8.4 MB krn
that the device re-DMAs on every submit — the single largest constant
cost left in the block.

`build_envpacks.py` already emits the compact sibling:
envpack_downK{S} takes the real [S,512] hidden input (no padded
2048-col surface) and produces the same [S,2048] projection —
~2.1 MB krn at both S=256 and S=512. If per-exec wall tracks krn size
(measured 1 MB→0.117 ms, 4-8 MB→0.55-0.64 ms on jwm1), the down exec
should drop ~0.4-0.5 ms per block.

## Packs

Built on this lane with mil-hwxc (build/mil-hwxc, x86-64) from the
shared weights (gate.npy/up.npy/down.npy); encoder
`apple-parity-matvec`, `--target H13`, one program each.

| pack | input | output | program-0.anec |
|---|---|---|---|
| envpack_down256 | [256,2048] | [256,2048] | 8,399,232 B |
| envpack_down512 | [512,2048] | [512,2048] | 8,399,232 B |
| envpack_downK256 | [256,512] | [256,2048] | 2,103,168 B |
| envpack_downK512 | [512,512] | [512,2048] | 2,103,168 B |

## Bit-exactness (both hosts, both sizes)

`parity_downK.py` (committed alongside this README) runs the same
hidden input through downK{S} and through envpack_down{S} padded to
[S,2048]:

```
jwm1:  downK256 vs envpack_down256: maxdiff 0.0 BIT-EXACT
jwm1:  downK512 vs envpack_down512: maxdiff 0.0 BIT-EXACT
jw16:  downK256 vs envpack_down256: maxdiff 0.0 BIT-EXACT
jw16:  downK512 vs envpack_down512: maxdiff 0.0 BIT-EXACT
```

The math is the same product; zero-pad columns contribute zero. The
outputs are element-for-element identical on both T8103 and T6000.

## Result — 6-pair ABBA, packs pinned per leg (30 rounds/leg)

session_wide_block.py with `QWEN4_DOWN_PACK` pinning each arm. All
legs PARITY-OK vs the fp64 oracle (maxdiff 0.01649 @ S=512,
0.009158 @ S=256 — unchanged from the padded pack).

### jwm1 (M1, T8103)

| arm | S | median us/token | device-sum ms/block |
|---|---|---|---|
| envpack_down512 | 512 | 4.05 | 1.35 |
| envpack_downK512 | 512 | **3.05 (-25%)** | **0.81** |
| envpack_down256 | 256 | 3.50 | 0.70 |
| envpack_downK256 | 256 | **2.95 (-15%)** | **0.60** |

(jwm1-m1-abba.log)

### jw16 (M1 Max, T6000)

| arm | S | median us/token | device-sum ms/block |
|---|---|---|---|
| envpack_down512 | 512 | 8.95 | 3.90 |
| envpack_downK512 | 512 | **5.30 (-40%)** | **2.14** |
| envpack_down256 | 256 | 8.15 | 1.79 |
| envpack_downK256 | 256 | **5.15 (-37%)** | **1.06** |

(jw16-m1max-abba.log)

The win is larger on T6000 — its submit path is more DMA-bound per
byte.

## verify_batch_k spot check (jwm1, K=8, S=512, 24 rounds)

| arm | median block ms | us/candidate | parity |
|---|---|---|---|
| envpack_downK512 | 1.28 | 160.2 | PARITY-OK |
| envpack_down512 | 1.81 / 1.97 | 225.7 / 246.4 | PARITY-OK |

~29-35% per candidate; the down tile count drops to 1 at the same
single-exec shape.

## Context: this rescues the S=512 envelope arm

An earlier same-day ABBA (jwm1) showed S=512 losing ~11% per token to
S=256 (4.55 vs 4.1 us/token) and ~19% on jw16 — the 8.4 MB down krn
was the anchor: device time scales linearly with rows, so larger-S
amortization only pays once the constant DMA per exec shrinks. With
downK{S} the S=512 config lands at parity with S=256 on both hosts
(~2.9 vs ~2.7 us/token jwm1; ~5.3 vs ~5.15 us/token jw16) instead of
losing. The lean-table family now covers gu and down at S∈{256,512};
the S≥256 stale-pack falsification in
receipts/2026-12-14-m1max-rsi1-envelope-sweep applies to the older
envpack_* series, not to the guN/downK builds verified here.

## Harness change

`session_wide_block.py` and `verify_batch_k.py` pick
`envpack_downK{S}` ahead of `down{S}`/`envpack_down{S}` and probe the
down input width (512 then 2048) instead of assuming the padded
surface. `QWEN4_DOWN_PACK=<dir>` pins one pack for A/B legs; the
fp16-domain silu*mul store into the mapped input is unchanged
(`iv[:, :512]` writes the whole downK input).
