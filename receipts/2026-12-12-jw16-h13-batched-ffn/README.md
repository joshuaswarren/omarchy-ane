# H13 (T6001) batched multi-layer FFN: envelope packs at S=144

jw16 `accel0`, H13 / T6001, `flock /var/tmp/ane-run.lock`. Combines the
#749 multi-block chaining result with the #750/#752 S-batch idea one
level up: whole-FFN envelope programs
(`envpack_guN<S>` = x[S,2048] @ [gate;up][1024,2048]^T -> [S,1024],
`envpack_downK<S>` = x[S,512] @ down[2048,512]^T -> [S,2048]), host
fp32 silu*mul bridge, iterated over 4- and 8-layer stacks, measured
against the S=1 unchained `session_mlp.py --no-link` baseline.

## Result

| run | wall | per-token | parity |
|---|---|---|---|
| baseline S=1 unchained, 4 blocks | 14.46 ms | ~3.6 ms/tok | (n/a — reference path) |
| baseline S=1 unchained, 8 blocks | 40.52 ms | ~5.1 ms/tok | |
| **S=144 batched FFN, 4 layers** | **1.4 ms/layer** | **0.010 ms/tok (~99k tok/s)** | ORACLE-OK (tol-scaled, 144 rows) |
| **S=144 batched FFN, 8 layers** | **1.4 ms/layer** | **0.010 ms/tok (~104k tok/s)** | ORACLE-OK |
| block_direct S=144 single block | 1.23 ms | 8.5 us/tok | PARITY-OK maxdiff 0.009 vs fp64 |

## S-ladder vs CPU numpy fp32 (matched, same host/run)

Envelope packs generated at S=144/256/512 (all 1-program
`apple-parity-matvec`); each `--rows` ran 4-layer stacks with
`--oracle` + `--cpu` in the same invocation:

| S | ANE wall/layer | ANE tok/s | CPU fp32 block | ANE vs CPU |
|---|---|---|---|---|
| 144 | 1.2 ms | ~120k | 31.7 ms | ~26x |
| 256 | 1.57 ms | ~163k | 32.8 ms | ~21x |
| 512 | 1.76 ms | ~291k | 34.8 ms | ~20x |
| 1024 | 4.2 ms/layer (8L) | ~245k | — | — |
| 2048 | 8.7 ms/layer (8L) | ~235k | — | — |

All six sizes (144/256/512/1024/2048 + the 144 pair) compile to
1-program `apple-parity-matvec` packs and pass the fp64 oracle at
8 layers (S=1024 maxdiff 38.9 / tol 219; S=2048 maxdiff 134.9 /
tol 843). Throughput peaks near S=512: beyond it the host silu*mul
bridge and surface traffic grow linearly while the evals saturate.

All ORACLE-OK (fp64 iterated reference, depth-scaled tolerance).
jw16 GPUs were left untouched, so the CPU row is the honest host
baseline; MLX-GPU numbers were not taken on this host.

The S-ladder numbers come from a separate matched `--cpu` invocation
and carry ~15% run-to-run spread against Table 1 (S=144 4-layer reads
1.4 ms/layer above, 1.2 ms/layer here — thermal/jitter, not a
different configuration). The ~350x headline deliberately uses Table
1's slower 1.4 ms / ~99k tok/s figure.

## H14 cross-verify: compile-time negative

H14's decoded matvec envelope is far narrower than H13's — the
compiler rejects the FFN geometries outright (`mil-hwxc --target H14`
on the same MIL): rows {1,2,8,64} only, and (reduction, columns)
admitted pairs exclude guN's (2048,1024) and downK's (512,2048) —
only rows=64 at (2048,2048)/(4096,2048) is extra. The batched-FFN
transfer target on H14 would need either a different kernel family
or new envelope captures; measured, not assumed.

Combined batch+resident-eval throughput is ~350x the S=1 unchained
per-token baseline — far over the +15% bar. Per-layer wall is flat
across layers (device ~1.0 ms evals dominate; the host silu*mul bridge
hides inside the ~1.4 ms).

## The S=8 row-batch FFN does NOT transfer — encoder floor

The literal ask (S=8 batched multi-block FFN) cannot be built on H13
with this compiler; measured, not assumed:

- `guN`/`downK` envelope synthesis only engages `apple-parity-matvec`
  (1 program) at **S>=144** — the smallest ENVELOPE_ROWS size. S=8/16/32
  and S=64 all fall back to slicer output (448/896/1792 and
  32/64/128-program packs respectively; a pack whose manifest lists
  >1 program is rejected by the envelope driver by design).
- On-device `silu` cannot batch at all: `h13.unary-outside-envelope` —
  the captured LUT unary geometries are CHW (64,1,1)/(512,1,1) only, so
  `[8,512]` is rejected at compile time. The envelope path does
  silu*mul on the host anyway, so this is not a perf loss.
- S=8 *per-row* chains (`session_prefill --rows 8 --no-envelope`,
  160 PLAN-wired programs, byte-identical anec dedup) run ORACLE-OK
  but rows serialize on the single queue: ~2.8 ms/token — no gain
  over S=1 chained. Session-level row batching is not kernel-level
  batching.

So S=8's row-batching win (#752, ~8x on a single matvec) stays a
single-op result; the FFN-level batched throughput lands at S>=144
where the whole block collapses to two evals.

## Deep-stack scaling (16 & 24 layers)

The envelope fast path holds flat per-layer wall through transformer-scale
depth — the resident program set does not grow (anec dedup), so N layers
cost exactly N x one layer:

| run | wall/layer | tok/s | parity |
|---|---|---|---|
| S=256 x 16 layers | ~2.0 ms | ~127k | ORACLE-OK (maxdiff 0.93, tol 3.03) |
| S=256 x 24 layers | ~2.05 ms | ~125k | ORACLE-OK (maxdiff 0.88, tol 3.03) |
| S=512 x 16 layers | ~1.8 ms | ~284k | ORACLE-OK (maxdiff 301, depth-scaled tol 2764) |

CPU fp32 at S=256 was 59.0 ms/block in the same invocation (~29x).
Stamps: /tmp/sp256_l16.json, /tmp/sp256_l24.json, /tmp/sp512_l16.json.

### Tolerance basis (exact formula)

Layer-1 gate is a fixed 0.03 absolute max-diff against the fp64
oracle — the per-block correctness proof. At depth >1 the column
labeled "depth-scaled tol" is `0.03 + 3.0 x spread16`, where
`spread16 = max|oracle16 - oracle16b|`: the spread between two
honest fp16 chain flavors (products-rounded vs additionally
gate/up+bridge-rounded) on the same input. The renormed feedback
chain amplifies rounding chaotically at depth, so no fixed bound
discriminates implementations — the driver instead proves the
device lands inside the fp16 family it belongs to, bounded by 3x
that family's own intra-flavor spread. S=256 hits spread16 = 1.0
at both 16 and 24 layers on this input (tol 3.03); S=512 at 16
layers has spread16 ~ 921 -> tol 2764 (intended, not a decimal
slip: the family itself diverges ~921 at that depth and the
device's 301 sits inside it); S=1024 x 8: spread16 ~ 73 ->
tol 219.

## Driver bug fixed en route (scratch driver, not in tree)

`session_prefill.py`'s `guexec`/`dnexec` returned `Prog.exec_only()`
(None) in direct-surface mode and crashed `dev += None` on the first
envelope layer. Patched locally to time the exec and return seconds.
`block_direct.py` (same Prog class) was unaffected — it measures
around the calls. The fix is in jw16 scratch; if session_prefill.py
lands in-tree later the two-line hunk should go with it.

## Envelope pack recipe (previously undocumented)

`weights.bin`: 88-byte header, subheader `struct.pack_into("<IIQQ",
h, 64, 0xDEADBEEF, 0, nbytes, 88)`, fp16 payload at 88; the MIL
`BLOBFILE(offset=64)` points at the *subheader*, not the payload.
One weights file per tensor (`wg.bin`/`wu.bin`/`wd.bin`) — the format
has no multi-blob table. `gen.sh` emits and compiles both packs.

## Provenance / environment

- Host: jw16 T6001 (H13), `/dev/accel/accel0`, lock held per run;
  B60/5060 Ti GPUs untouched, dmesg clean after all runs.
- `mil-hwxc` w7W-par2-mhc build (`apple-parity-matvec` encoder).
- `ane-session` w7z-plan build (PLAN verb), `libane` w7z-plan.
- Weights: `~/qwen4-ane/{gate,up,down}.npy` fp32 reference;
  oracle = iterated fp64 `Wd @ (silu(Wg x) * (Wu x))` per layer.
- Deterministic inputs (`np.random.default_rng(5)`/`(11)`), warm
  passes counted separately (stamps JSONs preserved under /tmp).

Raw stdout excerpts: see stamps /tmp/sp144_l4.json,
/tmp/sp144_l8.json, /tmp/sm1_nolink_b{4,8}.json on jw16.
