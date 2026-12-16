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

## Confirmed facts

1. **One ANE node, five reg windows, mailbox inside the node.** The
   t8122 ADT `ane` node is `compatible = iop,ascwrap-v6` — an ASC-wrapped
   mailbox, not a separate `ane-mailbox` node like t602x/t8112's
   `ane_mbox`. Windows: `0x311400000+0x6c000` (ascwrap wrapper = the
   mailbox region), `0x311050000+0x4000` (companion, role unconfirmed),
   `0x310000000+0x2000000` (engine, the 32 MB H16-class window),
   `0x2d0700000+0x18000` (pmgr view), `0x2d0724000+0x4000` (power-state
   page = the PWGATE window; word at +0x272c).
2. **Interrupts: five AIC lines `507 506 509 508 524`.** The
   four-interrupt block is two swapped pairs (507/506, 509/508) plus
   524. `dart-ane` has its own line 525, so 524 belongs to the ANE block.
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
   word (engine + 0x184c000) and acknowledges (engine + 0x1850000) —
   offsets follow macOS behaviour and are unmeasured on any H15 part.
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
    Oct-13 values come from the row's `quick.json` member,
    `ane_port.devicetree.boot.chosen` / `host.boot.*`; the dataset API's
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

1. **The four-interrupt role map.** Which of 507/506/509/508 is the
   mailbox recv, the send-empty, the engine done, and the error line —
   and what 524 is. Answerable safely from `/proc/interrupts` counters
   while servicing the pending/acknowledge pair in the existing poll
   mode: no handler registration, no overlay IRQ entries.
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
6. **The companion window's role** (`0x311050000+0x4000`): DAPF filter,
   mailbox second page, or engine scratch — no ADT name, no gate.
7. **The running-DT picture is now measured — what remains is the
   overlay's own correctness.** The community rows answer the old
   open question: at RUN the DT has no `ane` node, no `dart-ane`, no
   IRQ 525 and no ANE PMGR domains (facts 9–10), so "what the running
   DT showed" is settled for stock and aurora-m3 kernels alike. What
   the first run still must answer is whether the generated overlay's
   node binds cleanly on top of that bare tree — enabled status,
   resolved `interrupts`/`iommus`/`power-domains` phandles, and whether
   `omarchy-ane-probe` flips from `not-exposed` to a live register
   window.
