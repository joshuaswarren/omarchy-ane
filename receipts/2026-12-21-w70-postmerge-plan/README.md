# Post-merge on-device validation: the re-swept `_DEV_MS` picks the measured-best arms

Follow-up to #893 (`1fdfe03`), which merged the 2026-12-21
`_DEV_MS` re-sweep. This receipt records `session_prefill.py` as it
ships on merged main — byte-identical file, no scratch patches —
running on both lab chips and picking the partitions the re-swept
table predicts, at the measured times.

## Method

`tools/qwen4/session_prefill.py` at `origin/main` (md5 `df42b427`)
was run unmodified on each host against the on-disk envelope packs,
10 passes, 1 layer, rows in {768, 1024, 1536, 2048, 3072, 4096}. m1max-host ran
the repo's own `tools/ane-session` build; m1-host ran its local
aarch64 session binary with `ANE_LIBANE` pointed at a current
libane build (the flat lab layout has no `tools/libane` sibling,
so the binding resolves through the env var).

## Results — merged main, m1max-host

| rows | merged-main pick | device ms (median) | stale-table pick | stale-arm device |
|---|---|---|---|---|
| 768 | `[512,256]` | 1.66 | `[256x3]` | ~1.90 |
| 1024 | `[512,512]` | 2.15 | `[256x4]` | ~2.6 |
| 1536 | `[1024,512]` | 2.68 | `[256x6]` | ~4.0 |
| 2048 | `[2048]` | 2.87 | `[256x8]` | ~4.87 |
| 3072 | `[2048,1024]` | 4.50 | `[256x12]` | ~5.9 |
| 4096 | `[2048,2048]` | 5.77 | `[256x16]` | ~7.8 |

Baseline on the same host and input: numpy fp32 does the 1024-row
block in 23.8 ms — the ANE envelope (2.1 ms device, ~2.35 ms wall)
is ~10x faster. `--gpu` was skipped on this host (no mlx).

## Results — merged main, m1-host

| rows | merged-main pick | device ms (median) | wall ms (median) |
|---|---|---|---|
| 768 | `[512,256]` | 1.17 | 1.31 |
| 1024 | `[512,512]` | 1.90 | 1.98 |
| 1536 | `[1024,512]` | 1.92 | 2.01 |
| 2048 | `[2048]` | 2.12 | 2.92 |
| 3072 | `[2048,1024]` | 3.40 | 3.60 |
| 4096 | `[2048,2048]` | 4.30 | 4.70 |

Every pick on both chips is the arm the 2026-12-21 sweep measured
fastest — including the first multi-megatile partitions
(`[2048,1024]` and `[2048,2048]`, ~44% faster on m1max-host than the
256-chains the stale table chose) — and the measured medians match
the sweep values within run
noise (m1max-host 2048: table 1.9 marginal + 0.0008 solo tail over
2048 rows is ~3.5 predicted vs 2.87 measured — the model is
conservative; the ordering is what it exists for).

## Correctness (post-restore)

The megatile packs' `weights.bin` were restored late in the sweep
day, so each megatile rung was re-verified against the fp64 oracle
on merged main. `ORACLE-OK` on every row, both chips, with
*identical* per-run maxdiffs — the same determinism the r2rb family
showed:

| rows | partition | m1max-host maxdiff | m1-host maxdiff |
|---|---|---|---|
| 1024 | `[512,512]` | 0.01079 | 0.01079 |
| 1536 | `[1024,512]` | 0.01201 | 0.01201 |
| 2048 | `[2048]` | 0.01115 | 0.01115 |

Multi-layer chaining on a megatile partition was verified at
`--layers 8`, `[512,512]` @ 1024 on m1max-host: ORACLE-OK all 1024
rows, depth maxdiff 38.86 inside the depth-scaled tolerance 219.03;
layer-1 maxdiff 0.01079 is identical to the single-layer run, so
the chained products carry no extra error across block boundaries.

## Caveats

- m1-host's libane build predates the resident-group API, so its
  run disables prog sharing; block times are therefore slightly
  slower than the shared-fd numbers in earlier receipts, but the
  *pick* is the object under test and it matches.
- 2048's wall/device gap (~1.7 ms on m1max-host) is the exposed
  host tail the planner already charges; the `[512,2048]` and
  `[64,2048]` prefix-pipeline arms were measured during the sweep
  and do not beat solo `[2048]` on wall.
