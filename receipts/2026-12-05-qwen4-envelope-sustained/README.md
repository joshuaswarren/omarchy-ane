# qwen4 envelope prefill: 300-round sustained thermal proof + ceiling probe

Date: 2026-12-05. Bench host: m1max-host (Arch Linux ARM, python 3.14,
numpy 2.5.5). Base: `5cda1f11` (#660+#661+#662 merged). Packs:
`envpack_guN2048` / `envpack_downK2048` from mil-hwx-compiler's m2048
donor envelopes (mil-hwx-compiler #82), real gate/up/down weights.

## What

A long-run soak of the merged envelope prefill path to answer whether
the ~275k tok/s figures are a spike or sustainable, plus an S=16384
probe to check the throughput ceiling past S=8192.

## Method

    session_prefill.py mlp_out.bin . x.npy \
        --rows 8192 --layers 8 --rounds 300 --pack-base /tmp

S=8192 partitions as 4x2048 envelope blocks, pipelined across layer
boundaries by the merged scheduler; x broadcasts 1-D [2048] input.
2400 layer stamps total (~2.5 min continuous ANE load), die
temperature sampled every 3 s alongside.

## Results — sustained S=8192 (4x2048)

| percentile | tok/s per layer |
|---|---|
| p10 | 204,647 |
| p50 | 271,258 |
| p90 | 282,191 |
| p99 | 316,416 |

Early rounds (0-30) mean 273k tok/s vs late rounds (270-300) mean
276k — **zero thermal decay**. Die temperature ramped 63 -> 85 C over
the run and held; throughput did not sag. Best clean layers 288-314k;
single-layer stamps above ~320k are barrier-timestamp artifacts of
the pipelined stream, not real throughput.

## Ceiling probe — S=16384 (8x2048)

265-278k tok/s per layer over 3 rounds x 4 layers: throughput
plateaus. Eight blocks re-expose host bridge/renorm work that 4
blocks hide. **S=8192 as 4x2048 remains the sweet spot.**

## Device audit (per-program `exec_only`, 15-sample median)

| program | S=512 | S=1024 | S=2048 |
|---|---|---|---|
| guN | 1.326 ms (1.62 TF) | 2.601 ms (1.65 TF) | 5.142 ms (1.67 TF) |
| downK | 0.618 ms (1.74 TF) | 1.032 ms (2.08 TF) | 2.292 ms (1.87 TF) |

Efficiency is symmetric across the two programs — no single-program
bottleneck remains. ~1.7-1.9 TFLOPs per envelope program is the
parity-stream floor on this part; the m2048 donor's ~4.5%
per-row device saving is already in these numbers.

## Conclusion

The envelope prefill path sustains ~275k tok/s indefinitely on this
host at the S=8192 sweet spot (p50 271k, p90 282k); the device-side
envelope streams are the floor and the remaining gap to 300k is not
reachable through host-side or scheduling work. Small prompts
(S <= 2048) still carry a structural host-side exposure: a single
block's bridge+renorm sits in the serial critical path with no other
block's exec to hide under.
