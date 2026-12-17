# Pipelined ANE submission on a base M1 (T8103): slower than zero-copy on micro-exec programs

Falsification-style receipt. The M1 Max matvec runs in omarchy-ane#806 found the two-stage
pipeline 27.9 to 39.8% slower than zero-copy. Does that hold on a base M1, and for the
three-stage pipeline? It does, and the margin is larger on the smaller program.

## Method

`tools/ane-stream` at origin/main 9765e6b4, built on the host (aarch64, `ane` driver,
`/dev/accel/accel0`). Programs: `fixtures/h13-anec/matvec` and `fixtures/h13-anec/add`. 2000
requests per arm, seeds 42 and 1337, eight arm orders per program and seed so that zero-copy
(`z`) and the three-stage pipeline (`d`, "pipe3") each lead equally often. 32 runs, run through
the idle-guard queue (row tagged `holds-ane-lock`). `run-crossover.sh` is the exact driver and
`analyze.py` the exact reduction; `out/` holds every raw run file.

Every arm's digests were compared with the stuck-surface check built into `ane-stream`; all 32
runs exited 0 and every parity line read N/N.

## Result

Wall time per request, ratio to zero-copy within the same run (median, min to max).

| program | zero-copy | classic | pipeline (2-stage) | pipe3 (3-stage) |
|---|---|---|---|---|
| matvec | 0.066 ms | 1.030 (0.955 to 1.095), n=8 | 1.340 (1.243 to 1.469), n=8 | **1.217** (1.134 to 1.426), n=16 |
| add | 0.040 ms | 1.069 (0.833 to 1.344), n=8 | 1.729 (1.595 to 2.030), n=8 | **1.679** (1.422 to 2.156), n=16 |

A ratio above 1 is slower than zero-copy. pipe3 is 21.7% slower on matvec and 67.9% slower on
add. Order does not explain it: pipe3 ratio when `z` ran first 1.208 (matvec) and 1.699 (add),
when `d` ran first 1.221 and 1.679.

## Prediction against outcome

Predicted before the run: pipe3 15 to 45% slower than zero-copy on both programs, parity N/N.
matvec landed inside that band. add did not (67.9%), same sign but outside the band. The
falsifier, pipe3 faster than zero-copy on either program, did not occur.

## Limits

- `ane-stream` prints times to 0.001 ms. At 0.040 ms the add arm resolves about 2.5% per tick,
  so the min/max spread on add is partly quantization. The medians over 16 runs are the usable
  figure.
- These are micro-exec programs (execute about 0.05 ms). Nothing here speaks to large programs,
  where the pipeline's overlap has more to hide.
- One chip, one boot, one program shape per row. The runs span about a minute, so this covers
  arm order, not slow drift.
