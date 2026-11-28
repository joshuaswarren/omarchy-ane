# BMN gpu-id payload — acceptance criteria and run notes

**Status: DRAFT, build-only.** Nothing in this directory has run on a
Mac. The chainload is a lab-Mac test boot and needs Main's same-hour
word under the 2026-11-28 boot-change rule.

## What the payload is

A freestanding aarch64 image for the lab's KIS RAM-chainload path on
the-13-inch-host (T8103 / G13G). It is the GPU variant of the first-step doc's
milestone one (`docs/lab-hardware/bare-metal-node-first-step.md` in
omarchy-mplus-private): the GPU's power domain answers and one
identity register reads back, with no operating system.

Sequence: ps_pmp on (PMGR 0x3d8), ps_gfx on (PMGR 0x3f8), then seven
identity reads at SGX+0xd04000..0xd0401c and three core-mask words at
SGX+0xe01500, all printed on the s5l debug uart.

## Golden decode (the-13-inch-host, G13G)

From aurora-linux `hw/t8103.rs` + `g18/identity.rs`:

| Field | Offset | Expected |
|---|---|---|
| id_version family [31:24] | 0xd04000 | 0x04 (G13) |
| id_version variant [23:16] | 0xd04000 | 0x02 (G) |
| id_counts1 cores/cluster [7:0] | 0xd04010 | 8 |
| id_counts1 clusters [15:8] | 0xd04010 | 1 |
| id_counts1 dies [19:16] | 0xd04010 | 1 |
| core_mask word0 | 0xe01500 | 0x000000ff |

PASS requires all six. A FAIL prints the raw words for diagnosis —
e.g. variant 0x00 would mean a G13P board (unexpected on the-13-inch-host), and a
stuck 0x00000000 read pattern means the SGX window did not come up
(power or clock domain wrong, not a bad decode).

## Safety notes

- Only the two PMGR power-controller words are written; the GPU's own
  pmgr mirror window is never touched (same hard limit as the ANE
  payload: firmware-locked windows external-abort the SoC).
- The payload leaves GPU power ON. The chainload path reboots into
  Linux afterwards, so nothing persists.
- No ASC mailbox traffic, no UAT, no command buffer. Milestone two
  (DART + one computation) is a separate payload.

## Run line

When Main's window opens, `stage.sh` prints the exact line; shape:

    LDR=/var/tmp/gpu-id-payload-<sha>.bin LOAD_ADDR=0x8100000000 ~/m5-kis-run3.sh

on the kisd host (default the-16-inch-host; the the-13-inch-host cable variant takes the same
env). Expected uart tail:

    decode: family 0x04 variant 0x02  cores/cluster 08 clusters 01 dies 1
    GPU_ID_RESULT PASS
