# G301 rescan — j613 (M3 Air, T8122) ANE mailbox node + four-interrupt block: confirmed / missing facts (wB1, 2026-11-30)

Row: G301 (M3). This rescan re-works the two sources Main named —
**S8**, Scott's j613 community row (running Linux device tree, record
`3bec43ce7fff370df201e18fcf78d27ad7c50c4b9419a64ae092a49668b20348`, deep,
Linux, 2026-10-02, in `omarchy-mplus-private` at
`receipts/2026-10-08-m3-community-data/3bec43ce7fff-deep-2026-10-02.json`),
and **S1** (`receipts/2026-10-01-ane-every-soc/adt-27.0.txt`,
`== arm-io,t8122`) — plus **S10** (`vivekpal1/om3archy` `dbf589eb`
`receipts/2026-11-12-t8122-macos-h15g/{ane,dart-ane}.plist`, the boot-ioreg
dump pinned in `data/ane-soc/t8122.json`), which postdates both prior notes.

Prior G301 notes: w7h `receipts/2026-11-27-g301-j613-mailbox-facts.md`
(branch `w7h-g301-j613-facts`) and wAY
`receipts/2026-11-29-t8122-interrupt-mailbox-roles/README.md`
(`36a772d2`, branch `wAY/g301-t8122-facts`). Neither analyzed S8's record
content; w7h noted it was cited only for `boards[3]`. This rescan is the
delta: what S8's running-DT record actually shows, what S10's boot ioreg
adds, and how the missing-facts list stands.

## Confirmed facts — S8 (running Linux DT on Scott's j613)

Kernel `7.1.12-2-10.2026092601-ARCH`, boot_id `2a0ce6cc73f6`, uptime 8600 s.

1. **The running Linux DT has no ANE node at all.** `generation_probe`
   matched 0 for every pattern: `ane`, `iop-ane`, `ascwrap`, `exclave`,
   `sk-`, `sio-ane`, `dart-ane`, `ane-dart`, `t8020`. `ane_dt_node` is
   `false`, `ane_dt_compatible` is `null`, `dt_text` was not captured.
   dmesg's `apple-dart` init list has no `0x3118xxxxx` bank — dart-ane is
   absent too. This answers wAY's missing-fact 10: on a 7.1.12 boot the
   node is not merely `status = "disabled"`, it is absent from the
   shipped/running tree.
2. **No mailbox IRQ is requested by anything.** `/proc/interrupts` (16
   captured lines) shows only `apple-dart fault handler` lines; nothing on
   506–509 or 524. With no node, nothing can bind them.
3. **The boot ADT survives in RAM.** `reserved-memory` carries
   `flash@10002710000` (`phram`, label `adt`, `0x68000`) — the 425 KB boot
   ADT blob, readable from a running boot via the phram/devmem window.
   Also `flash@103de420000` (`m1n1_stage2.log`, `0x4000`) and `isp-heap`
   (`apple,asc-mem`, `0x103de424000+0x230000`). A running-DT dump of the
   mailbox is not needed to get node facts — the ADT is on-machine.
4. **Two `apple,asc-mem` carveouts exist:**
   `asc-firmware@10000a60000+0x9b4000` and
   `asc-firmware@10001b58000+0x41c000`, `iommu-addresses` decoding to
   contiguous IOVAs `0x10000000000+0x9b4000` and
   `0x100009b4000+0x41c000` (iommu phandle 152). IOVA region 1 starts at
   the same base as upstream's preload DVA `0x10000000000` but the sizes
   (`0x9b4000`/`0x41c000` vs `0xc8000`/`0x2a4000`) do not match — the
   carveouts plausibly serve the preload hand-off but attribution is
   unconfirmed (missing fact 3 below).
5. No `/lib/firmware/apple/ane` directory, no `/sys/module/ane*` module —
   nothing on that boot ever touched the coprocessor.

## Confirmed facts — S10 (macOS 26B5112a boot ioreg, j613)

`ane.plist` is the boot-time IORegistry projection of the ADT `ane` node.

6. **Windows and interrupts match the ADT byte-for-byte.** `reg` =
   `0x311400000+0x6c000`, `0x311050000+0x4000`, `0x310000000+0x2000000`,
   `0x2d0700000+0x18000`, `0x2d0724000+0x4000`; `interrupts` raw =
   `fb01 fa01 fd01 fc01 0c02` = **507 506 509 508 524** in ADT order.
   `compatible` = `iop,ascwrap-v6`, `ane-type` = `0xb0` (176), `role` =
   `"ANE"`, `interrupt-parent` = `0x99`.
7. **No mailbox child node, no `interrupt-names` anywhere.** The single
   `IORegistryEntryChildren` entry is a driver-object stub (no name,
   no compatible). Combined with S1 (no `interrupt-names` in the whole
   ADT summary) and S8 (no node at all), **no source anywhere names the
   roles of the four-IRQ block** — the roles can only be measured, not
   read.
8. New pin-level facts: `clock-ids` = `{330, 329, 328}`; `power-gates` =
   `clock-gates` = `{0xd1, 0x185}`; `iop-version` = 1; `iommu-parent` →
   phandle `0x13b` (dart-ane); `segment-names` = `__TEXT;__DATA`;
   `function-mcc_dataset` present; `cpu-run-timestamp` set.
9. `dart-ane.plist`: `dart,t8110`, IRQ **525** (`0x20d`), four reg windows
   `0x311800000/0x311810000/0x311820000/0x311804000` — matching wAY's
   three-banks + DAPF-companion reading. **`sids` = {0, 13, 15},
   `sid-count` = 16, and `bypass-13` + `bypass-15` are present** — i.e.,
   only SID 0 is translated; SIDs 13/15 bypass the DART. `dart-id` = 23,
   `dart-options` = `0x25`, `page-size` = `0x4000`, `flush-by-dva` = 1,
   `manual-availability` = 1, `error-reflector` present,
   `dapf-instance-0` + three `dart-tunables-instance-N` blocks,
   instance-name table `TRAD/DARTLLT/DARTBRD/DARTBWR`.

## The four-interrupt block — confirmed vs. inference

- **Confirmed:** exactly four consecutive AIC lines 506–509 occupy slots
  0–3 of the ane `interrupts` array; 524 occupies slot 4. Every other
  T8122 ASC mailbox in S4 (`t8122.dtsi` 834/900/996/1060) is a
  four-consecutive-IRQ `apple,t8122-asc-mailbox`/`apple,asc-mailbox-v4`
  block named `send-empty, send-not-empty, recv-empty, recv-not-empty`.
  The t6030 ascwrap-v6 node carries the same five-line shape
  (`559 558 561 560 576`).
- **Inference (unchanged — confirmed by no source, including S8/S10):**
  slot mapping `507 = send-empty`, `506 = send-not-empty`,
  `509 = recv-empty`, `508 = recv-not-empty`; and `524` = the
  consolidated engine/F2H IRQ adjacent to dart-ane's 525 (t6021 analog:
  ANE IRQ 884 = DART 885 − 1). Mailbox window `0x311408000+0x4000`
  (engine `+0x1408000`, the ASC-wrapper `+0x8000` shape) likewise remains
  inference.

## Missing facts — what the first m3air run must answer

1. **The line-to-role mapping of 506/507/508/509.** Now sharpened: the
   mapping cannot come from any tree capture — the running DT has no node
   (S8), the ADT and boot ioreg carry no `interrupt-names` (S1/S10).
   It must be measured: drive the wrapper mailbox (enqueue vs. drain) and
   record which AIC lines fire. A `dtTool`/proc-dump answers nothing here.
2. **Whether 524 asserts on a doorbell write.** The polled-completion
   design never requests it; confirm it is the consolidated engine line.
   (wAY missing-fact 2, unchanged.)
3. **Whether the two `apple,asc-mem` carveouts are the ANE preload
   regions.** Sizes don't match upstream's `firmware-iovas`
   `{0xc8000, 0x2a4000}`; resolve which ASC each serves on the m3air boot
   (new — S8-only evidence).
4. **Whether the preload hand-off is mandatory on the m3air boot path**
   (wAY missing-fact 3, unchanged): loader-preloaded image at IOVA
   `0x10000000000`, or a preload shim / DTB `firmware-iovas` reservation.
5. **SCRATCH ready on real T8122**: must reach `ready 0x08042006`
   (wAY missing-fact 4).
6. **`ioremap_np` scope on the wrapper/RVBAR/scratch windows**
   (wAY missing-fact 5).
7. **`cpu_control` semantics at `+0x1400044`** (wAY missing-fact 6).
8. **aux-0 window role** — DAPF-protected word at `+0x282c`
   (wAY missing-fact 7).
9. **DAPF programming ownership** — five records at DART0 `+0x4000`
   (wAY missing-fact 8).
10. **Mailbox CTRL word decode at `+0x8110/+0x8114`** (wAY missing-fact 9).
11. **`status`/overlay question, restated.** S8 already shows the running
    tree ships no ane node on 7.1.12, so the open part is narrower:
    whether m3air's shipped DTB has the node disabled vs. absent, and what
    overlay a driver needs (wAY missing-fact 10).

## Run shape for the first m3air boot

- A proc-DT dump alone cannot resolve item 1 (no node exists to inspect).
  The cheap read-only capture is **`/dev/mem` at `0x10002710000+0x68000`
  (label `adt` phram)** — the full boot ADT with the ane node — plus the
  reserved-memory list, both obtainable in one boot. Everything else on the
  list is a driver window, gated on items 1–3.
