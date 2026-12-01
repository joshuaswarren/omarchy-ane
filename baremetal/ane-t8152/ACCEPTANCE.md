# ane-t8152 payload — acceptance

Scope: rungs 0-2 of `docs/baremetal-ane-node-first-step.md` on the M6
(J873g) ANE0. Rungs 3-6 (DART, HELLO, START, matvec) are not in this
image.

## Entry contract

Two entry paths, one image:

- **KIS flat chainload** (same as baremetal/ane-add, baremetal/gpu-id):
  image at `LOAD_ADDR` (default `0x830000000`), physical == virtual,
  registers unspecified.
- **Aura stage-2 kernel record**: `x0` = prepared FDT physical address,
  entered at EL2 with MMU and caches off, interrupts masked
  (`aura/src/kboot.c` `kboot_boot_t8152` + `main.c` handoff).

`_start` saves `x0` before the bss clear; rung 0 parses the FDT only if
it carries the `0xd00dfeed` magic.

## Register program

| step | action | addresses |
|---|---|---|
| rung 0 | print banner; if FDT: walk nodes, dump `ane*` `ane-type`, `reg`, power/psd props | x0 |
| rung 1 | write PSD REQUEST = 0, poll VALID bit0 then STATUS[2:0]==0, 1000 ms per slot, slots 30 then 31 | `0x303a10000 + (slot<<8)`, REQUEST +0x90, STATUS +0x80, VALID +0xbc, DIAG +0xa0 |
| rung 2 | read and print | CPU_STATUS `0x419600048`, IORVBAR `0x419050000`, SCRATCH0..7 `0x4198a0024+4i`, DOORBELL `0x4198a4000`, IPI_PENDING `0x4198ac000`, IPI_ACK `0x4198b0000`, POFF_STATUS `0x316010c20` |

Writes this image performs: PSD REQUEST (slot 30), PSD REQUEST (slot
31), uart UTXH if `UART_BASE` != 0. Nothing else. The PSD windows are
pmgr-side, not engine-side; the posted-write trap does not apply, and
each write is followed by `dsb sy`.

## Pass criteria (per the first-step doc)

- One line per rung over the console/log, and the rung halts visibly on
  failure (parks at `wfe`, never resets silently).
- **rung 0 PASS**: banner + FDT walk output (or the explicit no-FDT
  line under the KIS path).
- **rung 1 PASS**: both slots acknowledge state 0 within 1000 ms.
- **rung 2 PASS**: all reads return; IORVBAR is expected to read
  `0x10000000001` and CPU_STATUS `0xa` on a cold boot (reported, not
  asserted — a post-shutdown core reads differently).
- Final line `ANE_T8152_RESULT PASS` (or FAIL) then park.
- The machine stays VDM-recoverable: no interrupt is unmasked, no
  watchdog touched, no memory outside the payload image and the named
  MMIO windows is written.

## Run line (when Main's word lands)

```
LDR=/var/tmp/ane-t8152-payload-<sha>.bin LOAD_ADDR=0x830000000 kis-run
```

Expected output (KIS path):

```
ane-t8152 payload: BMN first step, rungs 0-2
log @0x...
rung0: no FDT in x0 (KIS path) — constants fallback
rung0: PASS
rung1: psd request slot 0x000000000000001e
  ack status 0x...
rung1: psd request slot 0x000000000000001f
  ack status 0x...
rung1: PASS
rung2: CPU_STATUS  0x000000000000000a
rung2: IORVBAR     0x0000010000000001
  ...
rung2: PASS
ANE_T8152_RESULT PASS
```

## Host checks (done now, no Mac)

`make check`: 17 PASS — the five MMIO bases equal the checked-in
`ane_t8152_soc` row, all T8152 offsets present in regs.h, every
`mmio_w32` call-site writes a PSD or UART word, image links.

## Known gaps before the on-device run

- `UART_BASE` for the J873g DockChannel debug UART is not in the
  checked-in tables; the payload still logs to RAM. Set
  `make UART_BASE=0x...` once measured.
- PSD slot-30-only vs 30+31: the h18 driver defaults `psd_slots=1`
  (slot 30 alone powered rung-equivalents on the module path). This
  payload requests both per the first-step doc's wording; if slot 31's
  acknowledge times out the engine-side reads still run only when both
  slots ack — reconsider to 30-only on the first failure readout.
