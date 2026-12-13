/*
 * BMN-04 draft: the smallest ANE MMIO compute on T8103.
 *
 * Chainloaded in RAM by the lab aura/m1n1 loader over the KIS
 * debug-USB path (no OS, no ASC firmware — T8103 drives the ANE
 * through the host task manager, omarchy-ane docs section 1 of
 * t6021-ane-bringup-findings.md). Powers the PMGR chain, maps five
 * buffers through the three Gen1 ANE DARTs, enqueues the h13-anec
 * add [1,64,1,1] program on queue 4, polls the IRQ event lines for
 * completion, and prints the output word plus the 64 valid lanes
 * on the debug uart.
 *
 * NEVER RUN without Main's same-hour word: this is a lab-Mac boot
 * payload under the 2026-11-28 boot-change rule. Build and stage only.
 */

#include <stdint.h>
#include <stddef.h>
#include "regs.h"

#define LO32(x)		((uint32_t)(uintptr_t)(x))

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
static inline void isb(void) { __asm__ volatile("isb" ::: "memory"); }

static unsigned long cache_line(void)
{
	unsigned long ctr;
	__asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
	return 16UL << ((ctr >> 16) & 0xf);	/* DminLine: log2(words) */
}

static void dc_op_range(void *p, size_t n, int clean)
{
	uintptr_t s = (uintptr_t)p & ~(cache_line() - 1);
	uintptr_t e = (uintptr_t)p + n;
	for (; s < e; s += cache_line()) {
		if (clean)
			__asm__ volatile("dc cvac, %0" :: "r"(s) : "memory");
		else
			__asm__ volatile("dc ivac, %0" :: "r"(s) : "memory");
	}
	dsb();
}

/* ---------- uart ---------- */

#ifndef UART_BASE
#define UART_BASE 0x235200000UL
#endif

static void uart_putc(char c)
{
	uint64_t n = 0;
	while (!(mmio_r(UART_BASE, UART_UTRSTAT) & UART_UTRSTAT_TXE)) {
		if (++n > (1UL << 22))
			return;			/* uart absent/hung: drop */
	}
	mmio_w(UART_BASE, UART_UTXH, (uint8_t)c);
}

#include "ane_add_io.h"
/* ---------- buffers (bss; VA == PA under the flat map) ---------- */

__attribute__((aligned(4096))) static uint64_t dart_mid[512];
__attribute__((aligned(4096))) static uint64_t dart_leaf[512];

__attribute__((aligned(4096))) static uint8_t buf_btsp[4096];
__attribute__((aligned(4096))) static uint8_t buf_cmd[20480];
__attribute__((aligned(4096))) static uint8_t buf_out[16384];
__attribute__((aligned(4096))) static uint8_t buf_in0[16384];
__attribute__((aligned(4096))) static uint8_t buf_in1[16384];

#include "ane_add.h"
