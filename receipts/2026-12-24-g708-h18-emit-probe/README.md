# G708 - ANEC h18 emit probe (emit-level verdict)

Question: does mil-hwxc emit a valid h18 program-pack today, for one
control op (mul), no silicon needed?

## Verdict: VALID BLOB (with one pre-known gap, outside the control-op
envelope, plus one in-envelope quirk)

A `mul` at `--target H18 --format hwx` compiles to a structurally valid
HWX (magic `0xBEEFFACE`, subtype `0xA`), and the project converter
(`tools/hwx2anep.py`) turns it into an ANEP the `ane/h18/` loader's
`ane_h18_prog_parse` accepts: same six section ids (1/2/3/4/5/7), same
three-buffer layout (two 0x4000-byte fp16 inputs, one 0x4000-byte fp16
output), 16-byte-aligned section offsets, header file-size field equal
to the real size, sec3 word@44 task count `0` (single task).

## What was run

```
cd ~/src/mil-hwx-compiler
cat > /tmp/mul_rank3b.mil <<'EOF'
program(1.3)
[buildInfo = dict<string, string>({})]
{
  func main<ios18>(tensor<fp16, [1, 16, 16]> a, tensor<fp16, [1, 16, 16]> b) {
    tensor<fp16, [1, 16, 16]> y = mul(x = a, y = b)[name = string("y")];
  } -> (y);
}
EOF
./build/mil-hwxc --mil /tmp/mul_rank3b.mil \
    --model-root tests/models/conv_relu \
    --output /tmp/h18out --target H18 --format hwx
# -> compiled target=H18 artifacts=1 format=hwx

python3 ~/src/omarchy-ane/tools/hwx2anep.py \
    --hwx /tmp/h18out/program-0.hwx \
    --manifest /tmp/h18out/manifest.json \
    -o /tmp/h18out/program-0.anep
# -> wrote program-0.anep: 18848 bytes, 6 sections, 3 buffers
```

Static validation against `ane/h18/` (tools/ane_chain.py:parse_anep,
hwx2anep.py:parse_hwx, and the byte-exact silicon-proven reference
`~/scratch/w82-reemit/deploy/l00-gate0-h18g-fixed3.anep`):

| check | emitted | reference | verdict |
|---|---|---|---|
| ANEP magic + size field | ok | ok | pass |
| section ids | 1,2,3,4,5,7 | 1,2,3,4,5,7 | pass |
| io buffer order/ids | 5,6 in; 4 out | 5 in; 4 out | pass (elementwise order, converter-documented) |
| sec3 task count (word@44) | 0 (single) | >1 (multi) | pass (different program class) |
| sec3 PE-write records (0x4904/0x4910 class) | **NONE** | 2 sites (0x80021242 + 0x80049241) | named gap, see below |
| sec3 total PE-family words | **NONE** | 2 | named gap |

## The named gap: mul-shaped streams carry no PE-write records

The emitted task stream contains **zero** `0x8002xxxx`-family words.
hwx2anep.py line 316 documents this exact class: "mul/add-shaped
streams carry no scatter write at all and run unpatched". Two
consequences, both already known to the toolchain:

1. On **H18G (M6) silicon**, a mul stream is expected to run as-is -
   there is nothing to retarget, so the 2026-12-13 subtarget trap
   (0x80021241 state-3 hang) cannot fire on a control op. This is the
   converter's own documented position, not a new claim from this
   probe.
2. A **static** structural validator cannot distinguish "no
   scatter-write needed" from "scatter-write got dropped" for this
   program class. Only a silicon run can. This probe therefore gives an
   emit-level verdict (blob well-formed, parser-accepted), not a
   hardware verdict.

## In-envelope quirk worth noting

The compiler lays a rank-3 mul's `__FVMLIB` const surfaces as three
separate 0x4000 sections at `0x30000000/0x30004000/0x30008000` (text at
`0x3000c000`), while the reference tile puts const+data+text at
different addresses. Both parse fine; the difference is a compiler
layout-policy choice (fp16 elementwise vs. matmul tile), not an error.

## Where the parity envelope ends (pre-existing, out of scope)

A `mul(a, a)` (same tensor for both operands) is rejected outright by
the compiler with `h18.outside-parity-envelope` ("H18 lays one tensor
used for both operands out as a single surface, a form no decoded
template covers"). The two-operand form above stays inside the
envelope. This is an existing compiler gate, not a new finding.

## Files in this directory

- `mul.mil` - the exact MIL input
- `program-0.hwx` - the emitted H18 HWX (49,152 bytes)
- `manifest.json` - the compiler's manifest
- `program-0.anep` - the loader-ready ANEP (18,848 bytes)
