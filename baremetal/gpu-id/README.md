# baremetal/gpu-id — BMN GPU leg, milestones 0+1

Smallest bare-metal GPU contact for T8103 (the-13-inch-host, M1): powers the GPU's
PMGR chain (ps_pmp -> ps_gfx), reads the seven-word identity block and
the three core-mask words out of the SGX window, and prints the decode
on the debug uart. Chainloaded in RAM by the lab aura loader over the
KIS debug-USB path — no OS, no ASC firmware, no ESP writes.

**Draft row: build only, nothing runs on a Mac.** The chainload is a
lab-Mac test boot and needs Main's same-hour word under the
2026-11-28 boot-change rule. See ACCEPTANCE.md for the golden decode
and run notes. Sibling: baremetal/ane-add covers the ANE variant of
the same milestone set.

```sh
make          # -> gpu-id-payload.bin (needs aarch64-linux-gnu-gcc)
make check    # host checks: chain, offsets, golden decode
./stage.sh    # build + stage on the kisd host; prints the run line
```

Sources: `aurora-linux arch/arm64/boot/dts/apple/t8103{,-pmgr}.dtsi`
(the SGX gpu node and its ps_gfx <- ps_pmp power chain), `drm/asahi/regs.rs` +
`g18/identity.rs` (ID block at 0xd04000, CORE_MASK at 0xe01500, the
family/variant/counts decode), `ane/src/ane_tm.c` PMGR word semantics
(same protocol as baremetal/ane-add).
