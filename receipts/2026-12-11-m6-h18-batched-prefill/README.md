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
except one structural change: the dispatch block emits opcode word
`0x40920480` where S=2/S=8 use the `0x41120280` family (0x90/0x82
fields differ too). The 64-row program is a different task class the
resident path acks but does not execute. Fixing it would unlock ~90+
tok/s aggregate prefill; deferred to stream forensics.

## Prior context

- macOS multi-op bundles in the ane-linux-experiments corpus
  (island-attn-a-kt, t6001 receipts) split ops into separate programs
  ordered by `dispatch_plan` — caller-side chaining, no in-stream
  multi-op precedent found.
