# J604 (T8132, base M4) H16 verification — first boot-time-DT-disabled ANE bring-up, stage 0+1 PASS

2026-12-12, omp-lab-local:w95 (devin/swe-2). First `ane_h16` ladder run on a
J604 (MacBook Pro 14-inch, M4, `apple,j604` / `apple,t8132`). The live DT
carries a complete `/soc/ane@500000000` node (`apple,t8132-ane`, engine +
pmgr + aux reg windows, five power-domains, iommus, `apple,firmware-preloaded`)
but marks it `status = "disabled"` — m1n1/DT quiesces the block. No
`/etc/omarchy-mac-boot` overlay loader exists on this image, so the node was
enabled at runtime with a one-shot kernel shim that applies a two-line
`status = "okay"` overlay via `of_overlay_fdt_apply` (CONFIG_OF_OVERLAY=y;
the packaged `t8132-ane-experimental.dts` was compiled but refused at apply:
its `interrupt-controller@381180000` target path does not exist on the
aurora t8132 DT, which puts the AIC at `381000000`).

## In-tree driver probe (ane_t6021, before the ladder)

Once the platform device existed, the in-tree driver bound and validated
the iBoot preload identity:

    ane_t6021 500000000.ane: H16 preload identity H16 T8132 26.6.2 25G83 J713 accepted
    ane_t6021 500000000.ane: H16 stage program refused before RUN, error -22
    ane_t6021 500000000.ane: H16 pre-RUN rollback complete; no CPU release

Firmware `26.6.2 (25G83)`, board J713 row — the conservative pre-RUN
refusal is the designed safe path; no CPU release, clean rollback.

## ane_h16 ladder (built from d26cac4, module unchanged through 73be0ebf)

`insmod ane_h16.ko optin=t8132 stage=dt`:

    stage=dt: soc=t8132 ane-type=0x100
    reg[0] pa=0x500000000 size=0x2000000 (engine)
    reg[1] pa=0x380700000 size=0x18000 (pmgr)
    dt irq cells=6 iommu cells=6
    pmgr words: ANE_SYS 0x570, ANE_MPM 0xc000, ANE_CPU 0xc008, ANE_TD 0xc010, ANE_BASE 0xc018
    engine-ro: RVBAR 0x1050000, CPU_STATUS 0x1600048, SCRATCH0-7 0x1880020, MBOX 0x1608000
    fw pin: apple/ane/h16_ane_fw_leto_j7x.macho size=0x17c000
    ADT: reserved-memory flash node present; adt seg0/seg1 phys+remap
         addresses logged (redacted here — preload locators stay in dmesg)
    ane_h16 RESULT stage=0 soc=t8132 verdict=PASS reason=dt-parse-only

`insmod ane_h16.ko optin=t8132 stage=status confirm_read=1`:

    attached 5 ANE power-domains
    ps ANE_SYS  off=0x570  value=0x23ff     actual=0xf pass=true
    ps ANE_MPM  off=0xc000 value=0x3ff      actual=0xf pass=true
    ps ANE_CPU  off=0xc008 value=0xf0003ff  actual=0xf pass=true
    ps ANE_TD   off=0xc010 value=0x3ff      actual=0xf pass=true
    ps ANE_BASE off=0xc018 value=0x3ff      actual=0xf pass=true
    RVBAR (0x1050000) = 0x10000000001 (latched)
    CPU_STATUS (0x1600048) = 0x30006a
    mbox a2i_ctrl (0x1608110) = 0x20001
    mbox i2a_ctrl (0x1608114) = 0x20001
    ane_h16 RESULT stage=1 soc=t8132 verdict=PASS reason=ps-guard+reads

Zero oops/panic; machine stayed up for the follow-on GPU workload.
SCRATCH words not read (`read_scratch` unset — the documented caution stands).

## Findings

1. **J604 is a second t8132 row**: FW 26.6.2/25G83 J713, preload identity
   accepted, all five power domains reach ACTUAL=0xf, RVBAR latched —
   the H16 block is alive and pmgr-managed on this board.
2. **The packaged t8132 overlay DTS does not fit the aurora DT**: it pins
   `/soc/interrupt-controller@381180000` (j604ap-ADT-derived); this DT has
   the AIC at `381000000`. The apply refused cleanly (`init_overlay_changeset
   ret=-22`, nothing half-applied). The live node already carries every
   property the overlay adds except `status`, so the minimal correct overlay
   for this DT is the status flip alone.
3. **stage=boot is not reachable from a live overlay**: it needs the DART
   nodes enabled plus boot-time IOMMU_RESV_RESERVED coverage (README-bringup)
   — a boot-path change, not a runtime one. Documented as the next rung.
4. `apply_overlay` remains t6040-only by design; on t8132 the DT already
   holds a complete disabled node, so a driver-side completion overlay is
   unnecessary — a status flip suffices.

## Evidence

- Kernel `7.3.0-11-1-ARCH`, DT compatibles `apple,j604 / apple,t8132`.
- Module: `ane/h16/ane_h16.ko` built at d26cac4 on the host
  (`make KERNELDIR=/usr/lib/modules/7.3.0-11-1-ARCH/build modules`);
  `git diff d26cac4..73be0ebf -- ane/h16` is empty.
- Shim: ~30-line module, `of_overlay_fdt_apply` over
  `target-path="/soc/ane@500000000" { status = "okay" }` (dtc -@, 213B
  blob). `of_overlay_remove` restores `disabled` on unload.
- Full dmesg capture: `dmesg.txt` in this directory (49 lines, verbatim).

Author-Model: devin/swe-2
