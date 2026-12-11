# H18 (t8152) batched shared-expert prefill — S-row amortization of the ~300us doorbell, m6

Follow-up to the resident residency work (#734): a single-token
PROCEDURE_CALL on this firmware costs ~300us regardless of batching
(`calln` ladder n=1..16: 366->300us/call, ~15% max — the wall is
per-command firmware processing, not host round-trips). The only in-call
lever is rows: the H18 matmul envelope admits `x[S,K]` with S in
{1, 2, 8, 64}. Each call then carries S tokens through the same 48-call
shexp layer, and the ack floor amortizes linearly.

## Result

48 real packs per S (full shared-expert FFN layer, layer 0), dual-ANE
`ENGINES=0,1`, fake/random weights (`fakeshexp-npy`), verified
end-to-end vs the fp64 numpy reference:

| rows/call S | ms/layer p50 | tok/s @ 40 layers | vs SME2 12.72 |
|-------------|--------------|-------------------|----------------|
| 1           | 8.571        | 2.92              | 0.23x          |
| 2           | 8.528        | 5.86              | 0.46x          |
| 8           | 8.466        | **23.6**          | **1.85x**      |
| 8 (wide tiles, 6 calls) | 1.641-1.861 | **107-122** | **9.6x** |
| 64          | ~700us/call, all-zero output | — | see below |

- Layer time is **flat in S** (8.57 -> 8.47 ms): the ~300us/call
  firmware-ack floor dominates completely; rows ride free. tok/s scales
  linearly in S while it holds.
- Single-engine S=8: 18.048 ms/layer -> 11.08 tok/s.
- S=8 correctness: `rel_l2 = 9.15e-4` vs fp64 reference
  (`--verify`), vs 0.0025 measured earlier for the S=1 pipeline.
- Clean dmesg across all runs; engines healthy after (post-bench
  call 262us, digest `b93a0c83ce3b6325`).
- Crossover vs SME2 sits at S ~4-5 (not in the envelope); S=8 is the
  smallest legal batch that wins.

## Wide tiles: the envelope also covers K, N in {256, 512, 1024}

mil-hwxc's parity envelope is not just rows — the reduction (K) and
column (N) dims each admit 256, 512 or 1024. Verified per-geometry on
eng1 (identity-W probes, output exact to 7.6e-6):

- `[8,256] x [512,256]` -> y[8,512]: 319us
- `[8,512] x [512,512]` -> y[8,512]: 414us
- `[8,512] x [1024,512]` -> y[8,1024]: 520us
- `[8,1024] x [512,1024]` -> y[8,512]: ~310us steady

That folds the whole shexp layer into **6 PROCEDURE_CALLs** (gate/up:
2 accumulating K-tiles each of `[8,1024]x[512,1024]`; down: 2 disjoint
N-tiles of `[8,512]x[512,1024]`), spec-driven via the `tiles` map in
`tools/ane_shexp_build.py`/`tools/ane_shexp_layer.py`:

- Dual-ANE S=8 wide: **layer p50 = 1.641 ms -> 121.8 tok/s**
  (re-run through the repo tool: 1.861 ms -> 107.5 tok/s;
  `rel_l2 = 9.05e-4` vs fp64). Single-engine: 2.702 ms -> 74.0 tok/s.
- 9.6x SME2's 12.72 tok/s. The ~300us ack floor is unchanged; each
  doorbell now carries 16-32x the MACs.
- **Batch-1 decode wins too**: the same 6-call topology at S=1 gives
  layer p50 = 1.309-1.322 ms -> **18.9-19.1 tok/s dual-ANE** —
  1.49x SME2 on single-token decode (`rel_l2 = 8.68e-4`).
  Single-engine S=1 wide: 2.228 ms -> 11.22 tok/s.

## Environment

- Host: m6 (`7.3.0-m6-union+`), boot id `8dbd8723`, driver `ane_h18`
  cap-64 build sha256 `2c109470` on both engines (`419600000.ane`,
  `481600000.ane`), `max_resident=64`; amdgpu unbound during the runs.
- Packs: `tools/ane_shexp_build.py --rows S` -> mil-hwxc
  (`~/scratch/mil-hwxc` on the host, jw16 build) `--target H18 --format hwx`,
  folded by `tools/hwx2anep.py --h18g --iova-base <16MiB window>`.
- Bench: `tools/ane_shexp_layer.py --spec spec-q4sx<S>.json
  --engines 0,1 --rounds 10`; verify adds `--npy ... --verify`.
- calln control: same q4sx tile, n=1..16 -> 366..300us/call, digests
  identical (`calln` count arg is hex-parsed: `10` = 16).

## Anomaly: S=64 is a silent no-op

The S=64 pack retains, acks PROCEDURE_CALLs (~700us), and posts finishes
— but writes **zero bytes anywhere in the 1 MiB output surface** under
both dense and 16KiB-pitch-strided input layouts. Byte-diff vs the
working S=8 stream (257 bytes, 49 clusters) shows only dim constants —
except one structural change at the tail descriptor (stream offset
0x4208): the 64-row stream emits a `0x8004xxxx`-family task descriptor
(`0x80049240`, plus 0x90/0x82 fields upstream at 0x41e4-0x4204) where
the 1/2/8-row streams emit `0x80021241` — the word `--h18g` retargets
to `0x80021242` in the working packs. The 64-row program is a different
task class the resident path acks but does not execute. Per the
mil-hwxc CHANGELOG the stream is byte-parity with Apple's compiler
output for M=64, so the encoding is correct-by-construction; driving it
needs whatever submission path that descriptor class expects.
(An earlier reading reported a `0x40920480` dispatch opcode — that was
a nibble-aligned hex artifact, not a word-aligned dword; word-level
search finds it nowhere.) Fixing it would unlock ~90+ tok/s aggregate
prefill on top of the wide-tile topology; deferred to stream forensics.

## Prior context

- macOS multi-op bundles in the ane-linux-experiments corpus
  (island-attn-a-kt, t6001 receipts) split ops into separate programs
  ordered by `dispatch_plan` — caller-side chaining, no in-stream
  multi-op precedent found.
