/*
 * T8152 (M6, board J873g) register map for the ane-t8152 payload.
 *
 * Sources, all in this repo on the same branch:
 *   ane/h18/ane_h18_soc.c   ane_t8152_soc: window addresses, PSD slots,
 *                           mailbox number, rvbar_expect
 *   ane/h18/ane_h18.h       PSD slot window layout + request protocol
 *                           (pmgr-psd.c of the linux-aurora tree)
 *   ane/h18/ane_h18_main.c  ane_h18_psd_request(): REQUEST write, then
 *                           VALID+STATUS poll, 1000 ms per slot
 *   docs/ane-constants-t6021-t8152.md   the T8152 column: ASC wrapper at
 *                           engine + 0x1600000, SCRATCH block at
 *                           0x18a0024/0x18a4000/0x18ac000/0x18b0000,
 *                           Postoffice mbox 12 channel 24 aperture
 *                           0x316010c00, board CPU_STATUS read = 0xa,
 *                           board IORVBAR = 0x10000000001
 *   docs/baremetal-ane-node-first-step.md   the rung contract
 *
 * THE POSTED-WRITE TRAP (docs/baremetal-ane-node-first-step.md, Scott's
 * T8122 finding): a posted write to an engine-side window resets the SoC.
 * Rungs 0-2 write ONLY the PSD slot REQUEST words (pmgr side, not engine
 * side) and read engine windows. No engine-side write exists in this
 * payload at all; when rung 5 lands, every engine access is device
 * (non-posted) MMIO via the helpers below.
 */

#ifndef ANE_T8152_REGS_H
#define ANE_T8152_REGS_H

/* PSD power (pmgr-psd.c protocol): one 0x100 window per slot at
 * PSD_BASE + (slot << 8). Request by writing the state to REQUEST;
 * the acknowledge is VALID bit0 set with STATUS[2:0] == state.
 * Slots 30 and 31 carry ANE power; state 0 = run, state 6 = rail off. */
#define PSD_BASE		0x303a10000ULL
#define PSD_WIN_SIZE		0x100
#define PSD_STATUS		0x80	/* bits 2:0 current state; read clears ack */
#define PSD_REQUEST		0x90	/* write the requested state */
#define PSD_DIAG		0xa0
#define PSD_VALID		0xbc	/* bit 0 = status valid */
#define PSD_STATE_MASK		0x7U
#define PSD_P0_RUN		0U
#define PSD_P6_RAIL		6U
#define PSD_SLOT0		30U
#define PSD_SLOT1		31U
#define PSD_TIMEOUT_MS		1000U	/* ADT psd-timeout-ms */

/* Engine window (ADT reg[3]: 0x418000000 + 0x2000000, 32 MiB). */
#define ENGINE_PA		0x418000000ULL
#define ENGINE_SIZE		0x2000000

/* ASC wrapper sub-window at engine + 0x1600000 (ADT reg[0]
 * 0x419600000 + 0x74000). CPU_STATUS lives there. CPU_CONTROL bit 4
 * starts the core (ane_h18.h:41,46 — the macOS behaviour; m1n1's
 * R_CPU_CONTROL.RUN is the same bit). */
#define ASC_CPU_CONTROL		(ENGINE_PA + 0x1600044)
#define ASC_CPU_STATUS		(ENGINE_PA + 0x1600048)	/* board: 0xa */
#define CPU_RUN			(1U << 4)
#define CPU_ST_RUNNING		(1U << 0)
#define CPU_ST_STOPPED		(1U << 1)
#define CPU_ST_SHUTDOWN		(1U << 2)	/* stopped-after-shutdown: CPU_STATUS reads 0xe */
#define ASC_RVBAR		(ENGINE_PA + 0x1050000)	/* board: 0x10000000001 */
#define RVBAR_EXPECT		0x10000000001ULL

/* H18 mailbox-interrupt block at engine + 0x18a0000 (T8152 layout):
 * SCRATCH table, host doorbell, IPI pending and ack. Read-only through
 * rung 4; rung 5 writes the SCRATCH handshake words, the ring
 * doorbell and the IPI ack. */
#define MBI_SCRATCH(i)		(ENGINE_PA + 0x18a0024 + (i) * 4)	/* SCRATCH0..7 */
#define MBI_DOORBELL		(ENGINE_PA + 0x18a4000)
#define MBI_IPI_PENDING		(ENGINE_PA + 0x18ac000)
#define MBI_IPI_ACK		(ENGINE_PA + 0x18b0000)

/* ANE DART (ADT /arm-io/dart-ane, dart,gen3 = the T8110 register model):
 * four TRAD instances 0xc000 each plus the DAPF aperture, in ADT window
 * order. Instances 0..3 are LLT, BRD, BRD, BWR (t8152-j873-ane-dart.dtsi).
 * The kernel path shares one table set across all four and arms stream 0
 * on each (t8152-j873-ane-boot-dart.dts, boot 89dd5a30 evidence).
 *
 * Register model: drivers/iommu/apple-dart.c apple_dart_hw_t8110 —
 * PARAMS3 (pa/va width + version), PARAMS4 (num_sids), the SPTM TLBI
 * doorbell, ERROR latch, PROTECT/UNPROTECT/PROTECT_LOCK
 * for the TTBR_TCR and DAPF-aperture locks, ENABLE_STREAMS bitmask, and
 * per-stream TCR/TTBR windows. The ERROR block below is the T8110 set
 * (0x100/0x104/0x170/0x174, upstream apple-dart.c:116-131) — not the
 * T8020 block (0x40/0x50/0x54) ane/src/ane_dart.c carries for the
 * T8103 boards it serves. */
#define DART0_PA		0x419800000ULL
#define DART_INST_STRIDE	0x20000
#define DART_INSTANCES		4
#define DART_DAPF_PA		0x419810000ULL	/* 5th ADT window, "not described" */
#define DART_WIN_SIZE		0xc000

#define DART_PARAMS3		0x08	/* PA_WIDTH 29:24, VA_WIDTH 21:16,
					 * VER_MAJ 15:8, VER_MIN 7:0 */
#define DART_PARAMS4		0x0c	/* NUM_CLIENTS 24:16, NUM_SIDS 8:0 */
#define DART_PARAMS3_VA(v)	(((v) >> 16) & 0x3f)
#define DART_PARAMS3_PA(v)	(((v) >> 24) & 0x3f)
#define DART_PARAMS4_SIDS(v)	((v) & 0x1ff)

/* gen3/SPTM invalidation: the shared TLBI doorbell, NOT the DART
 * window's 0x80 command — on gen3 that register answers translation
 * queries instead of flushing (register map; aurora apple-dart.c).
 * The doorbell takes a 128-bit record (lo + zero); lo carries
 * VALID | route | sid. route is the low nibble of TLBI_ROUTE. */
#define DART_TLBI_APERTURE	0x200000000ULL	/* dart-ane: tlbi-aperture-offset 0 */
#define DART_TLBI_ROUTE		0x4604		/* bits 3:0 = route */
#define DART_TLBI_VALID		(1ULL << 60)
#define DART_TLBI_ROUTE_SHIFT	56
#define DART_TLBI_SID_SHIFT	48
#define DART_ERROR		0x100	/* FLAG bit31, STREAM 27:20, CODE 14:0 */
#define DART_ERROR_FLAG		(1U << 31)
#define DART_ERROR_MASK		0x104
#define DART_ERROR_ADDR_LO	0x170
#define DART_ERROR_ADDR_HI	0x174
#define DART_PROTECT		0x200	/* bit0 locks TCR/TTBR, bit1 locks
					 * the DAPF aperture (LOCK_REG_4xx) */
#define DART_UNPROTECT		0x204	/* write the lock bit to release it */
#define DART_PROTECT_LOCK	0x208	/* set-once record of each lock bit */
#define DART_LOCK_TTBR_TCR	(1U << 0)
#define DART_LOCK_DAPF		(1U << 1)
#define DART_ENABLE_STREAMS	0xc00	/* one bit per stream */
#define DART_TCR		0x1000	/* per stream: 0x1000 + sid*4 */
#define DART_TCR_TRANSLATE	(1U << 0)
#define DART_TCR_FOUR_LEVEL	(1U << 3)
#define DART_TTBR		0x1400	/* per stream: 0x1400 + sid*4 */
#define DART_TTBR_VALID		(1U << 0)
#define DART_TTBR_ADDR(pa)	((((pa) >> 14) & 0x3fffffffULL) << 2)

/* IOVA window (ADT dart-ane dma-range) and the APPLE_DART2 PTE format
 * (io-pgtable-dart.c): 16 KiB granule, 2048 64-bit entries per table,
 * 11 VA bits per level, leaf = VALID | SUBPAGE_END 0xfff | paddr>>4 in
 * bits 41:14; table descriptors same form without subpage fields. */
#define DART_VM_BASE		0x10000000000ULL
#define DART_VM_SIZE		0x30000000000ULL
/* The staged ANE0 firmware segments and their IOVAs (the ADT
 * /arm-io/ane segment-ranges, carried in ane_h18_soc.c's fw_seg
 * row): the payload maps them into its own tables before RUN so
 * an engine-side read through these DARTs resolves to the staged
 * image. */
#define FW_TEXT_IOVA		0x10000000000ULL
#define FW_TEXT_PA		0x100014e8000ULL
#define FW_TEXT_SIZE		0xc4000ULL
#define FW_DATA_IOVA		0x100000c4000ULL
#define FW_DATA_PA		0x100030c4000ULL
#define FW_DATA_SIZE		0x2ac000ULL
/* The payload's own DMA window: past the firmware segments' IOVA
 * span (ends 0x100000f0000) but inside the same second-level
 * table, so one leaf table serves both. */
#define DART_BUF_IOVA		0x10001000000ULL
#define DART_PGSZ		0x4000
#define DART_PTES		2048
#define DART_PTE_VALID		(1ULL << 0)
#define DART_PTE_SUBPAGE_END	(0xfffULL << 40)
#define DART_PTE_PADDR(pa)	(((pa) >> 4) & 0x3ffffffc00ULL)
#define DART_LEVEL_SHIFT(lvl)	((lvl) * 11 + 3)

/* Postoffice mailbox 12 alias-bank channel (the RTKit channel, rung 4):
 * second 64 KiB half of ADT reg[2] (0x316000000 + 0x1c000), aperture
 * 0x316010c00 = base + 0x10000 + channel (2*mbox_num = 24) * 0x80
 * (ane_h18.h:58-62, linux-aurora mailbox.c T8152 counted FIFO).
 * RX (firmware->host outbox) at +0x00, TX at +0x10, STATUS +0x20 with
 * RX occupancy in bits 3:0 and free TX slots in bits 11:8. A message is
 * 16 bytes, moved with ONE paired 16-byte access (ldp/stp) — the driver
 * comment is explicit that four separate 32-bit accesses are not what
 * mailbox.c does on this SoC. */
#define POFFICE_APERTURE	0x316010c00ULL
#define POFFICE_RX		(POFFICE_APERTURE + 0x00)
#define POFFICE_TX		(POFFICE_APERTURE + 0x10)
#define POFFICE_STATUS		(POFFICE_APERTURE + 0x20)
#define POFFICE_ST_RX_MASK	0xfU	/* waiting messages */
#define POFFICE_ST_TX_SHIFT	8
#define POFFICE_ST_TX_MASK	0xf00U	/* free TX slots */
#define POFFICE_MAXMSG		8U	/* kernel ANE_H18_PO_MAXMSG */
#define POFFICE_MAXSEND		12U	/* kernel ANE_H18_PO_MAXSEND */

/* RTKit management protocol (ane_h18.h:154-172, the Linux apple-rtkit
 * dialect): type in bits 59:52 of the first 64-bit word, endpoint in
 * the low byte of the second. Rung 4 answers HELLO and EPMAP, starts
 * the announced system endpoints, and answers the firmware's IOP power
 * acknowledgement with AP power ON — the kernel's rtkit_start scope
 * (ane_h18_main.c ane_h18_rtkit_step). */
#define RTK_TYPE_SHIFT		52
#define RTK_HELLO		1U
#define RTK_HELLO_REPLY		2U
#define RTK_STARTEP		5U
#define RTK_SET_IOP_PWR		6U
#define RTK_IOP_PWR_ACK		7U
#define RTK_EPMAP		8U
#define RTK_AP_PWR		0xbU
#define RTK_IOP_IDLE		0xcU
#define RTK_VERSION		12U	/* what macOS and Linux answer with here */
#define RTK_PWR_ON		0x20U
#define RTK_APP_EP		0x20U	/* endpoints >= this are application */
#define RTK_EPMAP_LAST		(1ULL << 51)
#define RTK_EPMAP_BASE(msg0)	(((msg0) >> 32) & 7U)
#define RTK_STARTEP_MSG(ep)	(((uint64_t)RTK_STARTEP << RTK_TYPE_SHIFT) | \
				 ((uint64_t)(ep) << 32) | (1ULL << 1))
/* System endpoints the Linux driver starts after the last map
 * (ane_h18_rtk_system_ep: crash log, syslog, debug, ioreport, oslog,
 * tracekit). */
static inline int rtk_system_ep(unsigned int ep)
{
	return ep == 1 || ep == 2 || ep == 3 || ep == 4 || ep == 8 || ep == 0xa;
}
#define RTK_BOOT_WAIT_MS	300U	/* kernel boot_wait_ms */
#define RTK_HELLO_WAIT_MS	2000U	/* payload bound: HELLO after RUN */

/* Shipped-system SCRATCH handshake (rung 5, ane_h18.h:63-104 +
 * ane_h18_main.c ane_h18_handshake/ane_h18_chan_step): once the
 * firmware shows READY the host publishes a 0x174-byte init block
 * in SCRATCH0 (low) and SCRATCH1 (high), writes the wake word to
 * SCRATCH7 and waits for the firmware's channel-table address in
 * SCRATCH1:SCRATCH0. The table has 8 entries of 0x100 bytes
 * (name[0x40], type u32 +0x40, bit +0x44, size u64 +0x48 in
 * 64-byte slots, ring u64 +0x50); type 0 is host-to-firmware, 1
 * firmware-to-host, 2 the terminal. The host owns every H2T slot,
 * writes READY to SCRATCH3 and waits for the firmware to clear it.
 * A SHAREDMALLOC type-1 ring asks the host for buffers: a zero
 * header with a size is MALLOC (answer size 0, ordinal, iova|1), a
 * bare iova header is FREE (answer 1), then ring doorbell
 * BIT(bit) at engine + 0x18a4000. */
#define HS_WAKE			0xf7fbdff9U
#define HS_READY		0x08042006U
#define HS_REQ_LIMIT		0x21U
#define HS_BLOCK_SIZE		0x174U
#define HS_POOL_SIZE		0x40000U
#define HS_IPC_MAX		0x100000ULL
#define HS_HEAP_CARVE		0x800000ULL
#define HS_CFG_SIZE		0x380000U
#define HS_CH_COUNT		8U
#define HS_CH_ENTRY		0x100U
#define HS_CH_NAME_LEN		0x40U
#define HS_CH_SLOT		0x40U
#define HS_CH_MAX_SLOTS		0x400U
#define HS_WAIT_MS		1000U
#define HS_SETTLE_MS		100U
#define HS_MAL_CARVE		0x400000ULL
#define HS_MAL_MAX_BUFS		16U
#define HS_MAL_MAX_SIZE		0x200000ULL
/* Surface IOVA layout inside the payload's own window: pool 256 KiB,
 * ipc up to 1 MiB, malloc carve 4 MiB, heap carve 8 MiB — all below
 * DART_BUF_IOVA + 0xd40000, inside the same leaf table. */
#define HS_POOL_IOVA		(DART_BUF_IOVA + 0x0)
#define HS_IPC_IOVA		(DART_BUF_IOVA + 0x40000)
#define HS_MAL_IOVA		(DART_BUF_IOVA + 0x140000)
#define HS_HEAP_IOVA		(DART_BUF_IOVA + 0x540000)

/* rung 6: one program on the IO channel — the shipped system's wire
 * format (ane_h18 csne ids, ane_h18_cmd_body slot protocol) and the
 * load geometry of the mil-hwxc H18G manifest's run_prog row, the
 * parameters the proven M6 matvec run used. The command block lives
 * in the pool surface at +0x400, 0x400 bytes. */
#define HS_CMD_OFF		0x400U
#define HS_CMD_BLOCK		0x400U
#define PG_BUFS_IOVA		0x30000000ULL
#define PG_TEXT_IOVA		0x30008000ULL
#define PG_TEXT_CONST		0x280U
#define PG_KERN_IOVA		0x30010000ULL
#define PG_SEC_IOVA		0x30080000ULL	/* sections that are not text/kern */
#define PG_SEC_SPAN		0x800000ULL	/* sections stay below PG_SEC_IOVA + this */
#define CSNE_PRINT_ENABLE	0x04U
#define CSNE_START		0x00U
#define CSNE_CONFIG_GET		0x03U
#define CSNE_RESOURCE_INFO_GET	0x22U
#define CSNE_LOAD_PROGRAM	0x200U
#define CSNE_DESTROY_PROGRAM	0x201U
#define CSNE_CREATE_PROCESS	0x202U
#define CSNE_TERMINATE_PROCESS	0x203U
#define CSNE_PROCEDURE_CALL	0x204U
#define PROG_COOKIE		0xadd0ULL
#define PROG_PRIORITY		2U
#define PROG_MAGIC		0x50454e41U	/* 'ANEP' */
#define PROG_VERSION		1U
#define PROG_MAX_SECS		9U
#define PROG_MAX_IO		16U
#define PROG_MAX_BUF		0xa000000ULL
#define PROG_MAX_BYTES		0x28000000ULL
#define PG_KERN_HEAD		0x4000U	/* section 2's first 16 KiB stays in its own record */
#define PG_CMD_WAIT_MS		2000U
#define PG_SETTLE_MS		20U
#define PG_ARENA		0x80000U	/* program surfaces carve inside the payload */
#define PG_OUT_DIGEST		0xd3a0124512a70025ULL	/* FNV-1a u32 digest of the proven output buffer */

/* Debug console. The J873g DockChannel debug UART's MMIO base is not in
 * the checked-in tables: the doc names the debug-USB/VDM host link, and
 * no s5l-uart base for T8152 is on file. UART_BASE=0 drops console to
 * the RAM result log only; set it once measured (make UART_BASE=0x...). */
#ifndef UART_BASE
#define UART_BASE		0ULL
#endif
#define UART_UTRSTAT		0x10
#define UART_UTRSTAT_TXE	(1U << 1)
#define UART_UTXH		0x20

/* The RAM result log: every emitted line also lands in this page at a
 * fixed offset inside the payload image, so the debug host can read the
 * proof over the host window without a working console path. */
#define RESULT_LOG_BYTES	4096U

#endif /* ANE_T8152_REGS_H */
