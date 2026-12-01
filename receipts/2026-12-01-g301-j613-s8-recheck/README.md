# G301 recheck — j613 (M3 Air, T8122) ANE mailbox node + four-interrupt block: confirmed / missing facts (wAX, 2026-12-01)

Row: G301 (M3). Independent re-analysis of the two sources Main named —
**S8**, Scott's j613 community row (running Linux device tree, record
`3bec43ce7fff370df201e18fcf78d27ad7c50c4b9419a64ae092a49668b20348`, deep,
kernel `7.1.12-2-10.2026092601-ARCH`, boot_id `2a0ce6cc73f6`, 2026-10-02;
local mirror `omarchy-mplus-private`
`receipts/2026-10-08-m3-community-data/3bec43ce7fff-deep-2026-10-02.json`,
raw archive re-fetched from the community endpoint and re-read) — and
**S1** (`receipts/2026-10-01-ane-every-soc/adt-27.0.txt`,
`== arm-io,t8122`, j613 declared same-as-j433 at line 239).

Prior notes this recheck sits on: w7h
`receipts/2026-11-27-g301-j613-mailbox-facts.md` (branch
`w7h-g301-j613-facts`), wAY
`receipts/2026-11-29-t8122-interrupt-mailbox-roles/README.md` (`36a772d2`,
branch `wAY/g301-t8122-facts`), wB1
`receipts/2026-11-30-g301-j613-s8-rescan/README.md` (`4ac50146`, branch
`wB1/g301-j613-s8-facts`). Every load-bearing claim below was re-verified
against the primary source; deltas from prior notes are marked **[delta]**.

Auxiliary sources re-read this pass: aurora-linux
`arch/arm64/boot/dts/apple/t8122-peripherals.dtsi` + `t8122-j615.dts` +
`t8122-coprocessors.dtsi` (checkout `f544726f752c`), the mainline
`t8122-j613.dtb` decompiled (omarchy-ane `--help/dtbs/`), and the S10
boot-ioreg plists (`/tmp/g301/{ane,dart-ane}.plist`, pinned by
`data/ane-soc/t8122.json` to `vivekpal1/om3archy dbf589eb`).

## Confirmed facts — the mailbox node

1. **The ADT has no ANE mailbox node.** The t8122 `ane` node is
   `iop,ascwrap-v6` with five `reg` windows and five interrupts; no
   mailbox child, no `interrupt-names` (S1 line 229; S10 `ane.plist`
   matches byte-for-byte: `reg` =
   `0x311400000+0x6c000, 0x311050000+0x4000, 0x310000000+0x2000000,
   0x2d0700000+0x18000, 0x2d0724000+0x4000`, `interrupts` raw
   `fb01 fa01 fd01 fc01 0c02` = 507 506 509 508 524, `ane-type` 0xb0=176,
   `role` "ANE", `iop-version` 1, `clock-ids` {330,329,328},
   `iommu-parent` → phandle 0x13b).
2. **The running DT on Scott's j613 has no ANE node at all** (S8, verified
   against the raw `ane.json`, not just the summary):
   `generation_probe` matched 0 on all nine patterns
   (`ane, iop-ane, ascwrap, exclave, sk-, sio-ane, dart-ane, ane-dart,
   t8020`); `ane_node_present` false; `mailbox` {}` — no mailbox node
   either; `dt_text` not captured. None of the 15 captured DART nodes is
   at `0x3118xxxxx` (dart-ane absent). No `/lib/firmware/apple/ane`, no
   `ane*` module; `/proc/interrupts` capture shows only
   `apple-dart fault handler` lines.
3. **The shipped mainline j613 DTB carries no ane node** — decompiling
   `t8122-j613.dtb` (dtbs set in this checkout) shows zero
   `ascwrap`/`ane@`/`dart-ane` nodes; the only "ane" string is a
   `label = "ane_sys"` on `power-controller@438` inside
   `power-management@2d0700000`. Same for j433/j434/j504/j615 in that
   set. **[delta: resolved, not open]** the node is *absent* on the
   mainline tree, not `status = "disabled"`.
4. **The aurora downstream tree *does* carry the node, disabled.**
   `t8122-peripherals.dtsi`: `ane@310000000` =
   `apple,t8122-ane`, three windows `engine 0x310000000+0x2000000`,
   `pmgr 0x2d0700000+0x18000`, `aux-0 0x2d0724000+0x4000`, **binds exactly
   one interrupt, AIC_IRQ 524**, `iommus = <&ane_dart0 0> <&ane_dart1 0>
   <&ane_dart2 0>` (three banks), five power-domains
   `ps_ane_sys, ps_ane_cpu, ps_ane_mpm, ps_ane_td, ps_ane_base`,
   `apple,firmware-preloaded`, `apple,firmware-iovas =
   <0x10000000000 0x100000c8000>`, five `apple,dapf-ranges` records,
   `status = "disabled"`. `t8122.dtsi` includes peripherals +
   coprocessors for every board. **j615 flips `&ane`, `&ane_dart0/1/2`
   to "okay"** (`t8122-j615.dts:202-217`); **j613 does not**
   (`t8122-j613.dts` never touches `&ane`) — on the aurora tree the j613
   DTB has the node present-but-disabled.
   `dart_ane_companion3` (`apple,t8122-dapf`, `filter@0x311804000`, the
   fourth ADT dart window) stays disabled even on j615.
5. **Every *other* T8122 ASC mailbox is a named four-IRQ block**, and
   none is the ANE's: `smc_mbox` 502-505, `aop_mbox` 371-374, `mtp_mbox`,
   `ans_mbox` (t8122.dtsi), `sio_mbox` 798-801 (t8122-coprocessors.dtsi)
   — all `apple,t8122-asc-mailbox`/`apple,asc-mailbox-v4`, all naming
   `interrupt-names = "send-empty", "send-not-empty", "recv-empty",
   "recv-not-empty"` over four consecutive lines.

## Confirmed facts — the four-interrupt block (ADT order 507 506 509 508, +524)

6. **The 4+1 shape is the ascwrap-v6 signature, not a j613 quirk.** Same
   `(n+1, n, n+3, n+2, e)` pattern repeats on every ascwrap-v6 node in
   S1: t6030 `559 558 561 560 576`; t6031 `965 964 967 966 983`
   (die 0) and `5061 5060 5063 5062 5079` (die 1); t8122
   `507 506 509 508 524`. (t8152 ascwrap-v8 `311 271 788 801 765` keeps
   five lines but breaks the pattern — Postoffice mailbox, do not map
   across.)
7. **524 is the engine IRQ.** The aurora node binds exactly 524 and no
   mailbox lines — consistent with the polled-completion driver
   (`platform_get_irq_byname "ane"` validates the line; replies are
   drained by polling IPI pending/ack, no request_irq). 524 is also
   dart-ane's IRQ 525 minus one (t6021 analog: ANE 884 = DART 885 − 1).
8. **Role inference (marked, not measured):** reading the four lines in
   ADT order against the asc-mailbox-v4 role order gives
   `507 = send-empty, 506 = send-not-empty, 509 = recv-empty,
   508 = recv-not-empty` — the pairs are numbered descending, which is
   why they look swapped. No source anywhere (`interrupt-names` absent
   from the ADT summary, from S10's ioreg, and from the running DT)
   confirms the line-to-role mapping. It must be measured.
9. **dart-ane is three banks plus a DAPF companion** (S10
   `dart-ane.plist` + S1): `dart,t8110`, IRQ 525, four reg windows —
   `ane_dart0 @0x311800000`, `ane_dart1 @0x311810000`,
   `ane_dart2 @0x311820000` + `filter@0x311804000` (the DAPF companion —
   the fourth ADT window is not a bank). `sid` = **{0, 13, 15}**,
   `sid-count` 16, `bypass-13` + `bypass-15` present → **only SID 0 is
   translated**. `dart-id` 23, `dart-options` 0x25, `page-size` 0x4000,
   `flush-by-dva` 1, `manual-availability` 1, `error-reflector` present,
   `dapf-instance-0` five records decoding to
   `{0x2a5468000-3, 0x2d0700438-b, 0x2d070c000-1b, 0x2d072682c-f,
   0x292468000-3}` — byte-identical to the aurora `apple,dapf-ranges`
   comment. **[delta: property is `sid` singular, not `sids` — wB1's
   substance correct.]**
10. **PMGR: five ANE domains in the ADT, one in the shipped DTB.** ADT:
    `ANE_SYS 0x2d0700438` parent `LMX4`; `ANE_MPM 0x2d070c000`,
    `ANE_CPU 0x2d070c008`, `ANE_TD 0x2d070c010` parents `ANE_SYS`;
    `ANE_BASE 0x2d070c018` parents `ANE_TD ANE_CPU`. Aurora binds all
    five (`power_words` order sys, cpu, mpm, td, base). The shipped
    mainline DTB keeps only `ane_sys` (`power-controller@438`, offset
    matches the ADT exactly) inside `power-management@2d0700000`
    (`reg` size 0x14000 — narrower than the ADT's 0x18000 pmgr window);
    `ANE_MPM/CPU/TD/BASE` domain nodes are **absent**, and no node
    exists at `0x2d0724000` (pmgr_ps/aux-0). **[delta: new fact.]**
11. **S8 running-DT extras (verified in raw archive):**
    - `reserved-memory`: `flash@10002710000` = phram, label `adt`,
      `0x68000` — **the boot ADT survives in RAM**, readable via
      /dev/mem on a running boot. Plus `flash@103de420000` phram
      `m1n1_stage2.log` (0x4000).
    - Two `apple,asc-mem` carveouts:
      `asc-firmware@10000a60000+0x9b4000` and
      `asc-firmware@10001b58000+0x41c000`, `iommu-addresses` decoding to
      contiguous IOVAs `0x10000000000+0x9b4000` and
      `0x100009b4000+0x41c000`; `isp-heap` `apple,asc-mem`
      `0x103de424000+0x230000` at IOVA `0x10000dd1000+0x230000`. The
      referenced iommu (phandle 152) is **not among the captured DART
      nodes** — unresolved which ASC it is.
    - The carveout sizes `0x9b4000`/`0x41c000` do **not** match
      upstream's `firmware-iovas` `{0xc8000, 0x2a4000}` — IOVA base 1
      matches the preload DVA but the regions are not a proven pair.
    - `pmgr_blocks`/`pmgr_domains` empty in the capture, yet
      `power-management@2d0700000` exists with live domains
      (`power-controller@1f0/@210` bound by the 0x2a1xxxxx DARTs) — the
      collector filtered, the PMGR block itself is present.

## Missing facts — what the first m3air run must answer

1. **The line-to-role mapping of 506/507/508/509.** Unanswerable from any
   tree (running DT has no node; ADT + ioreg have no `interrupt-names`;
   the aurora driver binds only 524). Measure: assert the wrapper
   mailbox (enqueue vs. drain) and record which AIC lines fire.
2. **Whether 524 asserts on a doorbell write** — it is bound but never
   requested under polled completion; confirm it is the consolidated
   engine/F2H line.
3. **Whether the two `apple,asc-mem` carveouts are the ANE preload
   regions** — sizes don't match `firmware-iovas`; resolve which ASC
   iommu-152 serves on the m3air boot.
4. **Whether the preload hand-off is mandatory on the m3air boot path**
   — loader-preloaded image at IOVA `0x10000000000`, or a preload shim /
   DTB `firmware-iovas` reservation. (Upstream marks T8122
   boot_qualified on the preloaded model, J615 cross-boot pin.)
5. **SCRATCH ready on real T8122** — must reach `ready 0x08042006`.
6. **`ioremap_np` scope** — confirmed necessary for DART banks and
   pwgate (posted writes reset the SoC); confirm it is also required for
   the wrapper/RVBAR/scratch windows before the first engine write.
7. **`cpu_control` semantics at `+0x1400044`** — the STOPPED→run decode
   vs the T6030-observed `0x30002a → 0x28` sequence.
8. **aux-0 window role** — DAPF protects the word at `+0x282c`
   (`0x2d072682c`); instrument first-touch.
9. **DAPF programming ownership** — five records at DART0 `+0x4000`;
   loader or driver, and must a bare-metal bring-up program them before
   ANE-initiated DMA.
10. **Mailbox CTRL word decode at `+0x8110/+0x8114`** (engine-relative)
    — read on T6030 only.
11. **Node/dt-overlay posture on the m3air boot — now sharper than
    wAY's "disabled vs absent":** on a mainline-class DTB the node is
    *absent* (verified: zero ane/dart-ane/mailbox nodes; only `ane_sys`
    survives, and the PMGR block is 0x14000-wide with the other four
    ANE domains and `pmgr_ps` missing). On an aurora-class DTB the node
    is *present-disabled* and j615's `&ane`/`&ane_dart*` "okay" stanza
    is the enable precedent. So the first run must answer: which DTB
    ships on m3air, and does the bring-up overlay carry (a) the whole
    node set (mainline) or just the enable bits (aurora), and (b) the
    four missing PMGR domain nodes — or does the driver poke
    `0x2d070c000+` directly (non-posted, per the M3 Pro PWGATE finding).

## Run shape for the first m3air boot

- Cheapest fact capture: **read `/dev/mem` at `0x10002710000+0x68000`
  (the `adt` phram)** — the full boot ADT including the ane node,
  interrupt properties, and any `interrupt-names` Apple ships — plus the
  reserved-memory list. One read-only boot, no driver. (Scott's S8 proves
  the phram exists on this exact machine; his collector didn't read it —
  `dtb_sha256_error: "needs root"`.)
- Items 1–2 are driver windows (mailbox assert + doorbell), gated on the
  overlay decision in item 11. Items 3–4 resolve with the carveout/iommu
  attribution from the same read-only boot (ioreg-free path: the running
  DT's `iommu-addresses` phandle 152 → the DART node it resolves to).

*Recheck note: wB1's 11-30 list survives verification in full; the deltas
above are the property-name fix (`sid`), the shipped-DTB PMGR/domain
detail (item 10/11), and the phandle-152 note. wAY's ten missing facts
remain the load-bearing list; S8 narrows item 10 as shown.*
