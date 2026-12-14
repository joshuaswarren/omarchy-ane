# G301 re-analysis: j613 (M3 Air, T8122) ANE mailbox node and the four-interrupt block

Lane w7Y, 2026-12-14. Card G301(M3): re-analyze Scott's j613 community row
(the "S8 running DT" record) and the `arm-io,t8122` section of the in-repo
ADT digest for the ANE mailbox node and the four-interrupt block roles, and
write the confirmed-facts / missing-facts list the first m3air run must
answer.

This is the third pass. It revises `receipts/2026-12-10-g301-m3air-j613-facts/`
(whose last missing fact asked where the S8 row even was) and the w7Y branch
note `receipts/2026-12-03-g301-t8122-mailbox-facts/` (unmerged). What changed:
the S8 record is located and decoded below; `data/ane-soc/t8122.json` gained
source S10, a real J613 boot device tree (an `ane.plist` + `dart-ane.plist`
pair from a community fork); and the driver platform data was re-verified at
aurora HEAD.

## Sources

- S1: the in-repo ADT digest, `receipts/2026-10-01-ane-every-soc/`
  (`arm-io,t8122`, lines 227-237; j613 = "same as j433").
- S8: community record `3bec43ce7fff370df201e18fcf78d27ad7c50c4b9419a64ae092a49668b20348`
  (deep, Linux 7.1.12-2, published 2026-10-02) — Scott's j613 row, archived
  in the index repo at
  `omarchy-mplus-private/receipts/2026-10-08-m3-community-data/3bec43ce7fff-deep-2026-10-02.json`.
- S10: J613 boot device tree, OS build 26B5112a — the `ane` and `dart-ane`
  nodes with children, distilled into `data/ane-soc/t8122.json` fields
  `iommus`, `segment_ranges`, `dart.sid`, `dart.vm_base`, `dart.vm_size`,
  `dart.bypass`, `dart.page_size`.
- S11: `joshuaswarren/linux-aurora` (w93-m3-ane, post-#3159):
  `drivers/accel/ane/ane_fw_platform.c` `ane_t8122_platform`,
  `arch/arm64/boot/dts/apple/t8122.dtsi`, `t8122-peripherals.dtsi`,
  `t8122-j613.dts`, `t8122-j615.dts`.
- `ane/h15/README-bringup.md` (the 2026-11-03 J613 measurements),
  `ane/t6021/ane_t6021.h`, `docs/h15-volunteer.md`.

## CONFIRMED

1. **Target identity.** j613 = MacBook Air 13-inch M3 (2024), chip
   `apple,t8122`, H15, `ane-type` 176 (0xb0). One ADT row covers
   j433/j434/j504/j613/j615 (S1). S8's running tree reports
   `apple,j613 apple,t8122 apple,arm-platform`, model "MacBook Air (13-inch,
   M3, 2024)", os-fw-version 14.7, m1n1 v1.6.1-omarchy.aurora1, kernel
   7.1.12-2.

2. **There is no separate mailbox node.** The t8122 `ane` node is
   `iop,ascwrap-v6` — an ASC-wrapped IOP whose mailbox lives inside the
   wrapper window, not a sibling `ane_mbox` node like the direct-gens have.
   The driver pins `mailbox = 0x1408000` = wrapper+0x8000 =
   `0x311408000`, in the apple-asc-mailbox-v4 layout (FIFO status words
   mb+0x110/+0x114, TX at mb+0x800/+0x808, RX at mb+0x830/+0x838) (S11).
   The J613 boot tree agrees: the `ane` node's only DT-visible relation is
   `iommu-parent` to mapper-ane at stream 0 — no mailbox child (S10).

3. **Five reg windows, roles now all named.** Wrapper
   `0x311400000+0x6c000`; companion `0x311050000+0x4000` = the RVBAR window
   (driver `rvbar = 0x1050000` — this closes the "companion window role"
   question from the Dec-10 pass); engine `0x310000000+0x2000000`; pmgr
   `0x2d0700000+0x18000`; power-state page `0x2d0724000+0x4000` (the PWGATE
   window; gate word at +0x272c). Gates `ANE_CPU ANE-SYS-V` (S1, S11).

4. **Interrupts `507 506 509 508 524`.** The first four are the consecutive
   block 506..509 listed as swapped pairs {507,506} {509,508}; 524 is
   dart-ane IRQ 525 minus one (S1). The consecutive-four block is
   ascwrap-v6-specific, re-verified across the digest: t6030
   `559 558 561 560`+576, t6031 die0 `965 964 967 966`+983, t6031 die1
   `5061 5060 5063 5062`+5079. ascwrap-v8 (t8152) lists five non-consecutive
   lines including its dart-1 (788); the direct `ane,t8020` gens carry only
   the dart-1 line. Within-pair roles are NOT derivable from order alone.

5. **506..509 are unclaimed in the kernel tree.** `smc_mbox` owns 502-505 —
   the block directly below — in ascending `send-empty, send-not-empty,
   recv-empty, recv-not-empty` order, and every named t8122 asc-mailbox node
   is four consecutive lines in that order (S11 `t8122.dtsi`). The in-tree
   `ane@310000000` binds exactly one line, 524; the three `ane_dart*` nodes
   share 525; the fourth dart-ane window `0x311804000` is the
   `apple,dapf` filter `dart_ane_companion3` (S11
   `t8122-peripherals.dtsi:144-215`).

6. **The in-tree node matches S8's negative space.** `ane@310000000`
   (`apple,t8122-ane`) carries engine/pmgr/aux-0 windows, IRQ 524,
   `iommus = ane_dart0/1/2` stream 0 each, all five power domains,
   `ane-type` 0xb0, `firmware-preloaded`, five `dapf-ranges`, and
   `firmware-iovas = {0x10000000000, 0x100000c8000}` (S11). j615's dts sets
   it `okay`; j613's leaves it `disabled`. S8's kernel 7.1.12 running tree
   had no ane node at all (`ane_dt_node: false`, `generation_probe` all
   zero, 15 enumerated darts with none at 0x3118xxxxx, no ANE pmgr
   domains, no ANE IRQ lines) — same picture, older kernel.

7. **Driver IRQ model.** `interrupt_count = 1`,
   `irq_role = ANE_FW_IRQ_UNKNOWN` (S11). The driver takes the DT's single
   line (524) as one uncharacterized interrupt and otherwise polls: pending
   word at engine+0x184c000, acknowledge at engine+0x1850000. The
   four-block plays no role in the current driver.

8. **Preload layout confirmed on real j613 hardware.** The driver's pinned
   profile (a 26B123 build) places TEXT `0xc8000` then DATA `0x2a4000` at
   DVA `0x10000000000`. The J613 boot tree's `segment-ranges` (build
   26B5112a) measure exactly that: TEXT phys `0x100009c4000` iova
   `0x10000000000` size `0xc8000`, DATA phys `0x100015d0000` iova
   `0x100000c8000` size `0x2a4000` (S10). This closes the "j613 preload
   layout" question for the pinned sizes; the physical reservations are
   per-boot and still need a live read.

9. **DART map confirmed.** dart-ane sid set {0,13,15} of 16, vm
   `0x10000000000 + 0x30000000000`, page 16384, bypass streams 13 and 15
   (S10) — consistent with the in-tree `iommus` stream-0 binding and the
   driver's DAPF bank at DART0+0x4000, 5 records, `dart_params = 0x8`.

10. **Firmware.** `h15_ane_fw_themis_j51y.im4p`, 1605657 bytes, unencrypted
    Mach-O, FUD/preloaded by the boot chain (S2/S3 in t8122.json). The stub
    os-fw on S8 is 14.7 — an unmeasured build (no full image exists for it),
    so which firmware build the m3air stub preloads is NOT pinned.

11. **Measured on real J613 already.** Stage-2 read, 2026-11-03: the PWGATE
    word `0x2d0724000+0x272c` read `0x3` (closed) with all five power
    domains on. Stage-6 DART attach on J613 gave three live streams, and
    with `map_fw=1` plus an owned image the DART no longer faults
    (`ane/h15/README-bringup.md`).

12. **S8's reserved-memory is not ANE's.** Its running tree has five
    reserved-memory children: two `apple,asc-mem` `asc-firmware` carve-outs
    (`0x10000a60000/0x9b4000`, `0x10001b58000/0x41c000`) and `isp-heap`
    (`0x103de424000/0x230000`), all under one iommu phandle (152) at
    contiguous IOVAs 0, 0x9b4000, 0xdd0000 — a span of exactly 0x1000000 at
    the bottom of some IOP's map, not the ANE window (whose firmware sits
    at 0x10000000000). Phandle 152's target node is outside the captured
    set, so the record cannot name the owner — but an `isp-heap` sibling on
    the same iommu points at the display/ISP IOP, not the ANE. A boot whose
    tree has no ane node plausibly has no ANE carve-out at all.

13. **Standing hazards.** A mismapped mailbox line stormed ~700 kHz of
    hardirq on T6021 — probe IRQ lines one at a time, never bind blind. An
    enabled DART node hung a T6030 at boot — keep `ane_dart*` disabled until
    the stage that needs them. The 2026-11-03 J613 stage-5 write run died at
    4.8 s: kernel journal lost, pstore empty, only the module's own run-log
    file survived.

## MISSING — what the first m3air run must answer

1. **Are 506..509 the ANE mailbox IRQs at all?** Unclaimed in the kernel
   tree, directly above smc_mbox's 502-505, assigned to the `ane` node by
   the ADT — consistent with the v6 wrapper exposing its embedded IOP's
   mailbox lines, but they could also be four engine lines
   (doorbell/completion/error) in the vendor's own order. Test: capture
   /proc/interrupts counts for 506-509 around a mailbox exchange; a line
   that fires exactly on iop→host traffic is a recv line.

2. **Within-block role order.** If they are mailbox lines, two readings:
   (a) hardware-number convention like every named t8122 mailbox —
   506=send-empty, 507=send-not-empty, 508=recv-empty, 509=recv-not-empty;
   (b) ADT record order = kernel name order — 507=send-empty,
   506=send-not-empty, 509=recv-empty, 508=recv-not-empty. The pairs split
   {507,506}=send / {509,508}=recv either way; only unmasking one line at a
   time resolves the within-pair roles. No mailbox binding ships until this
   is measured.

3. **Role of 524.** The driver marks it UNKNOWN. Candidates: engine
   doorbell/completion (the pending/ack pair), the dart-1 recv convention
   of the direct gens, or a fault line. Test: with `&ane` enabled, watch
   whether 524 fires per submission and whether the pending word moves.

4. **The H15 mailbox register truth table.** On the H16-path code the
   +0x110/+0x114 words are FIFO flags (send-full bit16, recv-empty bit17),
   not the T6030 idle signature. Read both words and +0x800..+0x838 after
   power-on and record actuals — never measured on any M3.

5. **What the boot chain actually preloads on m3air.** The qualified driver
   profile is a 26B123 build; the one measured j613 boot ADT is 26B5112a;
   S8's stub is 14.7-era and unpinned. Read the running tree's
   `firmware-iovas` / reserved-memory on the first boot and record which
   build lands — plus whether the pinned sizes hold.

6. **Whether the running tree exposes `&ane` at all.** j613's dts leaves
   it `disabled` and the module binds only to an enabled ane node, so the
   first run needs the overlay path (or a j613 enable) — decide which
   before the run, not during it.

7. **CPU start/stop on M3.** `run` is pinned at control bit 4; the bit-5
   stop step is a t8152 inference. Does CPU_STATUS ever reach RUNNING on
   j613 — the T6030 experiment saw `core-not-stopped`, and the Nov-3 J613
   write run died mid-boot. This is the gating unknown for every later
   stage.

8. **The phandle-152 question, live.** Resolve which IOP owns the asc-mem
   carve-outs on m3air's own running tree (S8's archive lacks the target);
   if ANE carve-outs appear only when the ane node is enabled, note the
   sizes for the stage/heap budget.

9. **RTKit HELLO from the preloaded build.** Expected on the AP-direct
   backend (boot-qualified on J615) — confirm the m3air-preloaded image's
   patchbay digest against a pinned profile before trusting firmware
   identity.

10. **DART revision.** The t8122 MMIO profile keys on a rev-2.0 PARAMS3
    signature; read it on j613 before enabling any dart stream — the
    DART-enable boot-hang precedent stands.

## Non-goals

Public-repo hygiene per AGENTS.md: no host addresses, serials, or endpoint
names. `m3air` is a fleet-internal name; any published row says "MacBook Air
13-inch M3 (2024)". Never push to or open PRs on non-joshuaswarren repos;
aurora work goes through the fork.
