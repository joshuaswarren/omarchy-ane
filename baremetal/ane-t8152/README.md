# baremetal/ane-t8152 — BMN first step, rungs 0-3 (M6 ANE0)

The first bare-metal step toward the no-OS ANE node
(`docs/baremetal-ane-node-first-step.md` in omarchy-mplus-private):
a standalone payload for the M6 (T8152, board J873g) that powers the
engine through its PSD slots, reads the engine back, and programs the
ANE DART. It carries no firmware and no RTKit — rungs 4-6 are a later
PR.

- **rung 0 Alive**: banner; if the entry carried an FDT in x0 (the Aura
  stage-2 kernel-record contract, x0=dt at EL2/MMU-off), walks it for
  the `ane` node and dumps `ane-type`, the `reg` windows and the
  power/psd properties. Under the KIS flat-chainload path there is no
  FDT and the rung reports the constants fallback.
- **rung 1 Power**: PSD state-0 (run) request on slots 30 and 31 at
  `0x303a10000`, the pmgr-psd.c request/acknowledge handshake with the
  ADT `psd-timeout-ms` (1000 ms) per slot.
- **rung 2 Read**: `CPU_STATUS` (board: `0xa`), `IORVBAR` (board:
  `0x10000000001`), `SCRATCH0..7`, doorbell, IPI pending and ack, and
  the Postoffice status word. **Reads only.**
- **rung 3 DART**: probes the four T8110-family instances at
  `0x419800000`+`0x20000` (PARAMS3/4, ERROR latch, PROTECT locks),
  applies the ADT `dart-tunables-instance-*` records
  (`dart_tunables.h`, transcribed from `ane/h18/t8152-j873-ane-dart.dtsi`),
  builds APPLE_DART2 page tables for one scratch mapping at the ADT
  dma-range base `0x10000000000`, arms stream 0 on every instance with
  the shared table (`TTBR0` + `TCR0` = `TRANSLATE`|`FOUR_LEVEL` when
  the measured ias needs 4 levels — the boot-evidence value `0x9`),
  flushes the TLB, and re-reads each write back. It then probes the
  DAPF aperture at `0x419810000` **read-only** — the T8152 record
  format is unconfirmed and our dtsi ships no `dapf-instance-*` data —
  and closes with a buffer round-trip: fill a 16 KiB page, clean it to
  the point of coherency, and prove the leaf PTE written resolves back
  to the same physical page.

**The posted-write trap**: every engine-side access is a plain
non-posted load/store fenced with `dsb sy`; this payload writes only
the two PSD REQUEST words, the uart TX holding register, and the DART
windows rung 3 owns (the per-instance register program plus the
dart0 UNPROTECT/PROTECT lock words around the read-only DAPF probe —
no aperture-record writes). `check_payload.py` asserts no other
`mmio_w32` call-site exists.

**Console**: every line goes to the uart (when `UART_BASE` is set —
the J873g DockChannel MMIO base is not in the checked-in tables) AND to
a 4 KiB result log placed first in `.bss`, so the debug host can read
the proof over the host window without a live console.

**Draft row: build only, nothing runs on a Mac.** The chainload start
needs Main's same-hour word; see ACCEPTANCE.md for the run line, the
expected output, and the pass criteria.

```sh
make             # -> ane-t8152-payload.bin (aarch64-linux-gnu-gcc)
make check       # host checks: constants vs ane_h18_soc.c, write-site audit
./stage.sh       # build + stage on the kisd host; prints the run line
```

Sources: `ane/h18/ane_h18_soc.c` (T8152 windows, PSD slots, mbox),
`ane/h18/ane_h18.h` + `ane_h18_main.c` (PSD protocol),
`docs/ane-constants-t6021-t8152.md` (register offsets),
`drivers/iommu/apple-dart.c` + `io-pgtable-dart.c` in the vendored
omarchy-linux tree (T8110 register model, APPLE_DART2 PTE format),
`ane/h18/t8152-j873-ane-dart.dtsi` (instance windows, tunables),
`ane/h18/t8152-j873-ane-boot-dart.dts` (stream-0-on-all-four profile),
`docs/baremetal-ane-node-register-map.md` (PTE resolution + survival
rules), `docs/t6021-ane-bringup-findings.md` (the DAPF lock protocol).
