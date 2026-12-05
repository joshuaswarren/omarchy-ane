# Qwen4-35B-A3B hybrid ANE acceleration: runtime harness + probe battery (w7M)

What this tree contains: the runtime scripts, the persistent runner, the
binding patch and the probe battery behind the first verified Apple-Neural-
Engine numbers for real Qwen4-35B-A3B weights on Apple-silicon Linux
(16-inch M1 Max, T6001, in-tree ane.ko, /dev/accel/accel0), compiled with
the mil-hwx-compiler build-4515672 (Nov 28) H13 target.

## Verified headline (2026-12-04, 16-inch M1 Max MacBook Pro)

- The shared-expert MLP of layers.0 (gate/up 512x2048, down 2048x512, bf16
  weights fetched from the HF safetensors shards) compiled to 12 single-
  program H13 packages (4 K-chunks each for gate and up, 4 N-split programs
  for down) verifies numerically against a float64 reference at the fp16
  rounding floor: max abs diff gate 0.000716, up 0.000745, down 0.001424.
  The same floor holds through the Python binding path (persistent2.py,
  0.001424 end to end) after the dense-surface fix in binding_patched.py.
- Warmed steady-state device time (ane-run --repeat 40, 40-sample means):
  gate 0.284 ms + up 0.289 ms + down 0.271 ms = 0.85 ms per MLP on the ANE.
- The GPU comparison on the same host (mlx, same shapes): 1.52 ms/iter
  (earlier 2.0 ms spawn-shape measurement in gpu_abba.py). The ANE is
  ~1.8x faster than the GPU on the decode-shape dense MLP.
- The concurrent GPU+ANE overlap (matched 4-arm interleaved ABBA, both
  streams warmed, matched work): the 40-layer hybrid structure measures
  17.6 percent wall-time saving at the current tooling maturity (ane_loop
  spawn overhead dominates the ANE stream's wall; the persistent runner
  removes it - see the persistent bullet).
- The persistent in-process runner (no ane-run spawns; 12 programs resident
  through the libane Python binding): 1.867 ms per MLP pass wall including
  Python-side packing, 0.85 ms device time, numerics at the fp16 floor.

## H13 surface layout finding (binding_patched.py)

The H13 matvec surfaces are 64-byte channels with the values DENSE in the
first `logical` halves: the device reads the input and writes the output
densely. The earlier stride-32 value placement assumption produced outputs
that were mostly padding zeros; it only appeared to verify through ane-run
because the runner normalizes input files before DMA. Dense-in, dense-out
verifies at the fp16 floor (3.9e-4 maxdiff on a [512,512] fp16 matvec).

## Files

- run_chunks.py / run_w7.py: compile-stage helpers and the verified
  12-program MLP walk (the fp16-floor numerics gate).
- persistent2.py: the in-process persistent runner (PR 2 core).
- binding_patched.py: the sparse 64-byte-channel packing patch for the
  upstream Python binding (the upstream dense packing under-allocates the
  H13 surfaces 16x).
- gpu_abba.py / ane_loop.py / overlap2.py: the 4-arm interleaved ABBA
  overlap measurement.
- hybrid40.py: the 40-layer hybrid decode structure (the GPU routed
  experts + the ANE shared expert per layer, concurrent).
- probe4.py / probe11.py: the unit-vector matrix-recovery probes used to
  characterize the H13 constant-region/relocation numeric mismatch at the
  2048/8192-output shapes (the open issue behind the mil-hwx-compiler PR).
- session_prefill.py: PLAN-wired batched prefill driver -- S tokens run
  through S independent copies of the 20-program MLP block in chunked
  ane-session spans, every intra-block edge borrowed by per-row ANCP
  plan images. Verifies each row against the fp64 oracle and times the
  block against numpy/MLX baselines (see below).

## The open issue (the mil-hwx-compiler side)

The current mil-hwxc tip rejects the October blob-header format outright
and emits H13 packages whose constants the device computes differently
than the embedded bytes at the 2048/8192-output shapes (probe4.py recovers
the program's effective matrix M by unit-vector probing: M is
deterministic, linear within fp16 noise, exact on zero input, and matches
no window of the supplied weights). The build-4515672 compiler (Nov 28)
produces loadable, numerically-correct packages and is the working path
used here. The blob-header compatibility restore plus the
constant-region/relocation investigation (encodeMatvec's relocations at
0x74 + i*4, bindTasks, and the ane-run upload path) is the compiler-side
PR.

### Resolved: the K-split input window is shifted -32 channels

Unit-vector probing on jw16 (2026-12-04) found the concrete mechanism:
in packs mil-hwxc K-splits from one `[1,2048]` matmul, program i treats
input slot j as weight column `512*i + j - 32`. Its window
`[off-32, off+480)` is self-consistent (feeding it produces exact
partials), but program 0's slots 0..31 land on columns -32..-1 -- the
embedded constants there are amplified garbage -- and columns
2016..2047 are covered by no program. The packs are therefore
structurally unable to produce a real-weight product (prior bit-exact
receipts were transport-only).

`build_mlp_packs.py` sidesteps the split path: every matmul is compiled
as its own standalone `[1,512]x[512,512]` MIL (slot-0 stride-32 packing,
verified vs the October oracle recipe), and the pack dirs keep the
original manifest/program shape so `session_mlp.py` needs no changes.
`verify_mlp_parity.py` checks every stage against a real-weight oracle
on the ANE host; on jw16 all 12 matmuls sit at <=5e-4, the chained
end-to-end layer matches a stepwise on-device run bit-exact, and the
fp64-oracle maxabs is 0.014 (accumulated fp16).

Root cause, decoded 2026-12-05: the shipped packs' weights.bin carried a
legacy header-relative BLOBFILE payloadOffset (24 = right after the
subheader) which the resolver read as an absolute file offset, loading
the payload 64 bytes early -- a flat -32-element rotation of every
constant, hence the observed -32 column window. mil-hwxc #75 already
rejects such packages loudly (ane.model.legacy-relative-blob-offset);
the buggy packs predated it. mil-hwx-compiler#77 adds the regression
test pinning lane j = column 512i+j + the manifest slice offsets, and
fresh packs rebuilt at tip verify PARITY-OK on jw16 hardware.

## PLAN-wired multi-block chains

`session_mlp_plan.py` drives the same packs through ane-session's
`PLAN` command (#648): it emits one ANCP chain-plan image per MLP
block (all 20 programs, every $-intermediate and cross-pack seam as
plan-bound slots), PLAN derives the intra-block borrows, and the eight
block-boundary edges stay explicit LINKs. More than 12 blocks exceeds
the session name table (250), so the driver splits the chain into
<=12-block spans, one resident session per span, and carries each span
boundary's four down tiles over the host pipe once per round.

On jw16 (v2 packs, medians of interleaved arms): 4 blocks chain
5.73 ms vs 11.16 ms no-link (1.95x), 8 blocks 10.84 ms vs 28.76 ms
(2.65x), 16 blocks 21.69 ms chained (~1.35 ms/block; the no-link arm
cannot run past 12 blocks in one session). Output is bit-exact vs the
LINK-wired `session_mlp.py --chain` at 1 and 8 blocks, and the fp64
iterated oracle converges: 1 block maxabs 0.014, 4 blocks 0.0025, 8
and 16 blocks 0.00000 (fp16 reaches a fixed point).

    python3 session_mlp_plan.py tools/ane-session v2base x.npy \
        --blocks 16 --chain --oracle . --save-out out.f16

## Whole-projection envelope matvecs (dense S-token batch)

mil-hwxc's matmul parity envelope covers whole `{S,2048,2048}`
projections as single programs on dense `[S,2048]` fp16 surfaces --
the strided {512}-tile slicer never enters the picture. Padding the
Qwen4 projections onto 2048x2048 (gate+up row-concatenated into one
program, down K-padded) makes an entire S-token MLP block **two**
program evals with a host-side silu*mul bridge:

    x[S,2048] -> CALL gu<S>  -> gu[:, :512]=gate, [:512:1024]=up
    host       h = silu(g)*u -> xp[:, :512]
    xp        -> CALL down<S> -> y[S,2048]

`build_wide_packs.py` emits the packs; `session_wide_block.py` drives
them through ane-session CALLs and checks a real-weight fp64 oracle.

Verified on jw16 (medians, fp64 oracle):

| S | evals/block | wall ms/block | us/token | tok/s | path |
|---|-------------|---------------|----------|-------|------|
| 64 | 2 | 1.70 | 26.5 | 37,700 | envelope, session CALLs |
| 128 | 2 | 1.68-1.98 | 13-15 | ~70,000 | envelope, session CALLs |
| 256 | 2 | 1.31 | 5.1 | ~195,000 | subset, direct binding |
| 512 | 2 | 2.87 | 5.6 | ~178,000 | subset, direct binding |

The subset path pairs mil-hwx-compiler's envelope-subset synthesis
(#79/#80) -- guN<S> `{S,2048,1024}` at 4 MB and downK<S>
`{S,512,2048}` at 2 MB constants, replacing the 16 MB padded floor --
with `ane_direct.py`, a ctypes binding straight into libane that
drops the ~0.8-1.9 ms/block stdio-pipe CALL overhead. `block_direct.py`
drives it; both rows are PARITY-OK (maxdiff <= 0.017).

Same-block baselines on jw16 (fp32): GPU-MLX batched 7-15 us/token
(varies with clocks), CPU numpy 35-44 us/token, the strided
{512}-tile PLAN prefill ~1400 us/token. The envelope block is
~100x the strided path per token, decisively beats CPU, and with the
subset+binding path beats a warmed GPU-MLX outright.

Two surface families exist and cannot meet on-device: decoded
matmul/matvec templates use dense `[1,1,S,N]` planes; every decoded
elementwise op (and the synthesized strided matvec) uses 64B-lane
strided surfaces, and no repack program exists. The silu*mul and
column slicing therefore run on the host between CALLs (~0.5 ms at
S=128 -- the residual gap to the device-time floor).

Honest limits:

- ~0.6 ms per envelope eval is the padded-weight DMA stream, not
  compute; the subset synthesis cuts gate/up from 4x to 2x and down
  from 4x to 1x padding (6 MB total per block at any S>=144).
- Envelope rows {144..512} were a different multi-descriptor family
  whose interleave constants mis-packed until mil-hwx-compiler#78;
  the K-subset's per-tile sub-plane order is #80.
- `--matvec` uses dense `{64,1024,512}`/`{64,512,1024}` tiles (6
  evals per 64-row group, ~0.12 ms each): ~21 us/token flat at any S
  multiple of 64, the path that scales past S=128.
- Decode (S=1) stays on the strided path; envelope programs need
  rows>=16 to be useful.

    python3 session_wide_block.py tools/ane-session PACKS 128 \
        --weights .

    # subset packs (mil-hwx-compiler >= #80) through the direct binding:
    make -C libane libane.so
    python3 tools/qwen4/block_direct.py 256 30 \
        --weights . --pack-base /tmp

`build_envpacks.py MIL-HWXC WEIGHTS_DIR OUT_ROOT [S ...]` emits the
subset packs the fast path consumes (one apple-parity-matvec program
each; guN<S> is the fused gate|up [S,2048]x[1024,2048] eval, downK<S>
the [S,512]x[2048,512] down eval). ENVELOPE_ROWS covers
{144..512,1024,2048}: the m{640,768,1024,2048} donors are
mil-hwx-compiler >= #81/#82.

Measured on m1max-host (merged #660+#661, multi-block pipelined):

    S=512   2.15 ms dev / ~2.8 ms wall   ~183-219k tok/s
    S=2048  7.78 ms dev / 7.6-8.5 ms     ~241-271k (4x512)
    S=2048  7.43 ms dev / 8.1-9.2 ms     ~222-251k (1x2048, host tax
                                          exposed with one block)
    S=4096 14.86 ms dev / 13.9-16.6 ms   ~247-294k (2x2048)
    S=8192 29.78 ms dev / 28.8-31.8 ms   ~275-284k (4x2048)

The m2048 donors are ~4.5% device-cheaper per row than 512-blocks and
pay off once S >= 4096 pipelines them; at exactly S=2048 the 4x512
partition hides the host bridge better, so batching that whole 2048
prompt as a single block is a small wall regression. Device time is
~linear in rows -- ~275k tok/s is the device floor for this MLP pair.

`envelope_partition` picks the block split by measured wall time:
total device ms of the cover (per-family exec_only medians) plus the
host bridge+renorm tail of the trailing block -- a lone block pays
that tail on every real row, so multi-block covers win where their
device time is close. On m1max-host the model prefers 256/1024-row
blocks (cheapest device ms per row) and never needs more than
dev-linear scaling: the planner's picks measured -- S=2048 as
[256]x8 -> 7.1-7.5 ms wall ~273-287k tok/s (vs 8.1-9.2 ms as one
2048 block), S=1024 as [256]x4 -> 3.4-3.5 ms ~290-300k, S=4096 as
[256]x16 -> ~14 ms ~290k, S=8192 as [256]x32 -> ~29 ms ~281k.

## The single-engine baseline for the M6 dual-ANE A/B

A planned dual-ANE M6 experiment will A/B the gate/up engine split
against the single-engine numbers above, both arms through the
build-4515672 compiler.

## Batched prefill: S tokens through one PLAN-wired session

`session_prefill.py` runs S independent copies of the 20-program MLP
block in one ane-session: one ANCP plan image per row wires all 19
intra-block edges as borrows (S=8 -> 152 borrows; S=64 -> 1216 across
six 12-row session spans, under the 250-name table and 64-program plan
bound). Rows carry no seams -- each answers its four down tiles on the
wire.

    session_prefill.py ~/ane-session v2base xs8.npy --rows 8 \
        --rounds 10 --oracle . --cpu --gpu

Verified on jw16 (2026-12-05, dimension-true v2 packs): every row
matches the fp64 oracle (S=8 maxdiff <= 0.015, S=64 <= 0.021). Steady
rate ~1.4 ms/token (~700 tok/s) at S=8..64 -- linear, i.e. ~65 us per
program-eval dominates; the [512,512] fp16 tile math is sub-us. On
wall-clock this loses to the same S=8 block on CPU (~1 ms numpy fp32)
and on MLX/Vulkan GPU (~3 ms batched, ~0.6 ms/token sequential) at
this tile granularity -- the per-eval launch bound, not the math, is
the ceiling. Beating batched CPU/GPU needs multi-row kernels (wider
decoded envelopes), the same gap class as RMSNorm.

Why per-row copies rather than mil-hwxc's real batched pack
([S,2048]x[2048,512] -> 35 programs): its add programs consume whole
[S,512] partial planes (262144-byte tiles) while each (row,chunk)
matvec produces a [1,512] row (32768-byte tile). A LINK borrow
requires equal tile_bytes and the ANCP binding model carries no
sub-surface offset, so the batched adds cannot be plan-wired today --
closing that needs either offset bindings or a per-row add emission
mode in the compiler.

Pack provenance note: the mm_gate/mm_up/mm_down dirs under
~/qwen4-ane on jw16 are the pre-fix (legacy blob-offset) builds --
their program-i lanes decode as column 512i+j-32 and end-to-end runs
fail the oracle at ~200 maxabs. The verified packs are mm_*_v2
(rebuilt 2026-12-04); v2base/ symlinks them into the layout the
drivers expect.
