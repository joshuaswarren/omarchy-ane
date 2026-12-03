# G301 re-analysis: T8122 (M3 / j613) ANE mailbox node and the four-interrupt block

Lane w7Y, 2026-12-03, host omp-lab-local. Card G301(M3): re-analyze Scott's
j613 community row and the `arm-io,t8122` section of `adt-27.0.txt` for the
ANE mailbox node and the four-interrupt block roles, and write the
confirmed-facts / missing-facts list the first m3air run must answer.

Supersedes `~/scratch/main/2026-11-27-w92-g301-t8122-ane-facts.md` (w92). Two
things changed since that note: the aurora tree gained an in-tree
`apple,t8122-ane` node and driver platform data (see S10, S11), so several of
w92's missing facts are now confirmed by code; and the j613-specific deltas
matter now that the in-tree kit is J615-qualified.

## Sources

- S1 `receipts/2026-10-01-ane-every-soc/adt-27.0.txt` lines 227-238
  (`arm-io,t8122`; macOS 27.0 26A428 lab receipt).
- S4 aurora-silicon/linux checkout `~/scratch/d5/linux`,
  `arch/arm64/boot/dts/apple/t8122.dtsi`, `t8122-peripherals.dtsi`,
  `t8122-pmgr.dtsi`, `t8122-j615.dts`.
- S8 community record `3bec43ce7fff370df201e18fcf78d27ad7c50c4b9419a64ae092a49668b20348`
  (deep, Linux 7.1.12-2, 2026-10-02) — Scott's j613 row; running-DT probes.
- S10 `~/scratch/d5/linux/drivers/accel/ane/ane_fw_platform.c` `ane_t8122_platform`,
  `ane_h16_boot_data.h` (`ane_h15_mmio_t8122`, `ane_h15_build_t8122_26b123`,
  `ane_h15_preload_26b123_j615`), `ane_h16_backend.c` (`ane_h16_mailbox`),
  `ane_t6021_rtclient_main.c` (bind table, hello_wait_ms note).
- S11 omarchy-ane `tools/j615-ane-kit/` (#495): in-tree DRM ABI-3 proof kit,
  preflight expects `abi=3 chip_family=15`.
- `ane/h15/run-stage-sources.md`, `ane/h15/README-bringup.md`,
  `ane/h15/t8122-ane-experimental.dts`, `ane/t6021/ane_t6021.h` (precedents).

## CONFIRMED

1. **Target identity.** j613 = MacBook Air 13-inch M3 (2024), chip
   `apple,t8122`, H15 generation, `ane-type` 0xb0. The ADT gives j613 "same as
   j433" — one row covers j433/j434/j504/j613/j615 (S1). S8's running DT
   reports the same board (`apple,j613 apple,t8122`, os-fw 14.7, kernel
   7.1.12-2, m1n1 v1.6.1-omarchy.aurora1).

2. **ANE node (ADT).** `iop,ascwrap-v6`, five reg windows: wrapper
   `0x311400000+0x6c000`, RVBAR block `0x311050000+0x4000` (engine+0x1050000),
   engine `0x310000000+0x2000000`, pmgr `0x2d0700000+0x18000`, aux
   `0x2d0724000+0x4000` (pmgr+0x24000, the power-state register block per
   `README-bringup.md:238`). Gates `ANE_CPU ANE-SYS-V` (S1).

3. **Interrupts (ADT).** `507 506 509 508 524`. The first four are the
   consecutive block 506..509 listed as pairs {507,506} {509,508}; the fifth,
   524, is dart-ane IRQ 525 − 1 (S1). The consecutive-four-block pattern is
   ascwrap-v6-only across the ADT: t6030 `559 558 561 560`+576, t6031
   `965 964 967 966`+983, t6031 die1 `5061 5060 5063 5062`+5079. The direct
   `ane,t8xxx` nodes (t6021, t8112) carry only the dart−1 line; ascwrap-v8
   (t8152) carries five non-consecutive lines including dart−1 (788).

4. **No kernel node claims 506..509.** `t8122-peripherals.dtsi` binds IRQ 524
   to `ane@310000000` and IRQ 525 to `ane_dart0/1/2`; a tree-wide grep finds no
   `AIC_IRQ` 506/507/508/509 user (S4). `smc_mbox` owns 502-505, the block
   immediately below the ANE four-block, in ascending
   `send-empty, send-not-empty, recv-empty, recv-not-empty` order — every
   `apple,t8122-asc-mailbox`/`apple,asc-mailbox-v4` node in t8122.dtsi is four
   consecutive ascending IRQs named that way, reg = ASC base +0x8000 sized
   0x4000 (e.g. sep_mbox 318-321, pmp_mbox 621-624) (S4).

5. **ANE mailbox base.** `ane_t8122_platform.mailbox = 0x1408000` =
   wrapper+0x8000 = `0x311408000` (S10). The H16 backend reads FIFO status
   `mb+0x110` bit16 (send full) and `mb+0x114` bit17 (recv empty), TX pops at
   `mb+0x800`/`mb+0x808`, RX reads `mb+0x830`/`mb+0x838` — the
   apple-asc-mailbox-v4 layout (S10 `ane_h16_mailbox`). So the mailbox
   transport is confirmed-in-code on the AP-direct path; the ADT simply does
   not name the node.

6. **The in-tree node exists now.** `ane@310000000`
   (`compatible = "apple,t8122-ane"`) carries engine/pmgr/aux-0 windows, one
   interrupt (524), `iommus = ane_dart0/1/2`, all five power domains,
   `apple,ane-type = 0xb0`, `apple,firmware-preloaded`, and five
   `apple,dapf-ranges` (S4 `t8122-peripherals.dtsi:173-215`). All five pmgr
   domains (ane_sys +0x438, ane_mpm/c000, ane_cpu/c008, ane_td/c010,
   ane_base/c018 with parents TD+CPU) exist upstream in `t8122-pmgr.dtsi`,
   matching the ADT. Enabled `status="okay"` on j615 only;
   j613's dts does not enable it — matching S8's `ane_dt_node: false` and
   `generation_probe` all-zero.

7. **Driver IRQ model.** `ane_t8122_platform.interrupt_count = 1`,
   `irq_role = ANE_FW_IRQ_UNKNOWN` (S10). The driver takes the DT's single
   line (524) as one uncharacterized IRQ; H16-family platforms use
   `IRQ_CHANNELS` (channel wakeup). Pending/ack MMIO pair is
   `irq_status = +0x184c000`, `irq_ack = +0x1850000` — the read-pending /
   write-back pair macOS services (`README-bringup.md:276-280`). The
   four-block plays no role in the driver: it polls.

8. **Boot path values (driver-pinned for 27.2 26B123).**
   `cpu_control = 0x1400044` (wrapper+0x44, same offset as T6021),
   `rvbar = 0x1050000` (reg[1] confirmed as the RVBAR window),
   `run = 0x10` (bit 4), `ready = 0x08042006`, `scratch = +0x1840050`,
   `doorbell/IPI = +0x1844000` (S10 `ane_h15_build_t8122_26b123`).

9. **Firmware.** `h15_ane_fw_themis_j51y.im4p`, 1605657 bytes, FUD/iBoot
   preloaded (`apple,firmware-preloaded`; S3). Driver preload record for
   J615/27.2: TEXT 0xc8000 + DATA 0x2a4000 at DVA
   `0x10000000000..0x100000c8000`, patchbay cells GKTS/ECAP/ARcM mutable,
   ABOI/ZSOI fixed (S10). S8's reserved_memory shows two `apple,asc-mem`
   `asc-firmware` carve-outs (`0x10000a60000/0x9b4000`,
   `0x10001b58000/0x41c000`) hanging off iommu phandle 152 — candidate ANE
   firmware regions, unlabeled.

10. **Standing hazard.** A mismapped mailbox level IRQ stormed at ~700 kHz on
    T6021 — one CPU of hardirq (`ane_t6021_rtclient_main.c:212-221`;
    `README-bringup.md:514-517`). This is why the overlay carries no IRQs and
    why the four-block must be probed one line at a time, never bound blind.
    An enabled ANE DART node hung a T6030 at boot (`README-bringup.md:590`).

## MISSING — what the first m3air (j613) run must answer

1. **Are 506..509 the ANE mailbox IRQs at all?** The block is unclaimed in the
   kernel DT, sits directly above smc_mbox's 502-505, and the ADT assigns it
   to the `ane` node itself — consistent with the v6 wrapper exposing its
   embedded IOP's mailbox IRQ lines. But it could also be four engine lines
   (doorbell/completion/error) in xnu's own order. Test: capture
   /proc/interrupts counts for 506-509 before/around a mailbox exchange; a
   line that fires exactly on iop→host traffic is a recv line.

2. **Within-block role order.** If they are mailbox lines, two readings:
   (a) hardware-number convention like every named t8122 mailbox —
   506=send-empty, 507=send-not-empty, 508=recv-empty, 509=recv-not-empty;
   (b) ADT record order = kernel name order — 507=send-empty,
   506=send-not-empty, 509=recv-empty, 508=recv-not-empty. The pairs split
   {507,506}=send / {509,508}=recv either way; only unmasking one line at a
   time resolves the within-pair roles. Do not ship a mailbox binding until
   this is measured.

3. **Role of 524.** The driver marks it UNKNOWN. Candidates: engine
   doorbell/completion (the +0x184c000/+0x1850000 pending-ack pair), the
   dart−1 recv convention of the direct gens, or a fault line. Test: with
   `&ane` enabled, watch whether 524 fires per submission and whether the
   pending word at engine+0x184c000 changes.

4. **j613 preload layout.** The driver's only t8122 preload profile is
   "M3 Air (J615) 27.2" (TEXT 0xc8000 + DATA 0x2a4000). j613 shares the ADT
   row but the loader supplies per-boot reservations; first run must read the
   running DT's `apple,firmware-iovas`/reserved-memory and confirm the digest
   profile fits — or record a j613 profile.

5. **Which asc-mem carve-out is ANE's.** Resolve iommu phandle 152 in the
   j613 running DT: if it is `ane_dart0` (`iommu@311800000`), the two
   `apple,asc-mem` regions are ANE firmware carve-outs and their sizes fix the
   stage/heap budget. S8 cannot answer this — its archive lacks the phandle
   target.

6. **DART revision.** `ane_h15_mmio_t8122` keys on PARAMS3 = 0x2a2a0200
   (rev 2.0, DAPF bank at DART0+0x4000, 5 records). Read it on j613 before
   enabling any dart stream; the DART-enable boot-hang precedent stands
   (keep darts disabled until the bring-up stage that needs them).

7. **Mailbox CTRL signature.** The T6030 precedent reads 0x20001 at
   wrapper+0x110/+0x114; on the H15 path those words are FIFO flags
   (bit16/bit17), not an idle signature. First run: read both words and the
   +0x800..+0x838 regs after power-on and record actuals — j613 is the first
   chance to pin the H15 mailbox register truth table.

8. **RTKit HELLO on j51y.** The AP-direct backend runs RTKit over the
   mailbox and is boot-qualified on J615, so HELLO is expected — but j613's
   os-fw is 14.7 per S8 while the qualified profile is macOS 27.2 26B123.
   Confirm which iBoot-preloaded build lands on m3air and that its patchbay
   digest matches a pinned profile before any run that trusts firmware
   identity.

9. **CPU stop path.** `run = 0x10` (bit 4) is pinned; the bit-5 stop step was
   a T8152 inference — on m3air confirm CPU_STATUS transitions and which
   control bits the H15 engine honors before trusting stop.

## Non-goals

Public-repo hygiene per AGENTS.md: no host addresses, serials, or endpoint
names. `m3air` is a fleet-internal name; any published row says "MacBook Air
13-inch M3 (2024)". Never push to or open PRs on non-joshuaswarren repos;
aurora work goes through the fork.
