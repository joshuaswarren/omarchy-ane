# Workbook #334, offline: MacCfg bits 10 to 13 go with KernelCfg bit 1 in every program read, and a cost per submit cannot hold the M1 Max encoder gap

Receipt only, with one new host tool. No run on any Mac, no driver change, no default change. Everything here was
computed on a Linux container from files in this repo and in `joshuaswarren/mil-hwx-compiler` (main `d46f6bc`:
`research/oracles` and `research/h13_td.py`). Source under test: omarchy-ane origin/main `0054109`. 2026-12-24.

**Later the same day: the bits are a binary point.** A compiler sweep of `ANEBinaryPoint` (mil-hwx-compiler,
`research/bitfield_sweeps`) puts the field at bits 8 to 12 on H13 to H15 and 8 to 13 on H16 to H18, holding B - 20 in
two's complement. So 7 in bits 10 to 13 is part of B = 16, the compiler's default, and finding 5 below is settled. The
sweep also shows that H14 to H18 programs leave MacCfg out exactly when it would be `0x00100000`, so "last written" is
likely not what such a task descriptor runs with. The text below is as it was written before that.

## Why

Main's order for Workbook #334 ("ANEBinaryPoint and the M1 Max rate gap"): audit the MacCfg bits the workbook item
asks about against the reference compiler's output, expose them per task descriptor in this repo, and look at
dispatch cost in the M1 Max gap, all offline. mil-hwx-compiler #121 had built the bit-range search and stated that
exposing the word per task descriptor here was still open.

The corpus side is mil-hwx-compiler #122. This receipt is the omarchy-ane side.

## What was added

`tools/ane_td_ne.py` reads an `.anec` or an `.hwx` and prints, for every task descriptor, the five NE words it
writes (KernelCfg, MacCfg, MatrixVectorBias, AccBias, PostScale). `--diff OTHER` compares two programs task
descriptor by task descriptor. `--target` is required and never guessed. It names no bit. `--bits LSB:WIDTH`
prints one bit range of MacCfg as a number, 10:4 by default.

For H14 to H18, a task descriptor writes only some registers. The tool prints what each descriptor writes and, per
word, which earlier descriptor wrote it last. Whether the engine keeps a register from one task descriptor to the
next is not shown by anything here.

## What was found

1. **The tool reads the reference compiler's task descriptors the way mil-hwx-compiler's decoder does.**
   `crosscheck_oracles.py` rebuilt the task stream of every program in the oracle corpus from its JSON and read it
   back with the tool: 22,911 task descriptors of H13 to H18, 2,521,684 register values, none differing, no address
   outside the block tables (`crosscheck.out.txt`). The 19 programs under `fixtures/` give the same NE words through
   both decoders.

2. **What the fixtures in this repo write.** 19 programs, 39 task descriptors. 20 write MacCfg; 9 do not but
   follow one that did; 10 come before any write of it.

   | Program | Target | Task descriptors | MacCfg written (task: word) | KernelCfg written in the same task |
   |---|---|---|---|---|
   | `h13-anec/add` | h13 | 1 | 0: `0x00100000` | `0x00000080` |
   | `h13-anec/matvec` | h13 | 1 | 0: `0x00101c00` | `0x00000082` |
   | `h14-anec/add`, `add-scalar`, `mul`, `mul-scalar` | h14 | 1 each | none | - |
   | `h14-anec/clip-high`, `clip-low` | h14 | 1 each | 0: `0x00121c0c` | `0x00010082` |
   | `h14-anec/island-a-attn-p1`, `island-a-kt` | h14 | 2 each | 1: `0x00101c00` | `0x00010082` |
   | `h14-anec/island-b-select-runtime` | h14 | 5 | 0 and 2: `0x0012000c` | `0x00010080` in both |
   | `h14-anec/island-c-pv` | h14 | 5 | 0: `0x00101c0c`; 1 to 4: `0x00101c00` | not written; `0x00010082` in 1 to 4 |
   | `h14-anec/matvec` | h14 | 2 | 0: `0x00101c0c`, 1: `0x00101c00` | not written in either |
   | `h14-anec/real-div-scalar` | h14 | 2 | 0: `0x00101c0c` | not written |
   | `h14-anec/relu` | h14 | 1 | 0: `0x00111c0c` | not written |
   | `h14-anec/rms-c2048-gamma` | h14 | 8 | 1 and 5: `0x00121c0c` | `0x00010082` in both |
   | `h15-hwx/add`, `mul` | h15 | 1 each | none | - |
   | `h15-hwx/matvec` | h15 | 2 | 1: `0x00101c00` | `0x00010082` |

3. **Bits 10 to 13 of MacCfg are on or off with KernelCfg bit 1 wherever both words are written.** In the
   corpus (mil-hwx-compiler #122) that holds for all 16,058 H13 task descriptors: 7 with the bit set, 0 with it
   clear, and no other bit of the NE words sorts them. Here it holds for the 15 fixture task descriptors that write
   both words: 12 with the bit set read 7, 3 with it clear read 0. The other 5 that write MacCfg read 7 and write
   no KernelCfg.

4. **`h14-anec/island-b-select-runtime` writes a MacCfg word the H14 corpus does not have.** `0x0012000c`, bits 10
   to 13 at 0, beside KernelCfg `0x00010080`. In mil-hwx-compiler main, no H14 oracle has those bits at 0 and none
   lists a KernelCfg with bit 1 clear; the H13 `boolean/select` oracles have this same MacCfg word. So this fixture
   is the one H14 program read here where the bits are 0, and it agrees with finding 3. `tools/island_ref.py` says
   the island's shape came from H14 oracle templates in another worktree; where the program bytes came from is not
   recorded in the fixture.

5. **Nothing read here makes those bits follow a number.** No program in the corpus or the fixtures changes them
   with a scale. The two 8-bit cases of the corpus (H16 quantize and dequantize, scale 1/8) have no NE block at
   all; their scale is an fp32 word of the PE block (#122). Whether the bits are a binary point is not decided by
   this. The sweep that could decide it is in another lane.

6. **A cost paid once per submit cannot hold the encoder gap.** From the figures already in this repo
   (`dispatch_bound.py`, `dispatch_bound.out.txt`):

   | Chip | Linux ms | macOS ms | Gap ms | Linux us per task descriptor | Gap us per task descriptor |
   |---|---|---|---|---|---|
   | 13-inch M1 | 138.65 | 111.56 | 27.09 | 10.12 | 1.98 |
   | 16-inch M1 Max | 289.60 | 137.39 | 152.21 | 21.14 | 11.11 |
   | 16-inch M1 Max, clock level 5 | 199.04 | 137.39 | 61.65 | 14.53 | 4.50 |

   - The encoder is one submit of 13,701 task descriptors. A whole lean job on the M1 Max, from doorbell to
     completion, takes 17.3 to 54.2 us in the four committed sets. The longest is 0.088 percent of the 61.65 ms gap.
     The criterion registered before the arithmetic was under 1 percent.
   - This agrees with `docs/parakeet-encoder-pairs.md`, which rules dispatch out for this workload because busy
     time equals wall time. It adds a size.

7. **What a cost per task descriptor would have to be.** 4.50 us on each of the 13,701 would fill the level-5 gap;
   the encoder's mean time per task descriptor on the M1 Max is 14.53 us. Measured against the 13-inch M1's own
   Linux-to-macOS ratio, the M1 Max takes 28.29 ms more than that ratio gives (170.75 ms), which is 2.06 us per task
   descriptor. These are sizes for a hardware row to test. Nothing in the repo supports or excludes them.

8. **A word in the task descriptors cannot be why the M1 Max is further from macOS than the M1 is, unless macOS
   builds a different program for it.** `receipts/2026-10-03-ane-cold-start` records the same encoder bundle digest
   on the T6001 and the T8103 host, and `docs/parakeet-encoder-pairs.md` describes one shipped program. As far as
   the repo records, Linux runs the same task descriptors on both chips: the same MacCfg in every one. The M1 runs
   them at 1.24 times macOS and the M1 Max at 1.45. What could differ is the program CoreML builds on each chip.
   Nobody has compared the M1 Max one with the shipped one; `ane_td_ne.py --diff` does that once the macOS-built
   `.hwx` is in hand. I did not check the digests of the programs behind the two Linux cells myself.

## What it is not

- **Not a measurement.** No ANE was opened. No claim about where the M1 Max gap comes from follows from this.
- **Not a pinned field.** "Goes with KernelCfg bit 1" is a relation in the programs read. It does not say what
  bits 10 to 13 mean, and it does not say which bit causes which.
- **Not the encoder's own task descriptors.** The 458 MB encoder program is not on this box and was not read. The
  count of 13,701 is from `receipts/2026-10-03-ane-cold-start`.

## What is not known

- What MacCfg the encoder's 13,701 task descriptors write. One command on a box that has the program:
  `python3 tools/ane_td_ne.py --target h13 <encoder .anec>`.
- Whether the program CoreML builds on the M1 Max differs from the one Linux runs, in MacCfg or anywhere else.
- Whether the engine keeps a register between task descriptors, so whether "last written" is what an H14 to H18
  task descriptor runs with.
- Whether a cost per task descriptor exists on the M1 Max at all. Finding 7 only says how large it would have to be.
- How many task descriptors CoreML's own program has. It is not recorded, so the table has no macOS time per task
  descriptor, and "gap per task descriptor" divides by the Linux program's count.

## What would settle it

In order of cost. Nothing here was run.

1. Read the encoder program with the tool on a box that has it. No ANE is involved.
2. Capture the `.hwx` CoreML builds for the encoder on the M1 Max and run `--diff` against the shipped one.
3. Only if they differ in a word that could matter: a hardware row.

## Reproduce

```
python3 tools/ane_td_ne.py --target h14 fixtures/h14-anec/island-b-select-runtime/program-0.anec --tsv
python3 receipts/2026-12-24-wb334-maccfg-offline/dispatch_bound.py
python3 receipts/2026-12-24-wb334-maccfg-offline/crosscheck_oracles.py <mil-hwx-compiler checkout>
python3 -m pytest -q tests/test_ane_td_ne.py tests/test_wb334_dispatch_bound.py
```

`crosscheck_oracles.py` needs a mil-hwx-compiler checkout and is not part of the test suite. The two test files need
nothing outside this repo: `test_wb334_dispatch_bound.py` fails if any figure this README quotes from another file
changes there.
