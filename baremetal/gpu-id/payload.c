/*
 * BMN GPU leg, milestones 0+1: the GPU answers without an OS.
 *
 * Chainloaded in RAM by the lab aura/m1n1 loader over the KIS
 * debug-USB path on the-13-inch-host (T8103, G13G). Powers the GPU's PMGR chain
 * (ps_pmp -> ps_gfx), reads the six-word identity block plus the
 * three core-mask words out of the SGX window, prints them on the
 * debug uart and PASS/FAILs against the G13G golden decode
 * (family 0x4, variant 0x2, 8 cores / 1 cluster / 1 die).
 *
 * No DART, no ASC, no command submission — those are milestone two.
 * The GPU power state is LEFT ON after the read; the chainload path
 * reboots into Linux afterwards anyway.
 *
 * NEVER RUN without Main's same-hour word: this is a lab-Mac boot
 * payload under the 2026-11-28 boot-change rule. Build and stage only.
 */

#include <stdint.h>
#include <stddef.h>
#include "regs.h"

/* ---------- MMIO ---------- */

static inline void mmio_w(uintptr_t base, uint32_t off, uint32_t v)
{
	__asm__ volatile("str %w0, [%1]" :: "r"(v), "r"(base + off) : "memory");
}
static inline uint32_t mmio_r(uintptr_t base, uint32_t off)
{
	uint32_t v;
	__asm__ volatile("ldr %w0, [%1]" : "=r"(v) : "r"(base + off) : "memory");
	return v;
}

static inline void dsb(void) { __asm__ volatile("dsb sy" ::: "memory"); }

__attribute__((always_inline, noreturn)) static inline void park(void)
{
	for (;;)
		__asm__ volatile("wfe");
}

/* ---------- uart ---------- */

#ifndef UART_BASE
#define UART_BASE 0x235200000UL
#endif
#define UART_UTRSTAT	0x10
#define UART_UTRSTAT_TXE (1U << 1)
#define UART_UTXH	0x20

static void uart_putc(char c)
{
	uint64_t n = 0;
	while (!(mmio_r(UART_BASE, UART_UTRSTAT) & UART_UTRSTAT_TXE)) {
		if (++n > (1UL << 22))
			return;			/* uart absent/hung: drop */
	}
	mmio_w(UART_BASE, UART_UTXH, (uint8_t)c);
}

#include "gpu_id_io.h"

#include "gpu_id.h"
