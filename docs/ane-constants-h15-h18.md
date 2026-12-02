# ane/h15 constants against ane/h18 (Q-88)

One row per register offset, struct field or magic constant that differs
between `ane/h15` (T8122/T6030/T6031, the M3-family kit) and `ane/h18`
(T8152, the M6 driver). Every cell carrying a `[NAME]` reference is a
`#define` of exactly that value in the named tree;
`tools/test_ane_h15_h18_delta.py` re-reads them all, so a row that drifts
from the code fails CI. `n/a` means the concept has no counterpart in that
tree. Struct fields are named `struct.field`; their source is the
commented offset, not a `#define`.

The two trees serve different roles: `ane/h15` is a userspace stage kit
driven by per-SoC descriptor tables (`struct ane_h15_soc`,
`ane_h15_soc.c`); `ane/h18` is the in-kernel driver. Rows where one side
is `n/a` are still deltas: a reader porting an h15 stage must know the
mechanism does not exist on h18, and vice versa.

## What does not carry over (read this before the table)

1. **The wrapper moved.** h15 keeps the ASC wrapper at engine `+0x1400000`
   (`ANE_H15_WRAP_OFF`); on T8152 it is at `+0x1600000` (ADT reg[0]
   `0x419600000`, see docs/ane-constants-t6021-t8152.md). Every
   wrapper-relative offset (`cpu_control`, `cpu_status`, the mailbox)
   differs by that `0x200000` shift even when the in-wrapper offset is
   identical.
2. **The scratch/doorbell/IPI block moved from `0x1840000` to
   `0x18a0000`** and SCRATCH sits at a different in-block offset (`+0x50`
   on h15, `+0x24` on h18). Doorbell, pending and ack all differ by
   `+0x60000`. The h18 addresses lie inside the h15 `FATAL_READ` range, so
   the h15 guard table must not be reused verbatim on T8152.
3. **No wrapper mailbox on h18.** h15 uses the ASC mailbox at
   wrapper `+0x8000` with SEND/RECV words and EMPTY/FULL status bits;
   h18 talks to the firmware through the Postoffice (outbox pop at
   `+0x00`, RX `+0x00`, TX `+0x10`, alias `+0x10000`). Every
   `ANE_H15_MBOX_*` row below is `n/a` on the h18 side.
4. **Power is a different mechanism.** h15 reads five pmgr PS words per
   SoC and polls PWGATE bits; h18 has no pmgr words at all; it drives
   two PSD slots (`0x303a11e00`/`0x303a11f00`) plus the PMC voter and
   rail registers. `ANE_PS_ON`/`TARGET/ACTUAL 0xf` semantics do not
   apply to h18's PSD state machine (`P0_RUN`/`P6_RAIL`, mask `0x7`).
5. **The command block shrank.** h15 uses a `0x4000` command block
   (`ANE_H15_CMD_BLOCK`); h18 takes its `0x100`-byte command block and
   `0x400`-byte program block out of the pool surface and premaps a
   `0x3490`-byte request. The CSNE opcodes h15 never issues
   (`0x00` START, `0x1f` property write, `0x22` resource info,
   `0x26`/`0x29`/`0x2d`/`0x2e` tunables, `0x20d` premap) have no h15
   counterpart.
6. **DART register roles changed.** h15 maps one `0x4000` DART window
   with the t8110-era register set (PARAMS `0x08`/`0x0c`, PROTECT `0x200`,
   ENABLE `0xc00`, TCR `0x1000`, TTBR `0x1400`, ERROR `0x100`, 64 SIDs).
   h18 reads four DART instances `0x20000` apart, `0xc000` each, and an
   8-word exception bitmap across 256 streams. The register offsets are
   not the same map; do not index the h18 windows with h15 offsets.
7. **The program wire format is identical.** `ANEP` magic, version 1,
   9 sections, 16 buffers, the `0xadd0` cookie and priority 2 match
   (verified rows below). The channel-table geometry (8 channels,
   `0x100` entries, `0x40` names, `0x40` slots, `0x400` max) and the
   handshake words (`0xf7fbdff9`, `0x08042006`, `0x21`, `0x40000`,
   `0x100000`, `0x4000000`) also match.
8. **RTKit types match; send budgets differ.** Every message type and
   power value is the same constant, but h15 sends at most 16 management
   messages (`ANE_H15_RTK_MAXSEND`) while h18 caps at 12
   (`ANE_H18_PO_MAXSEND`) and reads at most 8 outbox messages per run
   (`ANE_H18_PO_MAXMSG`).

## Deltas

| field | h15 (T8122 / T6030 / T6031) | h18 (T8152) | basis |
|---|---|---|---|
| ASC wrapper base | `0x1400000` [ANE_H15_WRAP_OFF] | `0x1600000` | h15 define; h18: ADT reg[0] `0x419600000` minus engine base (docs/ane-constants-t6021-t8152.md) |
| wrapper size | `0x6c000` [ANE_H15_WRAP_SIZE] | n/a | h15 window sizing |
| `soc.cpu_control` | `0x1400044` | `0x1600044` | h15: wrapper `+0x44` field comment; h18: `ANE_H18_ASC_CPU_CONTROL` is `0x44` relative to a `0x1600000` wrapper |
| `soc.cpu_status` | `0x1400048` | `0x1600048` | as cpu_control; `ANE_H18_ASC_CPU_STATUS` = `0x48` |
| ASC status (full) | n/a | `0x8048` [ANE_H18_ASC_STATUS] | h18-only read of the wrapper |
| `soc.rvbar` | `0x1050000` | `0x1050000` | same on both (h15 field comment; h18 `ANE_H18_RVBAR_OFF` is `0` relative to that window) |
| RVBAR window size | `0x4000` [ANE_H15_RVBAR_WIN_SIZE] | n/a | h15-only window descriptor |
| CoreSight window | `0x1010000` [ANE_H15_CORESIGHT] | n/a | h15 names it; unmeasured on h18 |
| pmgr PS word 0 (ANE_SYS) | `0x438` (T8122) / `0x498` (T6030) / `0x520` (T6031) | n/a | `ane_h15_ps_*[]` tables; h18 has no pmgr PS words |
| pmgr PS words 1-4 | `0xc000`/`0xc008`/`0xc010`/`0xc018` (T8122, T6030) / `0x5a0`/`0x5a8`/`0x5b8`/`0x5c0` (T6031) | n/a | same tables; ANE_MPM/ANE_CPU/ANE_TD/ANE_BASE |
| PS on-value | `0xf` [ANE_H15_PS_ON] | PSD state `0` [ANE_H18_PSD_P0_RUN] | h15 polls TARGET/ACTUAL = 0xf; h18 PSD status state 0 |
| PS actual mask | GENMASK(7,4) [ANE_H15_PS_ACTUAL] | `0x7` [ANE_H18_PSD_STATE_MASK] | different word layout entirely |
| power-gate window | `0x4000` (`soc.pwgate_size`); word at `0x199c`/`0x2b6c`/`0x272c` per SoC | n/a | h15 PWGATE mechanism; h18 gates via PSD request `0x90` |
| PWGATE polls | `5000` [ANE_H15_PWGATE_POLLS] | n/a | h15-only poll bound (`ANE_H15_PWGATE_BITS` = 3) |
| PSD slot window | n/a | `0x303a10000` [ANE_H18_PSD_BASE] | h18-only; ADT power-gates |
| PSD registers | n/a | STATUS `0x80` [ANE_H18_PSD_STATUS] / REQUEST `0x90` [ANE_H18_PSD_REQUEST] / DIAG `0xa0` [ANE_H18_PSD_DIAG] / VALID `0xbc` [ANE_H18_PSD_VALID], `2` slots [ANE_H18_NPSD], window `0x100` [ANE_H18_PSD_WIN_SIZE] | h18-only |
| PMC voters | n/a | `0x302800000` [ANE_H18_PMC_VOTERS_PA], size `0x10000`, agent stride `0x4000` | h18-only |
| PMC rails | n/a | `0x3029c6000` [ANE_H18_PMC_RAILS_PA], size `0x3000`, EN `0x2000`, 2 rails | h18-only |
| mailbox base | `0x1408000` (wrapper `+0x8000`, `soc.mbox`) | n/a | Postoffice on h18 |
| MBOX A2I_CTRL | `0x1408110` | n/a | h15 soc word |
| MBOX I2A_CTRL | `0x1408114` | n/a | h15 soc word |
| MBOX A2I_SEND0 | `0x800` [ANE_H15_MBOX_A2I_SEND0] | n/a | mailbox-relative |
| MBOX A2I_SEND1 | `0x808` [ANE_H15_MBOX_A2I_SEND1] | n/a | mailbox-relative |
| MBOX I2A_RECV0 | `0x830` [ANE_H15_MBOX_I2A_RECV0] | n/a | mailbox-relative |
| MBOX I2A_RECV1 | `0x838` [ANE_H15_MBOX_I2A_RECV1] | n/a | mailbox-relative |
| MBOX status bits | EMPTY `BIT(17)` / FULL `BIT(16)` | n/a | h15-only; h18 polls the outbox pop |
| Postoffice stride | n/a | `0x80` [ANE_H18_PO_STRIDE] | h18-only |
| Postoffice regs | n/a | OUTBOX `0x00` [ANE_H18_PO_OUTBOX] / RX `0x00` [ANE_H18_PO_RX] / TX `0x10` [ANE_H18_PO_TX] / STATUS `0x20` [ANE_H18_PO_STATUS] / ALIAS `0x10000` [ANE_H18_PO_ALIAS_OFF] | h18-only |
| fatal-read floor | `0x1854000` [ANE_H15_FATAL_LO] | ? | h15 inherits the T6021 guard; unmeasured on T8152 (the h18 block at `0x18a0000` lies inside it) |
| fatal-read ceiling | `0x1c04000` [ANE_H15_FATAL_HI] | ? | same |
| scratch register | `0x1840050` [ANE_H15_SCRATCH_OFF] (block `0x1840000`) | `0x18a0024` = `0x18a0000`+`0x24` [ANE_H18_SCRATCH_OFF] | block moved `+0x60000`, in-block offset differs |
| scratch count | `8` [ANE_H15_SCRATCH_N] | `8` [ANE_H18_SCRATCH_N] | same |
| doorbell | `0x1844000` [ANE_H15_DOORBELL_OFF] | `0x18a4000` [ANE_H18_DOORBELL_OFF] | `+0x60000` |
| IPI pending | `0x184c000` [ANE_H15_IPI_PENDING_OFF] | `0x18ac000` [ANE_H18_IPI_PENDING_OFF] | `+0x60000` |
| IPI ack | `0x1850000` [ANE_H15_IPI_ACK_OFF] | `0x18b0000` [ANE_H18_IPI_ACK_OFF] | `+0x60000` |
| IPI ack cap | `64` [ANE_H15_IPI_ACK_MAX] | n/a | h15-only bound |
| DART window | `0x4000` [ANE_H15_DART_WIN], one instance | `0xc000` each | different map |
| DART PARAMS | `0x08` [ANE_H15_DART_PARAMS3] / `0x0c` [ANE_H15_DART_PARAMS4] | n/a | h15 register roles |
| DART PROTECT/LOCK | `0x200` [ANE_H15_DART_PROTECT] / `0x208` [ANE_H15_DART_LOCK] | n/a | h15-only |
| DART ENABLE | `0xc00` [ANE_H15_DART_ENABLE] | n/a | h15-only |
| DART TCR/TTBR | `0x1000` [ANE_H15_DART_TCR] / `0x1400` [ANE_H15_DART_TTBR] | n/a | h15-only |
| DART ERROR | `0x100` (addr `0x170`/`0x174`) | exc bitmap `8` words [ANE_H18_DART_EXC_WORDS] | different error model |
| DART instances | n/a | `4` [ANE_H18_DART_INSTANCES], stride `0x20000` [ANE_H18_DART_INST_STRIDE] | h18-only |
| DART streams | `64` [ANE_H15_DART_SIDS] | `256` [ANE_H18_DART_EXC_MAXSID] | stream space grew |
| DART exc reads | n/a | `12` [ANE_H18_DART_NREAD] | h18-only |
| DART exc records | n/a | `8` printed [ANE_H18_DART_EXC_SIDS] | h18-only |
| FW TEXT (file off/size) | `0x4000` [ANE_H15_FW_TEXT_FILE] / `0xcc000` [ANE_H15_FW_TEXT_SIZE] | `0x4000` [ANE_H18_FW_TEXT_FILE] / `0xc4000` [ANE_H18_FW_TEXT_SIZE] | same file offset, 0x8000 smaller segment |
| FW DATA (file off/size) | `0xd0000` [ANE_H15_FW_DATA_FILE] / `0xb8000` [ANE_H15_FW_DATA_FILE_SIZE] | `0xc8000` [ANE_H18_FW_DATA_FILE] / `0xb8000` [ANE_H18_FW_DATA_FILE_SIZE] | file offset moves down |
| FW image size | `0x36c000` [ANE_H15_FW_IMAGE_SIZE] | `0x370000` [ANE_H18_FW_IMAGE_SIZE] | owned footprint |
| FW trace page | `0x300000` [ANE_H15_FW_TRACE_VM] | n/a | h15 userspace trace trampoline |
| crumb offset | `0x40` [ANE_H15_CRUMB_OFF] | n/a | h15 boot-crumb protocol |
| max power domains | `12` [ANE_H15_MAX_PD] | n/a | h15-only |
| map ceiling | `0x4000000` [ANE_H15_MAP_MAX] | `0x200000` per buffer [ANE_H18_MAL_MAX_SIZE] / `0x4000000` total [ANE_H18_MAL_MAX_BYTES] | same total, different accounting (MAL list) |
| MAL bufs | n/a | `16` [ANE_H18_MAL_MAX_BUFS] | h18-only |
| run message cap | `4` [ANE_H15_RUN_MAX_MSGS] | `8` [ANE_H18_PO_MAXMSG] outbox / `12` [ANE_H18_PO_MAXSEND] send | different budgets on the same handshake |
| management TX cap | `16` [ANE_H15_RTK_MAXSEND] | `12` [ANE_H18_PO_MAXSEND] | h18 is tighter |
| shutdown wait | `600` ms [ANE_H15_RTK_SHUTDOWN_MS] | `600` ms [ANE_H18_RTK_STOP_WAIT_MS] | same |
| command block | `0x4000` [ANE_H15_CMD_BLOCK] | `0x100` [ANE_H18_CMD_BLOCK] | h18 block lives in the pool surface |
| command pool offset | n/a | `0x400` [ANE_H18_CMD_POOL_OFF] | h18-only |
| program block | n/a | `0x400` [ANE_H18_PROG_BLOCK] | h18-only (h15 reuses the command block) |
| premap | n/a | `0x3490` [ANE_H18_PREMAP_LEN] req / `0x3898` [ANE_H18_PREMAP_POOL] pool / `0x4000` [ANE_H18_PREMAP_BLOCK] block | h18-only; sent at init before calls |
| CSNE START | n/a | `0x00` [ANE_H18_CSNE_START] | h15 never issues START |
| CSNE PROPERTY_WRITE | n/a | `0x1f` [ANE_H18_CSNE_CH_PROPERTY_WRITE] | h18-only |
| CSNE RESOURCE_INFO_GET | n/a | `0x22` [ANE_H18_CSNE_RESOURCE_INFO_GET] | h18-only |
| CSNE MCACHE_SIZE_GET | n/a | `0x26` [ANE_H18_CSNE_MCACHE_SIZE_GET] | h18-only |
| CSNE SET_SNE_PMU_BASE2 | n/a | `0x29` [ANE_H18_CSNE_SET_SNE_PMU_BASE2] | h18-only; PMU `0x300700000` [ANE_H18_PMU_BASE_H18G] |
| CSNE SET_DYNAMIC_POWERGATE | n/a | `0x2d` [ANE_H18_CSNE_SET_DYNAMIC_POWERGATE] | h18-only |
| CSNE DEFAULT_SETTING_SET | n/a | `0x2e` [ANE_H18_CSNE_DEFAULT_SETTING_SET] | h18-only |
| CSNE PREMAP_BUFFER | n/a | `0x20d` [ANE_H18_CSNE_PREMAP_BUFFER] | h18-only |
| CSNE CONFIG_GET | `0x03` [ANE_H15_CSNE_CONFIG_GET] | `0x03` [ANE_H18_CSNE_CONFIG_GET] | same |
| CSNE PRINT_ENABLE | `0x04` [ANE_H15_CSNE_PRINT_ENABLE] | `0x04` [ANE_H18_CSNE_PRINT_ENABLE] | same |
| CSNE LOAD_PROGRAM | `0x200` [ANE_H15_CSNE_LOAD_PROGRAM] | `0x200` [ANE_H18_CSNE_LOAD_PROGRAM] | same wire |
| CSNE DESTROY_PROGRAM | `0x201` [ANE_H15_CSNE_DESTROY_PROGRAM] | `0x201` [ANE_H18_CSNE_DESTROY_PROGRAM] | same |
| CSNE CREATE_PROCESS | `0x202` [ANE_H15_CSNE_CREATE_PROCESS] | `0x202` [ANE_H18_CSNE_CREATE_PROCESS] | same |
| CSNE TERMINATE_PROCESS | `0x203` [ANE_H15_CSNE_TERMINATE_PROCESS] | `0x203` [ANE_H18_CSNE_TERMINATE_PROCESS] | same |
| CSNE PROCEDURE_CALL | `0x204` [ANE_H15_CSNE_PROCEDURE_CALL] | `0x204` [ANE_H18_CSNE_PROCEDURE_CALL] | same |
| handshake init block | `0x380000` config [ANE_H15_HS_CFG_SIZE] | `0x174` block [ANE_H18_HS_BLOCK_SIZE] | h15 sizes the config surface; h18 names the init block |
| snapshot cap | n/a | `6` [ANE_H18_SNAP_PER_WAIT] | h18-only |
| PO candidates | n/a | `3` [ANE_H18_PO_NCAND] | h18-only |
| SG threshold | n/a | `0x100000` (SZ_1M) [ANE_H18_HS_SG_THRESH] | h18-only |
| CPU state bits | RUN `BIT(0)` / STOP `BIT(1)` / BIT5 | adds SHUTDOWN `bit 2` [ANE_H18_ST_SHUTDOWN] | h18 measured `0xe` after a run (the row: `0xa` fresh, `0xd`/`0xc` running) |
| CPU run bit | `0x10` [ANE_H15_CPU_RUN] | `0x10` [ANE_H18_CPU_RUN] | same value, different spelling (BIT(4) vs 1u<<4) |
| `soc.words` table | measured/inferred word list per SoC | n/a | h15-only: h18 hardcodes its offsets in `ane_h18.h` |
| `soc.facts` H1-H5 gates | `struct ane_h15_fact` stage bitmask | n/a | h15-only gating model |
| `ane_h18_res_uapi` | n/a | res-uapi struct family | h18-only userspace ABI |
| `ane_h18_progtab` | n/a | program table | h18-only |
| struct model | `struct ane_h15_soc` + `ane_h15_word` rows | `struct ane_h18_*` + `ane_h18.h` defines | different description languages for the same hardware facts |

## Same constants (no delta; listed once so nobody re-audits them)

`ANE_H15/H18_HS_WAKE` `0xf7fbdff9`, `HS_READY` `0x08042006`,
`HS_REQ_LIMIT` `0x21`, `HS_POOL_SIZE` `0x40000`, `HS_IPC_MAX` `0x100000`,
`HS_HEAP_MAX` `0x4000000`; `CH_COUNT` `8`, `CH_ENTRY` `0x100`,
`CH_NAME_LEN` `0x40`, `CH_SLOT` `0x40`, `CH_MAX_SLOTS` `0x400`;
`PROG_MAGIC` `0x50454e41`, `PROG_VERSION` `1`, `PROG_MAX_SECS` `9`,
`PROG_MAX_IO` `16`, `PROG_MAX_BUF` `0xa000000`,
`PROG_MAX_BYTES` `0x28000000`, `PROG_COOKIE` `0xadd0`,
`PROG_PRIORITY` `2`; `RTK_TYPE_SHIFT` `52`, `RTK_HELLO` `1`,
`RTK_HELLO_REPLY` `2`, `RTK_STARTEP` `5`, `RTK_SET_IOP_PWR` `6`,
`RTK_IOP_PWR_ACK` `7`, `RTK_EPMAP` `8`, `RTK_AP_PWR` `0xb`,
`RTK_PWR_OFF` `0x00`, `RTK_PWR_SLEEP` `0x01`, `RTK_PWR_QUIESCED` `0x10`,
`RTK_PWR_ON` `0x20`, `RTK_IOP_IDLE` `0xc`, `RTK_APP_EP` `0x20`,
`RTK_VERSION` `12`; `ST_RUNNING`/`ST_STOPPED` bits 0/1;
`RVBAR` `0x1050000`; `SCRATCH_N` `8`.

Revisions: h15 rows read at `ane/h15` HEAD of this PR; h18 rows read at
`ane/h18` HEAD of this PR. Basis abbreviations follow
docs/ane-constants-t6021-t8152.md.
