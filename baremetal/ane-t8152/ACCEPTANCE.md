# ane-t8152 payload — acceptance

Scope: rungs 0-6 of `docs/baremetal-ane-node-first-step.md` on the M6
(J873g) ANE0. Rung 6 runs the pinned 256-wide fp16 weighted matvec
through the IO ring and checks the output digest. Rung 4 takes the
`CPU_CONTROL.RUN` write early — the RTKit
HELLO has no sender until the coprocessor runs, and the kernel does the
same inside `ane_h18_core_start`; rung 5 then runs the shipped-system
SCRATCH handshake (the kernel's `handshake=1` + `hs_chan=1` scope),
which is this chip's "START": the staged firmware reaches command-ready
with its channel rings live.

## Entry contract

Two entry trampolines, one flat image (#717):

- **offset `0x000` — aura stage-2 kernel record**: `x0` = prepared FDT
  physical address, entered at EL2 with MMU and caches off, interrupts
  masked (`aura/src/kboot.c` `kboot_boot_t8152` + `main.c` handoff).
- **offset `0x800` — chainload stub entry** (KIS included): `x0` =
  `BootArgs` physical address; the ADT/FDT pointer is
  `boot_args.devtree` at `+0x60`. The stub copies the image to
  `new_base` and branches to `new_base + 0x800`
  (`docs/baremetal-ane-node-entry-contract.md`, aura `src/chainload.c`).

Each trampoline flags its mode in `x20` before falling into `_start`;
`_start` saves `x0` and the mode before the bss clear and resolves the
pointer: the kernel record (offset 0x000) hands an Apple FDT in `x0`;
the chainload entry (offset 0x800) hands `boot_args.devtree`, which is
the **ADT** — the ADT's binary node/property format has no `0xd00dfeed`
header. Rung 0 walks the ADT on the chainload route (the flattened
Apple format of `tools/ane_adt_scan.py`, bounded by `devtree_size`
from `+0x68`, 16 MiB cap when the field is 0) and prints
`rung0: adt @0x...` plus the same node dump the FDT route prints; it
falls back to `rung0: chainload ADT hand-off (no ADT parse) —
constants fallback` only when the pointer is null or the records are
malformed. The kernel-record route prints `rung0: no FDT in x0 —
constants fallback` when `x0` is null or fails the `0xd00dfeed`
check. Nodes are named `ane0`/`dart-ane0` on both routes, not
Linux's `ane@419600000` unit-address form.

## Register program

| step | action | addresses |
|---|---|---|
| rung 0 | print banner; walk the handed-over tree (FDT on the kernel record, ADT on chainload), dump `ane*` `ane-type`, `reg`, power/psd props, `dart-ane*` dapf props | x0 |
| rung 1 | write PSD REQUEST = 0, poll VALID bit0 then STATUS[2:0]==0, 1000 ms per slot, slots 30 then 31 | `0x303a10000 + (slot<<8)`, REQUEST +0x90, STATUS +0x80, VALID +0xbc, DIAG +0xa0 |
| rung 2 | read and print | CPU_STATUS `0x419600048`, IORVBAR `0x419050000`, SCRATCH0..7 `0x4198a0024+4i`, DOORBELL `0x4198a4000`, IPI_PENDING `0x4198ac000`, IPI_ACK `0x4198b0000`, POFF_STATUS `0x316010c20` |
| rung 3 | DART probe: read PARAMS3/PARAMS4/ERROR/PROTECT/PROTECT_LOCK per instance; apply ADT tunables (RMW); clear all TCR/TTBR; ENABLE_STREAMS=`0xffffffff`; ERROR_MASK=0; TTBR0=VALID\|(pa>>14<<2); TCR0=TRANSLATE\|FOUR_LEVEL(4-lvl); TLB flush-all — gen3/SPTM flush, one 16-byte record per SID to the dart-tlbi-aperture (`0x200000000`, lo = VALID\|route\|sid, route read back from +0x4604) paired with a broadcast `tlbi vale1os`; the +0x80 register answers translation queries on gen3, it is not the flush; re-protect; read-back verify. DAPF probe: dart0 UNPROTECT bit1, dump 5 record fields, restore PROTECT. Table build + buffer round-trip in payload RAM. | instances `0x419800000+i*0x20000` +0xc000: ERROR +0x100, ERROR_MASK +0x104, PROTECT +0x200, UNPROTECT +0x204, PROTECT_LOCK +0x208, ENABLE_STREAMS +0xc00, TCR +0x1000+4s, TTBR +0x1400+4s, TLBI route +0x4604; TLBI aperture `0x200000000`; DAPF window `0x419810000` (read only) |

| rung 4 | verify `IORVBAR` holds the staged preload IOVA; map the staged firmware TEXT+DATA segments at their ADT segment IOVAs in rung 3's tables + TLB flush; write `CPU_CONTROL \|= RUN`; then poll the Postoffice alias channel and run the RTKit management exchange: pop each 16-byte RX message with one `ldp`, decode type (bits 59:52) and endpoint (low byte of msg1), answer HELLO with version 12, answer EPMAP (base in bits 34:32, LAST flag bit 51) and STARTEP each announced system endpoint after the last map, answer IOP_PWR_ACK PWR_ON with AP_PWR PWR_ON, and on the AP ack STARTEP every announced application endpoint. Bound: 2000 ms handshake + 300 ms drain, ≤12 sends, every drain loop deadline-bounded. | `0x419600044` CPU_CONTROL, `0x316010c00` RX +0x00 / TX +0x10 / STATUS +0x20 (RX count bits 3:0, TX free bits 11:8) |
| rung 5 | wait for AP power ON ack (≤1000 ms); read SCRATCH0..7, require SCRATCH7==READY `0x08042006` and SCRATCH0<`0x21`; carve + DART-map POOL 256 KiB / IPC (firmware-asked, ≤1 MiB) / MAL 4 MiB / HEAP (firmware-asked, ≤8 MiB carve) at fixed IOVAs in rung 3's tables + TLB flush; build the `0x174`-byte init block in POOL (the `ane_h18_handshake` field map, cfg `0x380000`); publish block addr in SCRATCH0:1, write SCRATCH7=`0xf7fbdff9`; poll ≤1000 ms for the firmware's table address (RTKit still answered); validate 8 table entries (type≤2, bit<32, ≤`0x400` slots, ring inside the table's surface, no overlaps); own every H2T slot header; write SCRATCH3=READY, wait ≤1000 ms for firmware to clear it; 100 ms settle answering SHAREDMALLOC MALLOC/FREE (doorbell `BIT(bit)` at `0x4198a4000`) + IPI ack. | SCRATCH0..7 `0x4198a0024+4i` writes 0/1/3/7; DOORBELL `0x4198a4000`; IPI_ACK `0x4198b0000` |
| rung 6 | run the shipped command prelude on the IO ring (PRINT_ENABLE arg → START → CONFIG_GET → RESOURCE_INFO_GET); copy the embedded ANEP (the device-proven pack, sha256 `32e86745…`) into a payload arena and DART-map it at the proven manifest IOVAs (`0x30000000` bufs / `0x30008000` text / `0x30010000` kern / `0x30080000+` sections) in a second table set + TLB flush; write the `0x400`-byte cmd block in POOL; LOAD_PROGRAM (parse + IOVA-rewrite the slot records first), CREATE_PROCESS (`0x10`), PROCEDURE_CALL (header `0x60+nio*0x30` + io-array tail, call cookie `0xadd0`); drain T2H events for the cookie-tagged finish (state 1, ≤2000 ms); FNV-1a the output buffer's u32 words and compare to `0xd3a0124512a70025`; TERMINATE_PROCESS then DESTROY_PROGRAM. Every wait services firmware traffic; every command waits ≤2000 ms for its reply; a 20 ms RTKit/IPI/MAL-serviced settle follows LOAD_PROGRAM, CREATE_PROCESS, the finish event and each teardown command. | cmd-block writes inside POOL (DMA-visible RAM, not MMIO); DOORBELL `BIT(io bit)` + `BIT(t2h bit)` at `0x4198a4000`; IPI_ACK `0x4198b0000` |

Writes this image performs: PSD REQUEST (slot 30), PSD REQUEST (slot
31), uart UTXH if `UART_BASE` != 0, rung 3's DART program — the
ADT tunable records (RMW on satisfied-mask misses only), TCR/TTBR
clears, ENABLE_STREAMS, ERROR clear + ERROR_MASK, TTBR0, TCR0,
the per-SID TLBI doorbell records at the dart-tlbi-aperture, and the
dart0 UNPROTECT/PROTECT lock words — and rung 4's
per-instance TLBI doorbell flush after the firmware-segment mappings,
CPU_CONTROL word plus the Postoffice TX messages — and rung 5's
SCRATCH0/1/3/7 handshake words, MBI doorbell + IPI ack, and the TLBI
flush after the handshake-surface mappings — and rung 6's second
DART-table program (TCR/TTBR/TLBI doorbell on the same instances), the
per-command IO-ring doorbell words, and the T2H slot-return doorbell
words. Nothing else —
the DAPF aperture itself is read-only. Every MMIO write is a
plain non-posted store followed by `dsb sy`; the mailbox TX goes as
one paired 16-byte `stp` per mailbox.c on this SoC.

## Pass criteria (per the first-step doc)

- One line per rung over the console/log, and the rung halts visibly on
  failure (parks at `wfe`, never resets silently).
- **rung 0 PASS**: banner + FDT walk output (or the explicit no-FDT
  / ADT-fallback line when the hand-off carries no parseable tree).
  A valid FDT walked with no `ane*` node match prints
  `rung0: FAIL (devtree walked, no ane* node)` and fails the payload
  result — the walk is the rung's job.
- **rung 1 PASS**: both slots acknowledge state 0 within 1000 ms.
- **rung 2 PASS**: all reads return; IORVBAR is expected to read
  `0x10000000001` and CPU_STATUS `0xa` on a cold boot (reported, not
  asserted — a post-shutdown core reads differently).
- **rung 3 PASS**: all four instances report consistent PARAMS3 ias
  and arm stream 0 (`TTBR0`/`TCR0` read back what was written —
  `TCR0=0x9` when ias needs 4 levels), the ERROR latch stays clear or
  clears on the write-back, and the leaf PTE resolves to the scratch
  buffer's physical page with its contents verified. The DAPF probe
  reports lock state and record words without writing the aperture; a
  set-once PROTECT_LOCK bit1 raises a log line, not a failure.
  Engine-side DMA is rung 5's proof — this rung proves the
  translation route is programmed and held.
- **rung 4 PASS**: `IORVBAR` reads the preload IOVA (a mismatch is the
  doc's kill case and fails before any write), CPU_STATUS shows the
  core running, the firmware's HELLO is answered with version 12, and
  the last EPMAP is answered — system endpoints get STARTEP and the
  IOP/AP power exchange is answered when it arrives. A HELLO that
  never comes within 2000 ms dumps CPU_STATUS + PO_STATUS and fails.
- **rung 5 PASS**: SCRATCH7 reads READY before the wake, the firmware's
  IPC/HEAP asks fit the carves, the table address arrives within
  1000 ms, all 8 channel entries pass the kernel's checks, SCRATCH3 is
  cleared by the firmware within 1000 ms, and the 100 ms settle runs
  with every SHAREDMALLOC request answered inside the carve bounds.
  Each step logs its failure verb (not READY / above limit / above the
  carve / no table / fails checks / overlaps / stuck / answer failed).
- **rung 6 PASS**: each prelude command is acknowledged with a zero
  status word within 2000 ms, LOAD_PROGRAM/CREATE_PROCESS/
  PROCEDURE_CALL likewise, and the cookie-tagged T2H event arrives
  with state 1 within 2000 ms. The output buffer's FNV-1a digest
  equals the pinned `0xd3a0124512a70025`. Every failure logs its
  verb (no IO channel / parse failed / unanswered / mis-acked /
  timeout / digest mismatch).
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
ane-t8152 payload: BMN first step, rungs 0-6
log @0x...
rung0: adt @0x...
rung0: ane node: ane0
  ...(ane-type / reg / power-prop dumps; ane1 too on this chip)...
rung0: dart node: dart-ane0
  dapf prop dapf-instance-... len 0x...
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
rung3: inst 0 va 0x2a pa 0x24 ver 0x200 sids 0x10
  ...(inst 1..3 identical)...
rung3: program inst 0
  PROTECT 0x...
  en_streams 0xffffffff
  TTBR0 0x...
  TCR0 0x9
  ...(inst 1..3 identical)...
rung3: dapf PROTECT 0x...
  dapf rec 0..4 field dumps
rung3: leaf pte 0x...
rung3: buffer round-trip ok, word0 0x...
rung3: PASS
rung4: CPU_STATUS 0x000000000000000a
rung4: IORVBAR    0x0000010000000001
rung4: firmware segments mapped
rung4: CPU_CONTROL <- RUN (first engine-side write)
rung4: rx w0 0x... / w1..w3 (RTKit HELLO)
rung4: tx 0x00200000000c000c (HELLO_REPLY v12)
rung4: rx w0 0x... (RTKit EPMAP chunks)
rung4: tx 0x08... (EPMAP answer)
rung4: msgs seen 0x..., msgs sent 0x..., ap power on 0x1
rung4: PASS
rung5: scratch 0x... (x8)
rung5: fw wants ipc 0x..., fw wants heap 0x...
rung5: surfaces mapped
rung5: init block at iova 0x10001000000
rung5: s0/s1/s7 change lines, then table iova 0x...
rung5: chan 0..7 name/type/bit/slots/ring
rung5: SCRATCH3 cleared — channels live
rung5: fw MALLOC size 0x... -> iova 0x... (0 or more)
rung5: mal bufs granted 0x..., mal carve used 0x...
rung5: cpu_status 0x...
rung5: PASS
rung6: IO slots 0x...
rung6: IO bit 0x...
rung6: anep sections 0x...
rung6: anep buffers 0x...
rung6: arena used 0x...
rung6: cmd 0x... (one per command: prelude, LOAD_PROGRAM,
  CREATE_PROCESS, PROCEDURE_CALL)
rung6: config_get reply 0x...
rung6: LOAD_PROGRAM program 0x...
rung6: CREATE_PROCESS process 0x...
rung6: call finished, send-to-event ms 0x...
rung6: out buf 0x...
  nonzero words 0x...
  digest 0xd3a0124512a70025
  words 0x...
rung6: matvec digest matches the pinned output
rung6: PASS
ANE_T8152_RESULT PASS
```

Under the kernel-record entry (offset `0x000`, `x0` = prepared FDT)
rung 0 instead prints the FDT walk:

```
rung0: fdt @0x...
rung0: ane node: ane0
  ...(ane-type / reg / power-prop dumps; ane1 too on this chip)...
rung0: dart node: dart-ane0
  dapf prop dapf-instance-... len 0x...
rung0: PASS
```

and `rung0: no FDT in x0 — constants fallback` when `x0` is null or
not an FDT. When the walk runs but matches no `ane*` node the rung
prints `rung0: FAIL (devtree walked, no ane* node)` instead of PASS.
On the chainload route `rung0: chainload ADT hand-off
(no ADT parse) — constants fallback` covers a null `devtree` or a
malformed blob, and a walked ADT with no `ane*` node fails the rung
the same way.

## Host checks (done now, no Mac)

`make host-test`: `test_adt_walk` compiles the shipped walker from
`adt.h` for the host and feeds it a synthetic ADT carrying the
ane-nodes research fixture's shape in omarchy-mplus-private
(ane0/ane1 + dart-ane0 with a 52-byte
`dapf-instance-1`): the node dump, ane-type, reg pairs, gate lists,
the slice fill, the truncated-blob refusal and the no-ane line all
assert.

`make check`: all PASS — the five MMIO bases equal the checked-in
`ane_t8152_soc` row, all T8152 offsets present in regs.h, the rung-4
RTKit dialect wired (HELLO/EPMAP handled, version 12, CPU_CONTROL +
paired TX store, firmware-segment mapping present), the rung-5
handshake wired (wake/ready constants, init-block size, SCRATCH
writes, SHAREDMALLOC answering, channel-table checks), the rung-6
program path wired (the shipped CSNE command ids + prelude order,
the proven manifest's IOVA window, the pinned output digest, the
cmd block inside POOL, the T2H drain + cookie, the FNV-1a check,
deadline-bounded waits), the embedded ANEP byte-identical to the
device-proven pack by sha256 and linked into the image, and every
`mmio_w32`/`po_store16` call-site names a PSD, UART, DART, ASC,
POFFICE or MBI target, image links.

## Known gaps before the on-device run

- `UART_BASE` for the J873g DockChannel debug UART is not in the
  checked-in tables; the payload still logs to RAM. Set
  `make UART_BASE=0x...` once measured.
- PSD slot-30-only vs 30+31: the h18 driver defaults `psd_slots=1`
  (slot 30 alone powered rung-equivalents on the module path). This
  payload requests both per the first-step doc's wording; if slot 31's
  acknowledge times out the engine-side reads still run only when both
  slots ack — reconsider to 30-only on the first failure readout.
- The dtsi's own caution stands: the same `0x20c` tunable applied live
  to a T8110 DART broke translation on M2 (receipts/2026-10-01). The
  payload logs every tunable record it changes so a failure readout
  names the record.
- DAPF record format on T8152 is unconfirmed — the T6021 m1n1 order is
  the only one on file — so rung 3 programs no records. If the engine
  faults its first DMA with only stream 0 armed (the boot-dart profile
  already proved it can), the aperture record set is the first thing
  to revisit, and rung 0's `dapf-instance-*` capture says whether the
  ADT even carries them.
- If any instance reads back a PARAMS3 that isn't T8110-shaped, the
  rung halts before touching a bank — the register model would need a
  re-derivation, not a retry.
- The HEAP and IPC asks come from the firmware at run time; the carves
  (8 MiB / 1 MiB) are guesses until the first boot prints them. A
  bigger ask fails the rung visibly — the carve grows or the doc's
  kill case on firmware staging applies.
- SHAREDMALLOC buffers are bump-allocated from the 4 MiB carve and
  never reclaimed; a firmware that keeps asking past the carve fails
  the rung. The kernel services unlimited frees/allocations — the
  carve bound is this image's memory budget, not a protocol limit.
- The channel table may land outside POOL only if the firmware picks
  IPC/HEAP — `surf_of` accepts all three; any other surface is a fail.
- Rung 6's IOVAs come from the proven H18 manifest (`prog_iova_bufs`
  `0x30000000` / text `0x30008000` / kern `0x30010000`, sections at
  `0x30080000+`), which sits in a separate top-level DART window from
  the handshake surfaces — the image builds a second table set for it.
  If the firmware's own convention for program IOVAs differs (the
  manifest values were userspace-chosen), LOAD_PROGRAM's ack still
  returns but the call faults; the first failure readout should dump
  the DART ERROR latches.
- The command prelude mirrors the shipped path's minimal sequence
  (PRINT_ENABLE with the program's arg count, START, CONFIG_GET,
  RESOURCE_INFO_GET). If the firmware demands further setup commands
  the first unanswered reply names which one, and the `ane_h18_main.c`
  `hs_prog` table has the full order.
- The pin is the whole observable contract: pack sha
  `32e86745d8ab452939efa72f47aaaeeda18a158b4aa49bb9022c6c651c0971cb`,
  output FNV-1a `0xd3a0124512a70025`. A digest mismatch with a clean
  finish event means the engine ran but the weights/IO layout differed
  — report, do not retry.
