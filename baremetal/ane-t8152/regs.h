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
 * 0x419600000 + 0x74000). CPU_STATUS lives there. */
#define ASC_CPU_STATUS		(ENGINE_PA + 0x1600048)	/* board: 0xa */
#define ASC_RVBAR		(ENGINE_PA + 0x1050000)	/* board: 0x10000000001 */
#define RVBAR_EXPECT		0x10000000001ULL

/* H18 mailbox-interrupt block at engine + 0x18a0000 (T8152 layout):
 * SCRATCH table, host doorbell, IPI pending and ack. READ-ONLY here. */
#define MBI_SCRATCH(i)		(ENGINE_PA + 0x18a0024 + (i) * 4)	/* SCRATCH0..7 */
#define MBI_DOORBELL		(ENGINE_PA + 0x18a4000)
#define MBI_IPI_PENDING		(ENGINE_PA + 0x18ac000)
#define MBI_IPI_ACK		(ENGINE_PA + 0x18b0000)

/* Postoffice mailbox 12 (RTKit channel lives here; rung 4 will use it):
 * second 64 KiB half of ADT reg[2] (0x316000000 + 0x1c000), aperture
 * 0x316010c00, channel 24. RX +0x00, TX +0x10, STATUS +0x20. */
#define POFFICE_APERTURE	0x316010c00ULL
#define POFFICE_RX		(POFFICE_APERTURE + 0x00)
#define POFFICE_TX		(POFFICE_APERTURE + 0x10)
#define POFFICE_STATUS		(POFFICE_APERTURE + 0x20)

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
