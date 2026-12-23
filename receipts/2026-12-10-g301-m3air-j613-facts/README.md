# G301: j613 (M3 Air, T8122) ANE mailbox + interrupt roles — facts for the first m3air run

Sources: the in-repo ADT digest under `receipts/2026-10-01-ane-every-soc/`
(`arm-io,t8122`, j613 = "same as j433", lines 232-244), the in-repo firmware
listing (j613ap runs the H15 "themis" firmware set, board-suffixed), the H15
bring-up log (`ane/h15/README-bringup.md`, including the 2026-11-03 J613
PWGATE read), the wfk t6030 stage-5 receipt, and — added 2026-12-16 — the
three published community rows for board j613 in the mlx-omarchy community
dataset (`mlx-omarchy-community-data.joshua-s-warren.workers.dev`,
`/v1/results`): `3bec43ce` (2026-10-02, kernel 7.1.12-2-10 Arch, m1n1
v1.6.1-omarchy.aurora1, stub OS 14.7), `cad6ca64` (2026-10-13, kernel
7.1.9-aurora-m3, the only row carrying the `ane-linux-dt.txt` dtc text
member, m1n1 v1.6.2-m3air.stage1 + stage2 "aurora", stub OS 26.6.2) and
`09e6fabc` (2026-11-30, kernel 7.3.0-2-1 Arch, stub OS 14.7). All three
are MacBook Air 13-inch M3 2024, `apple,t8122`, board j613.

Added by the 2026-12-23 re-analysis (see Corrections at the end): the
upstream kernel's T8122 ANE description, aurora-silicon/linux `main` at
`ee8bb504f363` (`arch/arm64/boot/dts/apple/t8122-peripherals.dtsi`,
sha256 `e9b6431c304aeb1093dc90ba3fb3ffbeeedf672b8c753ff6b110194360d60c42`;
`drivers/accel/ane/ane_fw_platform.c`, sha256
`a04284c1ad044189ebd2f4f925e8ef30958b2bf9d9b2ca4ceb9f9e04e2953829`), the
kernel's `t8122.dtsi` and `t6030.dtsi` mailbox nodes, and
`drivers/soc/apple/mailbox.c`. Row `3bec43ce` was fetched again; its
archive hashes to the record id. In the SoC sheet
(`data/ane-soc/t8122.json`) the ADT digest is source S1, the kernel
`t8122.dtsi` is S4 and row `3bec43ce` is S8; S1 and S4 hash to the
values the sheet records.

## Confirmed facts

1. **One ANE node, no mailbox node; the mailbox sits inside the engine
   window.** The t8122 ADT `ane` node is `compatible = iop,ascwrap-v6`
   with five `reg` entries, and the digest has no separate mailbox node
   for t8122 (t602x/t8112 have `ane_mbox`). Three of the five entries
   are one block: reg[2] is the 32 MB engine window
   `0x310000000+0x2000000`, and reg[0] `0x311400000+0x6c000` (engine +
   0x1400000, the ASC wrapper) and reg[1] `0x311050000+0x4000` (engine +
   0x1050000) lie inside it, as do the four `dart-ane` windows (engine +
   0x1800000, 0x1804000, 0x1810000, 0x1820000). reg[3]
   `0x2d0700000+0x18000` is the pmgr view and reg[4]
   `0x2d0724000+0x4000` the power-state page (PWGATE word at +0x272c).
   The upstream kernel describes the same hardware as one node
   `ane@310000000` with three windows (`engine`, `pmgr`, `aux-0`) and no
   mailbox node. Its T8122 driver row places the wrapper at engine +
   0x1400000, the mailbox at engine + 0x1408000 (wrapper + 0x8000, where
   every T8122 ASC mailbox in the kernel tree sits relative to its ASC
   base) and a peer doorbell at engine + 0x1460000, also inside reg[0].
   This repo's README reports that driver running bit-exact on J615,
   which shares this ANE block (fact 5). On j613 itself none of these
   offsets has been read.
2. **Interrupts: five AIC lines, ADT order `507 506 509 508 524`; the
   fifth is the one a working driver uses.** The upstream node lists
   one interrupt, 524, and its driver row gives it the channel role:
   the line behind the pending word at engine + 0x184c000 and the
   acknowledge word at engine + 0x1850000. `dart-ane` has line 525; the
   three upstream DART nodes share it. The digest shows the same
   neighbour relation on every ANE node of every SoC: one ANE line is
   the DART line minus one (t8103 416/417, t6020 884/885; on the
   ascwrap-v6 nodes it is the fifth: t6030 576/577, t6031 983/984 and
   5079/5080).
   The other four are the contiguous block 506..509. No source names
   their roles and the upstream node does not list them. What is
   established about the block:
   - it directly follows the SMC mailbox's lines 502..505 in the
     kernel's `t8122.dtsi`; on t6030 the same holds (SMC 554..557, ANE
     558..561);
   - every ASC mailbox in `t8122.dtsi` (smc, aop, mtp, ans) takes four
     consecutive lines named, ascending, `send-empty`,
     `send-not-empty`, `recv-empty`, `recv-not-empty`;
   - every `iop,ascwrap-v6` ANE node in the digest has the shape
     `N+1 N N+3 N+2` plus one more line;
   - no node in the kernel's T8122 files uses any of 506..509.
   In `/proc/interrupts` AIC line n is hwirq 65536 + n (row `3bec43ce`
   shows DART line 792 as `AIC2 66328`): the block is 66042..66045, the
   channel line 66060, the DART line 66061.
3. **PMGR complete**: `ANE_SYS 0x2d0700438 parents=LMX4`, `ANE_MPM
   0x2d070c000`, `ANE_CPU 0x2d070c008`, `ANE_TD 0x2d070c010` (all
   parents ANE_SYS), `ANE_BASE 0x2d070c018 parents=ANE_TD ANE_CPU`
   (two parents — t8132's BASE has only ANE_TD).
4. **DART**: `dart,t8110`, four windows `0x311800000/810000/820000/804000`,
   IRQ 525, empty gates — binds the in-tree `apple,t8110-dart` fallback.
5. **j613 == j433 == j434 == j504 == j615**: one ANE block shared by all
   five t8122 boards; `ane-type = 176` (t8132 = 256, the t8020 line =
   96/128).
6. **Firmware**: the firmware the running OS serves for j613ap is the
   H15 "themis" set, board-suffixed.
7. **PWGATE measured on the real J613** (2026-11-03, stage-2 read): the
   T8122 gate word read `0x3` = **closed**, with all five power domains
   ON. The gate at +0x272c is a real barrier bit-field, not an inference.
8. **IRQ registration is forbidden in the overlay** until the recv line
   is identified: a mismapped mailbox IRQ stormed at ~700 kHz on T6021
   (2026-09-30, recorded). The bring-up driver instead polls the pending
   word (engine + 0x184c000) and acknowledges (engine + 0x1850000).
   This repo's driver has not measured those offsets on any H15 part;
   the upstream T8122 row uses the same pair with line 524 as its
   interrupt, so the pair is the channel interrupt's status and
   acknowledge, not the ASC mailbox. A level `send-empty` line storms
   by nature when left enabled: it is high whenever the send FIFO is
   empty, and the kernel mailbox driver enables it only while a send is
   waiting (`drivers/soc/apple/mailbox.c`).
9. **The running Linux DT carries no ANE hardware at all — measured on
   j613 three times.** All three community rows report
   `ane_node_present: false`, `ane_reg: null`, `ane_nodes: {}` from the
   collector's whole-tree probe, on three different kernels (7.1.12 Arch,
   7.1.9-aurora-m3, 7.3.0 Arch). None of the 15/18/33 DART nodes sits in
   the ADT `dart-ane` range (`0x311800000/810000/820000/804000`) and none
   owns IRQ 525; `/proc/interrupts` samples show only apple-dart fault
   handlers, no ANE-named lines. The overlay is therefore the only DT
   path for both the `ane` node and its DART — matching the runbook's
   "the kernel DT has no ANE node yet".
   That holds for these three kernels only. Upstream `main` has carried
   `ane@310000000` since `0882c538809a` (2026-11-24) and has it enabled
   in the shared T8122 file since `efdc2e4419b0` (2026-12-05); the j613
   board file includes the shared files and has no line that disables
   the node.
   What the rows cannot show: the collector keeps `/proc/interrupts`
   lines matching `ane`, `dart` or `mailbox`, and the kernel names
   mailbox lines `<address>.mbox-recv` and `-send`, so a mailbox line
   never reaches a row. Row `3bec43ce` holds eight lines, all DART fault
   handlers with zero counts, an empty mailbox list, no AIC record, no
   dtc text and no DTB hash. It says nothing about lines 502..509 or
   524.
10. **No ANE-named reserved-memory nodes at RUN.** The Oct-13 row
    captured all 19 `reserved_memory` children (11 `asc-firmware`,
    `flash@…adt`, `flash@…m1n1_stage2.log`, `framebuffer`, four `uat-*`
    — `uat-handoff`, `uat-pagetables`, `uat-pagetables-l2`,
    `uat-ttbs` — `isp-heap`); none is `themis`- or `ane`-named. iBoot/m1n1 does not
    expose a dedicated ANE firmware reservation under an identifiable
    name — the payload, if preloaded, would sit unnamed inside an
    `asc-firmware` blob.
11. **j613 boot chains observed in the wild differ.** `/chosen` strings,
    per row: Oct-2 — iBoot1 `mBoot-18000.161.10`, iBoot2
    `iBoot-10151.140.19.700.2`, m1n1 `v1.6.1-dirty` +
    `v1.6.1-omarchy.aurora1`, stub OS `14.7`; Oct-13 — iBoot1
    `mBoot-20457.1.29`, iBoot2 `mBoot-18000.161.10`, m1n1
    `v1.6.2-m3air.stage1` + stage2 `aurora`, stub OS `26.6.2`; Nov-30 —
    iBoot1 `mBoot-20457.60.65.0.1`, iBoot2 `iBoot-10151.140.19.700.2`,
    m1n1 `v1.6.1-dirty` + `1.0.0b17-g36b6f2bd`, stub OS `14.7`. (The
    Oct-13 values come from the row's `quick.json` member — its
    `host.boot` records and boot-chosen block; the dataset API's
    `boot_chain` field leaves its iBoot entries blank.) The
    first m3air run must record its own `/chosen` set: the stub OS
    version selects which `themis_j51y` image iBoot serves, and the
    runbook already refuses a stage-3 boot until a pin matches it.
12. **`ane-type` is a per-SoC class id, not a tile count.** The ADT
    digest's values: 64 (t8103), 128 (t8110), 176 (t8122), 224
    (j575d ascwrap), 256 (t8132), 272 (t6041), 544 (t6050). 176 sits
    between the t8110 and t8132 values; nothing in the digest decodes
    it.

## Missing facts the first m3air run must answer

1. **The interrupt picture on j613.** Expected from the upstream node
   and driver row, not yet seen on a j613: line 524 (hwirq 66060) is the
   channel interrupt and the only one a driver needs, and its counter
   rises with submitted work. The run keeps a full `/proc/interrupts`
   copy from before and after work; the collector's filtered sample is
   not enough (fact 9).
   The roles of 506..509 are unmeasured on any machine. Expected, by
   inference from fact 2: the ASC mailbox's four lines, ascending 506
   `send-empty`, 507 `send-not-empty`, 508 `recv-empty`, 509
   `recv-not-empty`. The alternative reads the ADT order as the role
   order (507, 506, 509, 508).
   Measuring the roles needs handlers that cannot storm: request each
   line with autoenable off, enable one at a time, and disable the line
   in the handler on its first call. With both FIFOs empty the first
   reading predicts 506 and 508 fire and 507 and 509 stay silent; the
   second predicts the reverse. That changes the driver and the
   overlay, is not needed for a working path, and needs its own
   pre-registered entry before it runs.
2. **PWGATE semantics.** Does `0x3` (closed) block engine MMIO or only
   the coprocessor start path? The stage-2 write step (`fw_seg` +
   confirm-write) has never run on any M3; the 2026-11-03 read is the
   only J613 gate measurement.
3. **iBoot preload on j613.** Does the loader populate the
   `themis_j51y` reservations at RUN (making the driver's
   `-ENODEV` preflight pass), or must the module carry the firmware?
   The wfk preloaded-fw receipt is t6030-scoped; the j613 RUN path has
   not been exercised. The community rows narrow it: no `themis`- or
   `ane`-named reserved-memory node exists at RUN on any of the three
   boot chains, so a preload would be unnamed inside an `asc-firmware`
   blob — the first run must dump the reserved-memory contents or the
   driver's probe result to settle it.
4. **The ascwrap start block.** The t6030 experiment found the standard
   CPU_CONTROL/RVBAR/SCRATCH layout but `RUNNING` never set
   (core-not-stopped). Whether j613's ascwrap starts differently — and
   whether CPU_STATUS ever reaches RUNNING there — is the first run's
   headline question.
5. **`ane-type = 176` decode.** The driver's per-type dispatch table has
   no 176 entry; what 176 selects (tile count? mailbox protocol version?)
   must come from the first run's identity registers.
6. **reg[1] and the mailbox position, read on j613.** Engine +
   0x1050000 is the reset-vector word on T6021 (measured there) and in
   this repo's H15 rows; the mailbox is expected at engine + 0x1408000
   (fact 1). The DAPF is not a candidate for reg[1]: the kernel tree
   has it at the fourth `dart-ane` window, `0x311804000`. This repo's
   T8122 stage-2 word list already holds the 8 bytes at reg[1] and the
   two mailbox control words at engine + 0x1408110 and + 0x1408114, but
   the only value this repo records from the 2026-11-03 j613 read is
   the gate word. The run must keep all three values. T6021 read
   `0x00020001` (enabled, empty) on both control words. All three
   addresses are below the range this repo's H15 driver refuses to
   read (engine + 0x1854000 to + 0x1c04000).
7. **The running-DT picture is now measured — what remains is the
   overlay's own correctness.** The community rows answer the old
   open question: at RUN the DT has no `ane` node, no `dart-ane`, no
   IRQ 525 and no ANE PMGR domains (facts 9–10), so "what the running
   DT showed" is settled for stock and aurora-m3 kernels alike. What
   the first run still must answer is whether the generated overlay's
   node binds cleanly on top of that bare tree — enabled status,
   resolved `interrupts`/`iommus`/`power-domains` phandles, and whether
   `omarchy-ane-probe` flips from `not-exposed` to a live register
   window. On a kernel that already carries the upstream node (fact 9)
   the overlay must not add a second `ane` node: the run first records
   whether `/proc/device-tree/soc/ane@310000000` exists, its `status`,
   its `interrupts` and which driver bound.
8. **Which firmware build the j613 preloads.** The upstream T8122 row
   names one firmware build and its node is marked
   `apple,firmware-preloaded`; the three community rows show two stub
   OS versions (fact 11). The run records the `/chosen` set and whether
   the driver in use accepts the preloaded image.

## Corrections, 2026-12-23 (re-analysis for row G301)

- Fact 1 called the wrapper window "the mailbox region" and reg[1] a
  companion of unknown role. The mailbox is one part of the wrapper,
  and reg[0] and reg[1] are both parts of the engine window.
- Fact 2 left 524 unexplained. It is the line the upstream driver uses,
  in the channel role.
- Missing fact 1 named roles ("engine done", "error") that had no
  source, and a method that cannot work: `/proc/interrupts` has a
  counter only for a line with a registered handler, so counters with
  no handler and no overlay entry do not exist.
- Missing fact 6 listed candidates (DAPF filter, mailbox second page,
  engine scratch) that had no source.
- Fact 9 and missing fact 7 read as if no kernel carries a T8122 ANE
  node. Upstream `main` does.
- Not re-checked: facts 3 to 7 and 10 to 12, the two later community
  rows, and the J615 result itself, which is another party's report.
