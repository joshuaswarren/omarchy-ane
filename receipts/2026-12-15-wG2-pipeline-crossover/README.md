# ane-stream 3-arm bench: double-buffered pipeline vs classic vs zero-copy

`tools/ane-stream.c` (already in main) times three ways to feed one program:
classic copy-in/copy-out, zero-copy shared surfaces, and a double-buffered
pipeline (second CPU thread fills src N+1 while the ANE execs N). Every file
here is one unedited capture of a single run, in the fixed arm order
classic → zero-copy → pipeline.

## What was measured

| capture | host / silicon | program | requests |
|---|---|---|---|
| stream-attnkt-s42, -s1337 | jw16, M1 Max (h14) | island-attn-a-kt program-0 (2 srcs ~2.3 MB, dst 4.6 MB) | 300/seed |
| stream-matvec-s42 | jw16, M1 Max (h14) | h13-anec/matvec program-0 (32 KB in/out) | 500 |
| stream-k01-s42, -s1337 | jwm1 (h13) | w73-kit h13-prefix/tst/k01.anec (16 KB in/out) | 500/seed |
| stream-add-h13-s42 | jwm1 (h13) | coreglass h13-anec/add program-0 (2×16 KB src, 16 KB dst) | 500 |

Build/run (any host with libane + a signed .anec):
`make -C tools ane-stream` then `./tools/ane-stream <program.anec> <n> <seed>`.

## Numbers (each delta vs the named baseline's own wall)

Exec-heavy regime (attnkt, exec ≈ 3.6 ms, fill+send ≈ 0.35 ms):
- seed 42: pipeline 4.499 ms vs classic 4.876 (−7.7% wall), vs zero-copy 4.594 (−2.1%)
- seed 1337: pipeline 4.346 ms vs classic 4.821 (−9.9%), vs zero-copy 4.632 (−6.2%)

Micro regime (exec ≤ 0.1 ms, fill ≈ 2–4 µs):
- k01 s42: pipeline 0.078 vs zero-copy 0.050 → +56.3% slower
- k01 s1337: 0.073 vs 0.059 → +24.5% slower
- matvec s42: 0.139 vs 0.111 → +25.2% slower
- add s42: 0.065 vs 0.039 → +68.9% slower

Parity: digest-identical outputs on every capture (300/300 and 500/500 per arm).

Caveats: one pass per seed, fixed arm order, no interleaving — this is not an
ABBA. Seed-to-seed spread is real (zc-vs-classic ranges −13.3% to +13.6% across
these files), so the −2.1% attn seed-42 figure is inside noise; the −6.2%
seed-1337 figure is the stronger signal. All six captures come from the same
ane-stream build (sha256
71d3003a075d2aab827ae5acfdbc36d095c00bfbdf68c85e18a1d07ee4ad4767 — classic/zc
walls include fill). The two regimes also differ in input size (~2.3 MB vs
16–32 KB), so the data below cannot separate exec-time effects from input-size
effects.

Programs (not vendored here; host paths): attnkt = parakeet-1 bundle
island-attn-a-kt/program-0.anec; k01 = jwm1 scratch w73-kit
h13-prefix/tst/k01.anec; matvec = w70-rsi1 copy of coreglass
h13-anec/matvec/program-0.anec; add = coreglass h13-anec/add/program-0.anec.

## The law (hypothesis, per w71 review)

Pipeline wall ≈ exec + read with fill overlapped. Gain = fill+send hidden
(0.35 ms/req on attnkt; 2–7 µs on micro). Cost = pipeline exec inflation plus
handoff (~15–40 µs observed on micro, +0.18 ms exec on attnkt s42). So the
crossover hypothesis is **fill+send saved vs exec/handoff inflation** — not
"exec >> fill+read". On this data pipeline wins only in the exec-heavy regime
and loses 25–69% at micro-exec; where exactly it crosses (and whether exec
time or buffer size drives it) is unmeasured — needs a buffer-size sweep at
fixed exec.

Guides #803 pipelined dispatch routing: pipeline only when measured fill+send
clearly exceeds the per-request handoff inflation.
