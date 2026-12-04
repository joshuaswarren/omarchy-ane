# Zero-remap chain plan: which bytes are the driver ABI and which are ours

Date: 2026-12-04. Owner lane: w70. Host-only work: the planner, its
fixture pack and all checks below run without an ANE device. Commit under
test is this PR's head; run: `uv run --with pytest --with numpy python -m
pytest tests/ -q` -> 377 passed, 36 skipped.

`tools/ane_chain_plan.py` turns the same spec `tools/ane_chain.py` takes
into a fixed plan image plus the per-step prime requests, so a chain of
programs can share one buffer arena with no per-edge host round-trip. This
note records which constants come from the observed macOS driver ABI and
which are this project's own format.

## Observed (the macOS direct-path submit ABI)

A chained submission on the direct-path client is:

1. Prime the program's input slot table with `ProgramInputsReady` (sel 4),
   one `H11ANEInputBuffersReadyStruct` of 0xc18 bytes per program:

   | off | size | field |
   | --- | --- | --- |
   | +0x000 | 8 | client handle (planted by the kernel) |
   | +0x008 | 8 | program handle |
   | +0x010 | 4 | sequence field |
   | +0x014 | 4 | count, strictly less than 0x100 |
   | +0x018 | 0x400 | 256-entry u32 input-index array |
   | +0x418 | 0x800 | 256-entry u64 input-address array |
   | +0xc10 | 4 | extra count |

   Each index must be below the program's input-table size; the address is
   stamped into that slot. The kernel posts one 0x268-byte message, type
   0x209, for the batch.

2. Prime each output set with `ProgramOutputSetEnqueue` (sel 3), one
   `H11ANEBufferSetEnqueueRequestStruct` of 0x28 bytes per set:

   | off | size | field |
   | --- | --- | --- |
   | +0x00 | 8 | client handle (planted by the kernel) |
   | +0x08 | 8 | program handle |
   | +0x14 | 4 | output-set index, strictly less than 0xd |
   | +0x18 | 8 | output buffer address |
   | +0x20 | 1 | flag |
   | +0x21 | 1 | open-loop flag |

   Each enqueue stamps the address into a 0x9138-stride output slot and
   raises the table's high-water mark; the kernel posts a 0x18-byte
   message, type 0x20a.

3. Pin the chaining plan with `ProgramChainingPrepare` (sel 38): the
   request is a handle plus a plan pointer, and the plan buffer is exactly
   0xa620 bytes, mapped read-write.

4. Submit with `ProgramSendRequest` (sel 2). The 0x948 request carries an
   optional procedure-call buffer at +0x930, exactly 0x1408 bytes: two
   64-entry banks of 0x28-stride shared-handle records ({count1, count2}
   at +0x00, bank 1 at +0x08, bank 2 at +0xa08), each record resolved and
   wired per submit. This is the mechanism that lets chained programs
   share buffers without re-mapping.

The key model fact: `SendRequest` never carries buffer addresses. The
client primes per-program slot tables first; the firmware reads per-slot
state and can loop procedure N's output into procedure N+1 on-device.
`SendRequest` exists only on the direct-path client - the general user
client's selector 2 is a privilege stub.

## Modeled (ours, not the wire)

- The `ANCP` image is a project format. The plan buffer's internal layout
  inside the 0xa620 bound is not observed, so the image carries the
  tables a driver needs (programs, steps, slots, bindings, the handle
  table image) under the same size bound, not a byte-compatible plan.
- The arena is a liveness-packed set of at most 64 slots (the bank-1
  capacity). Two values share a slot only when their live ranges are
  disjoint; a step's input and output are simultaneously live and never
  share. Slot iovas are `arena_base + slot offset`.
- Input-set and output-set indices in the emitted requests are plan
  ordinals: the distinct bound slots in slot order, input sets unbounded
  by the plan, output sets capped at the observed 0xd-entry table.
- Program handles are written as `program_idx + 1` placeholders; a real
  submit patches in the handles `ProgramCreate` returned.
- Bank 2 of the handle table lists the chain's emitted (host-readback)
  values, handles `0x100..` above the slot handles `1..`.

## The C companion

`tools/ane_chain_plan.c` + `.h` are the native emitters/verifier for the
same layouts: `ancp_emit_image`, `ancp_emit_handle_table`,
`ancp_emit_inputs_ready`, `ancp_emit_output_enqueue` and
`ancp_verify_image`. `tools/test_ane_chain_plan.c` is a standalone host
test (no libdrm, no device) that builds the golden two-step descriptor
from `test_ane_chain_plan_golden.h` and proves the C emitters produce
byte-identical artifacts to the Python builder - per-artifact CRC32
equality plus field-level checks, verifier accept/reject paths and the
bound refusals. `tools/gen_chain_plan_golden.py` regenerates the golden
header from the Python side. `make -C tools test_chain_plan` builds and
`./test_chain_plan` runs it; the target also sits in `make check`.

## What the tests pin

`tests/test_ane_chain_plan.py` (16 tests): optimal two-slot packing of a
two-step chain, disjoint-liveness slot reuse, a per-step invariant that
inputs and outputs never share a slot, diamond-graph slot sharing, the
fixed image layout and determinism, the 0x1408 handle-table bytes, the
0xc18 and 0x28 request bytes including the 0xd output-set bound, the
runner's surface-id and input-size refusals, producer-graph refusals
(including outputs without inputs, which the embedded call cannot
return), the 64-slot bank bound, and the CLI.
