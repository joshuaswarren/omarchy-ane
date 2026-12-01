# baremetal/ane-t8152 — BMN first step, rungs 0-2 (M6 ANE0)

The first bare-metal step toward the no-OS ANE node
(`docs/baremetal-ane-node-first-step.md` in omarchy-mplus-private):
a standalone payload for the M6 (T8152, board J873g) that powers the
engine through its PSD slots and reads the engine back. It carries no
firmware, no DART tables, no RTKit — rungs 3-6 are a later PR.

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

**The posted-write trap**: every engine-side access is a plain
non-posted load/store; this payload writes only the two PSD REQUEST
words and the uart TX holding register. `check_payload.py` asserts no
other `mmio_w32` call-site exists.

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
`docs/ane-constants-t6021-t8152.md` (register offsets).
