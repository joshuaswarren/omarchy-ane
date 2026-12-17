# The MLP pass's add trees cost about 30% of the gate pack, and no userspace change can merge them

Date: 2026-12-17. Host: a 16-inch M1 Max (T6001, H13), in-tree `ane` driver (ABI-1),
kernel 7.3.0-6-2-egpu-ARCH. Tree: origin/main dbe28531, `make -C tools ane-run ane-session`.
Userspace only; `ane-session` takes `/var/tmp/ane-run.lock` itself (no outer flock).
Receipts-only: no bit-exact speedup was found, so there is no code to ship.

## Result

Each of the Qwen4 shared-expert MLP block's 20 programs costs a fixed per-submit price, and 6
of the 20 are the fp16 add trees that sum the K-chunk partials of gate and up. Measured on
the device, the three add programs of one gate pack cost **0.26 ms of 0.88 ms wall** (0.285 of
0.831 ms device): about 90 us per add program. Merging gate's and up's add trees into three
1024-wide adds would remove three of the 20 submits per block, which is about 0.26 ms of the
~2.5 ms block (~10%), by arithmetic from this measurement (the 8-block pass is 20.1 ms wall in
the earlier submit-tax receipt, `receipts/2026-12-16-*-ane-submit-tax-falsification`), not a measured pass.

That merge cannot be built from userspace. The compiler does emit the programs it needs, but the
session's LINK edge is a whole-buffer borrow, and a 1024-wide add has to read the 512-wide
outputs of two different programs as one buffer. The rest of this receipt is the evidence for
each step, so the lever is not tried again.

## What was probed

`mil-hwxc` build-4515672, target H13, random weights (compile status only), `tools-used/probe_compile.py`
and `tools-used/probe_addtree.py`, output in `data/compile_probe.txt`:

| probe | result |
|---|---|
| matmul `[1,512] x [1024,512]` (gate and up fused per K-chunk) | compiles to **2** programs of 512 output channels each: no submit saved |
| add `[1,1024] + [1,1024]` | 1 program: the merged add compiles |
| silu*mul over the two halves of one `[1,1024]` input (`slice_by_index`) | 2 programs, same count as today's `silu_mul`; the slices become input slices of one tensor |
| `((p0+p1)+(p2+p3))` as one MIL function, default `per-op` schedule | 3 programs (one per add) |
| the same function, `--schedule chain` | refused: `h13.chain-outside-envelope`, "at most two boundary inputs" |

So the merged add and the sliced `silu_mul` exist; fusing the adds into one program does not
(a four-partial reduction has four boundary inputs), and fusing gate with up at the matmul does not
reduce the program count.

## Why the merged add cannot be wired

The manifest of the fused matmul lists both 512-channel outputs as slices of one `product`
tensor (offsets 0 and 512), but each program still owns its own 32 KiB output buffer. A 1024-wide
add would read two such buffers as one, and there is no way to say that:

- `tools/ane-session.c` records every LINK as a borrow of one whole BO handle per port
  (`link_handle`, `borrows[].bo_handle`, applied with `ane_exec_map`); there is no offset or length.
- `ane_submit` in `ane/src/ane_drv.c` sets each tile's base address register to the BO's IOVA
  (`req.bar[bdx] = lower_32_bits(bo->iova)`); the submit uapi carries handles, not offsets.

Writing two programs' outputs into one buffer at offsets, or reading a program's input from the
middle of one, needs a sub-range in the borrow and an offset in the submit uapi: a kernel
driver change, the same boundary the previous two receipts reached.

## Measurement: what the add programs cost

`tools-used/gate_cost_abba.py`, strict interleaved A B B A legs x3 (6 legs per arm), 40 passes per
leg, pass 0 dropped, leg value = median pass, arm value = median of the leg medians
(`data/gate_cost_abba.txt`, raw stamps `data/stamps-*.json`).

- A: the 7-program gate pack (4 matmuls, 3 adds), the shipping layout, LINK + CHAIN.
- B: the same pack with its manifest cut to the 4 matmul programs.

| arm | wall med (ms) | device med (ms) |
|---|---|---|
| A, 7 programs | 0.880 | 0.831 |
| B, 4 matmuls | 0.620 | 0.546 |
| difference (3 adds) | 0.260 | 0.285 |

B is a cost probe, not a variant: it does not compute the gate output, so there is no parity
claim. B replies with four unconsumed partials, which makes its wall slightly larger, so the wall
difference is if anything an underestimate; the device column does not carry that reply.

## Conclusion

On this surface the closed set from the two earlier receipts (batch, async, thread overlap, MIL
fusion, weight packing, state buffers, DVFS, placement) now also includes: fused gate+up matmul
(no program saved), one-program add trees (compiler refuses), and merged 1024-wide adds
(unwirable without a sub-range borrow). The one concrete prize is ~10% of the 8-block pass and it
needs the kernel driver: a submit that takes an offset per buffer, or a multi-submit.

## Reproduce

```
export MIL_HWXC=<path to mil-hwxc build 4515672>
python3 tools-used/probe_compile.py WORKDIR
python3 tools-used/probe_addtree.py WORKDIR
# on the ANE host, from a tree built with `make -C tools ane-session`:
python3 tools-used/gate_cost_abba.py tools/ane-session tools/qwen4/session_block.py \
    PACKS/mm_gate PACKS/x.npy WORKDIR 3 40
```

## Provenance

Packs and input are the Qwen4-35B-A3B shared-expert H13 packs the earlier receipts used (`x.npy`
sha256 `5b4c6c18dd7d440e...`); `ane-session` sha256 `8a7dbcf3544180c7...`. The run's temporary files
(a few MB on tmpfs) were left on the host; the root filesystem had 28G free throughout.
