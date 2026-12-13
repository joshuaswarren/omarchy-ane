# G301: j613 (M3 Air, T8122) ANE mailbox + interrupt roles — facts for the first m3air run

**Re-analyzed 2026-12-13 (w7W, Main's G301 row)**: the S8 community row's
contents are now recoverable — it is `data/ane-soc/t8122.json` source S8
(community-data worker record `3bec43ce…b20348`, deep Linux probe,
2026-10-02) and is quoted at `docs/h15-volunteer.md` line 24. It confirms
the running DT: model `Apple MacBook Air (13-inch, 2024)`, compatible
`apple,j613`/`apple,t8122`, stub os-fw-version **14.7**, bootloader
m1n1 v1.6.1-omarchy.aurora1, **`ane_node_present` = false**, no ANE
module or log lines. So the running kernel DT carries no `ane` node at
all — the generated overlay is the only DT path — and S8 contributes
nothing about registers or interrupt names (record's scope: model,
compatible, fw-version, node presence). Missing-fact #7 below is thereby
RESOLVED in the negative: nothing about the four-interrupt block exists
outside the ADT digest. The cross-SoC interrupt-structure comparison is
new (confirmed fact #9); missing fact #1 is sharpened to a channel/direction
question.

Sources: the in-repo ADT digest under `receipts/2026-10-01-ane-every-soc/`
(`arm-io,t8122`, j613 = "same as j433", lines 232-244), the in-repo firmware
listing (j613ap runs the H15 "themis" firmware set, board-suffixed), the H15
bring-up log (`ane/h15/README-bringup.md`, including the 2026-11-03 J613
PWGATE read) and the wfk t6030 stage-5 receipt. The community "S8 running DT" row is
not in the repo receipts; every fact below is re-derived from the in-repo
ADT digest and logged runs.

## Confirmed facts

1. **One ANE node, five reg windows, mailbox inside the node.** The
   t8122 ADT `ane` node is `compatible = iop,ascwrap-v6` — an ASC-wrapped
   mailbox, not a separate `ane-mailbox` node like t602x/t8112's
   `ane_mbox`. Windows: `0x311400000+0x6c000` (ascwrap wrapper = the
   mailbox region), `0x311050000+0x4000` (companion, role unconfirmed),
   `0x310000000+0x2000000` (engine, the 32 MB H16-class window),
   `0x2d0700000+0x18000` (pmgr view), `0x2d0724000+0x4000` (power-state
   page = the PWGATE window; word at +0x272c).
2. **Interrupts: five AIC lines `507 506 509 508 524`.** The
   four-interrupt block is two swapped pairs (507/506, 509/508) plus
   524. `dart-ane` has its own line 525, so 524 belongs to the ANE block.
3. **PMGR complete**: `ANE_SYS 0x2d0700438 parents=LMX4`, `ANE_MPM
   0x2d070c000`, `ANE_CPU 0x2d070c008`, `ANE_TD 0x2d070c010` (all
   parents ANE_SYS), `ANE_BASE 0x2d070c018 parents=ANE_TD ANE_CPU`
   (two parents — t8132's BASE has only ANE_TD).
4. **DART**: `dart,t8110`, four windows `0x311800000/810000/820000/804000`,
   IRQ 525, empty gates — binds the in-tree `apple,t8110-dart` fallback.
5. **j613 == j433 == j434 == j504 == j615**: one ANE block shared by all
   five t8122 boards; `ane-type = 176` (t8132 = 256, the t8020 line =
   96/128).
6. **Firmware**: the firmware the running OS serves for j613ap is the
   H15 "themis" set, board-suffixed.
7. **PWGATE measured on the real J613** (2026-11-03, stage-2 read): the
   T8122 gate word read `0x3` = **closed**, with all five power domains
   ON. The gate at +0x272c is a real barrier bit-field, not an inference.
8. **IRQ registration is forbidden in the overlay** until the recv line
   is identified: a mismapped mailbox IRQ stormed at ~700 kHz on T6021
   (2026-09-30, recorded). The bring-up driver instead polls the pending
   word (engine + 0x184c000) and acknowledges (engine + 0x1850000) —
   offsets follow macOS behaviour and are unmeasured on any H15 part.

9. **The interrupt-block structure is identical across every ascwrap-v6
   SoC in the digest** (new, 2026-12-13): t6030 lists
   `559 558 561 560 576` + dart 577; t604x lists `965 964 967 966 983`
   + dart 984; t8122 lists `507 506 509 508 524` + dart 525. In every
   case the first four are two swapped adjacent pairs `(n, n-1,
   n+3, n+2)` — consistent with two mailbox channels each carrying a
   send/recv pair — the fifth is the engine block line, and `dart-ane`
   always takes engine+1. So the roles to pin are channel/direction
   within a known shape, not an unknown block.

## Missing facts the first m3air run must answer

1. **The four-interrupt role map — now sharpened.** Which of the two
   pairs (507/506 vs 509/508) is which mailbox channel, which member of
   each pair is send vs recv (or the odd line vs even line convention),
   and whether 524 is engine-done, error, or both. Answerable safely
   from `/proc/interrupts` counters while servicing the
   pending/acknowledge pair in the existing poll mode: no handler
   registration, no overlay IRQ entries.
2. **PWGATE semantics.** Does `0x3` (closed) block engine MMIO or only
   the coprocessor start path? The stage-2 write step (`fw_seg` +
   confirm-write) has never run on any M3; the 2026-11-03 read is the
   only J613 gate measurement.
3. **iBoot preload on j613.** Does the loader populate the
   `themis_j51y` reservations at RUN (making the driver's
   `-ENODEV` preflight pass), or must the module carry the firmware?
   The wfk preloaded-fw receipt is t6030-scoped; the j613 RUN path has
   not been exercised.
4. **The ascwrap start block.** The t6030 experiment found the standard
   CPU_CONTROL/RVBAR/SCRATCH layout but `RUNNING` never set
   (core-not-stopped). Whether j613's ascwrap starts differently — and
   whether CPU_STATUS ever reaches RUNNING there — is the first run's
   headline question.
5. **`ane-type = 176` decode.** The driver's per-type dispatch table has
   no 176 entry; what 176 selects (tile count? mailbox protocol version?)
   must come from the first run's identity registers.
6. **The companion window's role** (`0x311050000+0x4000`): DAPF filter,
   mailbox second page, or engine scratch — no ADT name, no gate.
7. ~~**The community S8 running-DT row.**~~ RESOLVED 2026-12-13 in the
   negative: S8's contents are now in the record — the running DT has no
   `ane` node at all (`ane_node_present` = false, per
   `docs/h15-volunteer.md`), so it yields no interrupt names or enabled
   status to mine. The generated overlay is confirmed as the only DT
   path for the first run.
