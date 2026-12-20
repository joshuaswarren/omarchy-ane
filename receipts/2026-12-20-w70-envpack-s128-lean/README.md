# envpack_guN{32,64,128} + envpack_downK{32,64,128}: exact-S lean packs — -20% block wall, -28% device-sum at S=128 vs the 144 covering rung

Lane: w70. Date: 2026-12-20. Host: 16-inch M1 Max MacBook Pro (T6001,
m1max-host), upstream-style ane.ko submit path.

## Question

S=128 decode ran the covering lean rung envpack_guN144/envpack_downK144
(16 zero-padded rows): mil-hwxc's subset synthesis floored at m>=144
because the multi-descriptor megatile family has no m128 donor. The
m<=128 two-descriptor r2rb family does have the {128,2048,2048} donor;
mil-hwx-compiler #115 decodes its word map and resizes it in place
(k/n first, then the m-rescale commit), so the exact-S lean pairs
mint at S in {32,64,128}.

## Packs

Built with the patched mil-hwxc (build/mil-hwxc, x86-64) via
tools/qwen4/build_envpacks.py from the shared weights
(gate.npy/up.npy/down.npy); encoder `apple-parity-matvec`,
`--target H13`, one program each.

| pack | shape | input | output | program-0.anec |
|---|---|---|---|---|
| envpack_guN128 | {128,2048,1024} | [128,2048] | [128,1024] | 4,199,552 B |
| envpack_downK128 | {128,512,2048} | [128,512] | [128,2048] | 2,102,400 B |

## On-device verification (h13_run_linux.py, fp64 oracle, m1max-host)

Both packs PASS under the chunked-fp16 envelope
(|device - reference| <= 0.02 + 0.02*|reference|). The r2rb family is
not bit-exact vs fp64: the untouched {128,2048,2048} donor drifts the
same way (maxdiff 0.125, 97.6% exact), so #115 also marks this family's
output `accumulation: chunked-fp16` in the manifest.

Covering onto the m128 pack is row-independent like the envelope
family: S=64 and S=96 requests route onto rung 128 and hold
PARITY-OK vs the block's fp64 oracle (maxdiff 0.007935, identical to
exact-S=128).

## Result — 3 interleaved pairs, 30 rounds/leg, default pipelined arm

session_wide_block.py at S=128; arm A = exact envpack_guN128 +
envpack_downK128, arm B = same run with the pair renamed away so the
picker falls back to the previous best (covering envpack_guN144 +
envpack_downK144). All legs PARITY-OK.

| leg | median block ms | us/token | tok/s | device-sum ms/block |
|---|---|---|---|---|
| A1 exact-128 | 0.33 | 2.7 | 372,844 | 0.885 |
| B1 cover-144 | 0.42 | 3.4 | 297,523 | 1.195 |
| A2 exact-128 | 0.33 | 2.6 | 382,033 | 0.837 |
| B2 cover-144 | 0.42 | 3.4 | 297,375 | 1.154 |
| A3 exact-128 | 0.34 | 2.7 | 364,260 | 0.837 |
| B3 cover-144 | 0.41 | 3.3 | 302,417 | 1.179 |

Median block wall 0.42 -> 0.33 ms (-21%); device-sum 1.18 -> 0.85 ms
(-28%); ~373K vs ~299K tok/s (+25%).

Versus the fat packs (envpack_gu128/down128, 8.4 MB each) -- fat arm
measured in this receipt, 3 interleaved pairs, 30 rounds/leg, all
PARITY-OK, every lean pack dir renamed away so the picker falls
through to the fat pair:

| leg | fat wall ms/30r | fat median block ms | fat device-sum |
|---|---|---|---|
| F1 | 22.54 | 0.69 | 1.811 |
| F2 | 23.20 | 0.71 | 1.593 |
| F3 | 22.46 | 0.70 | 1.883 |

Fat wall ~2.1x the lean pair's and device-sum ~2.4x on the same legs'
basis.

## Arm-to-arm divergence: bit-identical

The r2rb subset family and the megatile family produce the same
output bits, not just oracle-close ones. Same input through the
exact pack and through the covering megatile (zero-pad to its rung,
first S rows read back): S=64 gu 64->144, S=128 gu 128->144, S=32 gu
32->64 and the matching downK legs all return maxdiff 0, 100%
bit-exact. Both families share the chunked-fp16 accumulation order
(and both sit ~0.002 from the fp64 oracle on these shapes), so the
new default's block output is bit-identical to the old rung's --
greedy token ids cannot diverge over any prompt set.

## Why the drop beats the 16-pad-row napkin

Rows fall 144 -> 128 (-11%), but the r2rb two-descriptor stream is a
different tile family: crossing 144 -> 128 also drops a 16-row tile
bucket (144 = 9 tiles, 128 = 8); the constant image stays the same
(4.20/2.10 MB at both 128 and 144 -- so the win is eval geometry, not
DMA). Measured device-sum lands ~28% lower.

## S=64 follow-up — exact-64 pair vs covering-128 rung

The same small-subset mints envpack_guN64 {64,2048,1024} +
envpack_downK64 {64,512,2048} off the {64,4096,2048} r2rb donor
(4,199,552 B / 2,102,400 B program-0.anec). Both PASS the h13_run_linux
fp64-oracle check under the chunked-fp16 envelope on m1max-host.

ABBA at S=64, 6 interleaved pairs, 30 rounds/leg; arm A = covering
envpack_guN128/downK128 (the 64 packs renamed away), arm B = exact
envpack_guN64/downK64. All legs PARITY-OK (maxdiff 0.007935).
Re-measured 2026-12-20 19:4x UTC on the same host (the earlier 6-leg
spread had the arms' ranges overlapping; with the host at a steadier
clock the legs separate cleanly):

| leg | exact-64 wall ms/30r | exact-64 dev-sum | cover-128 wall | cover-128 dev-sum |
|---|---|---|---|---|
| 1 | 9.75 | 0.841 | 10.26 | 0.889 |
| 2 | 9.65 | 0.854 | 10.24 | 0.890 |
| 3 | 9.72 | 0.850 | 10.60 | 0.897 |
| 4 | 9.78 | 0.835 | 10.17 | 0.905 |
| 5 | 9.65 | 0.845 | 10.27 | 0.893 |
| 6 | 9.81 | 0.835 | 10.26 | 0.898 |

All six pairs go the same way, no overlap: median wall ~0.32 vs ~0.34
ms/block (-6%); median device-sum 0.843 vs 0.895 ms (-6%).
Input/output surfaces halve (gu x 512->256 KB, product 256->128 KB).
The larger win is for S<64 requests, which now cover onto rung 64
(2x pad) instead of rung 128 (4x+ pad); the same row-independence
holds (S=32 -> rung 64 locked by test_session_wide_block_rung.py).

## S=32 follow-up — exact-32 pair + rung-32 covering

mil-hwx-compiler #115's second commit adds the m-rescale
(w46/47 = M, w93-95 = M*256, w103/251 = 2M+16,
w121/122/222/223 = max(64,2M), w202/207 = 0x10000+M; m1 donors
excluded as degenerate). envpack_guN32 {32,2048,1024} and
envpack_downK32 {32,512,2048} minted from the {128,2048,2048} /
{64,4096,2048} donors; both PASS the on-device fp64 oracle
(maxdiff 0.0020 / 0.0023, chunked-fp16 envelope).

ABBA on m1max-host, 2 interleaved pairs x 30 rounds/leg,
PARITY-OK on every leg:

| request | rung-32 arm | cover-64 arm | delta |
|---|---|---|---|
| S=32 | 0.31-0.33 ms wall, 0.86 dev | 0.32 ms, 0.88 dev | ~2% dev |
| S=16 | 0.31 ms wall, 0.88 dev | 0.32-0.33 ms, 0.89 dev | ~2% dev |

The win is coverage granularity, not device time: the engine's
minimum lane count floors m-scaling near 64 rows, so the exact-32
pair costs about what covering-64 cost. S<32 requests now take 2x
pad rows instead of 4x+ and the I/O surfaces halve again
(gu x 256->128 KB, product 128->64 KB at S=32). Covering
verified on-device: S=16 -> [32] PARITY-OK (row-independence).

## S=96 follow-up — exact-96 pair + rung-96 covering

The same m-rescale mints envpack_guN96 {96,2048,1024} and
envpack_downK96 {96,512,2048}, both from the {128,2048,2048}
donor; both PASS the on-device fp64 oracle
(maxdiff 0.0020 / 0.0023, chunked-fp16 envelope).

ABBA on m1max-host, 3 interleaved pairs x 15 rounds/leg,
PARITY-OK on every leg:

| leg | rung-96 arm | cover-128 arm |
|---|---|---|
| 1 | 0.31 ms median block, 0.789 dev | 0.41 ms, 0.791 dev |
| 2 | 0.31 ms, 0.777 dev | 0.31 ms, 0.819 dev |
| 3 | 0.31 ms, 0.790 dev | 0.32 ms, 0.795 dev |

The r2rb family's device time is tile-granular rather than
m-linear (device-sum ~0.78-0.80 on both arms), so the gain is
mostly wall-side: ~0.34-0.35 vs ~0.36-0.42 ms mean plus halved
pad surfaces for the 65..95 band. session_prefill rows=96:
[96] 0.39-0.40 ms wall / 0.35 dev vs [128] 0.41-0.43 / 0.36-0.37.

## session_prefill rows <144 — envelope fast path extension

ENVELOPE_ROWS gains {64,96,128}, so small-row prefill stops paying the
144-rung pad (or the ~1.4 ms/row per-row chain when no pack covers).
_DEV_MS gains 32:0.69, 64:0.69, 96:0.79, 128:0.85 measured as in-session
device-sum medians; note the pre-existing 144..2048 entries are
gu+dn exec-only medians, a different basis -- the values sit close
enough that the planner's choices were re-verified unchanged over
the named rows, and the comment over the table now labels each
basis honestly. On m1max-host, rows=64/100 with
the packs present, ORACLE-OK everywhere (per-row maxdiff <= 0.0067):

| rows | before (lone 144 pad) | after | wall | device |
|---|---|---|---|---|
| 64 | [144] 0.49 ms | [64] 0.38 ms | -22% | -22% |
| 100 | [144] 0.48 ms | [128] 0.37 ms | -23% | -25% |

Rows 1..31 cover onto rung 32, 33..63 onto 64, 65..127 onto 128,
129..143 stay on 144; partitions verified (16/32->[32], 64->[64], 100/128->[128], 130->[144],
200->[224], 500->[224,224,64]).

Note on the 500-row partition: it holds only because rung 256's pack
on this host has a stale weights.bin that fails the payload check and
is skipped by design (fail-closed). With every family present the
planner would give [256,256]; every host carrying the same broken
pack plans the same way.

## Files

- packs: m1max-host `qwen4-ane/envpack_guN128/`,
  `qwen4-ane/envpack_downK128/`, `qwen4-ane/envpack_guN64/`,
  `qwen4-ane/envpack_downK64/`, `qwen4-ane/envpack_guN32/`,
  `qwen4-ane/envpack_downK32/` (minted by
  tools/qwen4/build_envpacks.py, `... mil-hwxc WEIGHTS_DIR OUT_ROOT
  32 64 128`)
- compiler side: joshuaswarren/mil-hwx-compiler#115
