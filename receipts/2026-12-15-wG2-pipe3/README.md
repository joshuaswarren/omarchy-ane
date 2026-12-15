# ane-stream pipe3 arm: three-stage pipeline vs zero-copy

`tools/ane-stream.c` (wG2/pipe3-stage @ e2a07cba) adds a `d` arm: a third
buffer set plus a dedicated exec thread so digest-read(N-1) overlaps
exec(N) - the 2-stage pipeline hides fill but serializes read after exec.

## Numbers (interleaved zpd/pdz, each delta vs zero-copy wall)

jw16 M1 Max, island-attn-a-kt (exec ~3.6ms, read ~0.75ms), 200 req x4:
- pipe3 3.652..3.972 vs zc 4.551..4.714 = +18.5..+22.3% every run
- pipe3 vs 2-stage pipeline (exec+read serial): +13.8..+16.3%

jwm1 h13, island-attn-a-kt (exec ~2.2ms, read ~0.85ms), 200 req x4:
- pipe3 2.422..2.555 vs zc 3.249..3.432 = +21.4..+28.9% every run
- pipe3 vs 2-stage: +19.4..+27.4%

jwm1 h13, 07-runtime-matmul-64 (exec ~0.06-0.10ms), 300 req x2:
- pipe3 0.086/0.107 vs zc 0.060/0.076 = -30%..-43% (honest negative:
  read-hiding can't recover the extra submit+handoff at micro exec;
  same crossover regime as the 2-stage arm)

Parity: digest-identical every run (200/200 and 300/300 all arms).

## When to use it

pipe3 wins wherever exec >> read (the same exec-heavy regime where the
2-stage arm wins, but roughly doubles the gain by hiding read too).
At micro-exec both pipeline variants lose to zero-copy - dispatch
routing should stay zc there (crossover per #806).

Build: `make -C tools ane-stream`; run: `./ane-stream <prog.anec> <n>
<seed> <order>` where order is any 3 distinct letters from czpd
(c=classic, z=zero-copy, p=2-stage, d=3-stage).
