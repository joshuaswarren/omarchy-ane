# ane-stream pipe3 arm: three-stage pipeline vs zero-copy

`tools/ane-stream.c` (wG2/pipe3-stage @ b9af62a4+) adds a `d` arm: a third
buffer set plus a dedicated exec thread so digest-read(N-1) overlaps
exec(N) - the 2-stage pipeline hides fill but serializes read after exec.

## Numbers (per-run deltas, interleaved zpd/pdz)

jw16 M1 Max, island-attn-a-kt (exec ~3.6ms, read ~0.75ms), 200 req x4:
- pipe3 vs zero-copy: **+15.9..+21.3%** every run
- pipe3 vs 2-stage pipeline: +7.4..+18.9%

jwm1 h13, island-attn-a-kt (exec ~2.2ms, read ~0.85ms), 200 req x8
(two interleaved blocks, drift <2pt):
- pipe3 vs zero-copy: **+20.8..+28.9%** every run
- pipe3 vs 2-stage: +4.5..+27.4%

jwm1 h13, 07-runtime-matmul-64 (exec ~0.06-0.10ms), 300 req x4:
- pipe3 vs zero-copy: **-40.5..-43.3%** (honest negative: read-hiding
  can't recover the extra submit+handoff at micro exec; same crossover
  regime as the 2-stage arm)

Parity: digest-identical every run (200/200 and 300/300 all arms).

## When to use it

pipe3 wins wherever exec >> read (the same exec-heavy regime where the
2-stage arm wins, but roughly doubles the gain by hiding read too).
At micro-exec both pipeline variants lose to zero-copy - dispatch
routing should stay zc there (crossover per #806).

Build: `make -C tools ane-stream`; run: `./ane-stream <prog.anec> <n>
<seed> <order>` where order is any 3 distinct letters from czpd
(c=classic, z=zero-copy, p=2-stage, d=3-stage).
