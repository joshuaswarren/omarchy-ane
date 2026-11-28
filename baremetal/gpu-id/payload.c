/*
 * BMN GPU leg, milestones 0+1: the GPU answers without an OS.
 *
 * Chainloaded in RAM by the lab aura/m1n1 loader over the KIS
 * debug-USB path on the-13-inch-host (T8103, G13G). Powers the GPU's PMGR chain
 * (ps_pmp -> ps_gfx), reads the seven-word identity block plus the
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

static void puts_(const char *s)
{
	while (*s) {
		if (*s == '\n')
			uart_putc('\r');
		uart_putc(*s++);
	}
}
static void put_hex(uint64_t v, int digits)
{
	const char *h = "0123456789abcdef";
	for (int i = digits - 1; i >= 0; i--)
		uart_putc(h[(v >> (i * 4)) & 0xf]);
}
static void put_u32(uint32_t v) { put_hex(v, 8); }

/* ---------- pmgr ---------- */

static int pmgr_on(uint32_t off)
{
	uint32_t w = mmio_r(PMGR_BASE, off);
	w &= ~(PMGR_DEV_DISABLE | PMGR_PS_RESET | PMGR_AUTO_ENABLE |
	       PMGR_PS_FLAGS | PMGR_BUSY | PMGR_PS_TARGET);
	w |= PMGR_PS_ACTIVE;			/* target */
	mmio_w(PMGR_BASE, off, w);
	for (uint64_t t = 0; t < (1UL << 24); t++) {
		w = mmio_r(PMGR_BASE, off);
		if ((w & PMGR_PS_ACTUAL) == (PMGR_PS_ACTIVE << 4))
			return w & PMGR_BUSY ? -2 : 0;
	}
	return -1;
}

static int power_chain(void)
{
	for (unsigned i = 0; i < sizeof(PMGR_CHAIN) / sizeof(PMGR_CHAIN[0]); i++) {
		int rc = pmgr_on(PMGR_CHAIN[i]);
		puts_("  pmgr 0x");
		put_hex(PMGR_CHAIN[i], 5);
		puts_(" word 0x");
		put_u32(mmio_r(PMGR_BASE, PMGR_CHAIN[i]));
		if (rc) {
			puts_(" FAIL rc=-");
			put_hex((uint32_t)(-rc), 1);
			puts_("\n");
			return -1;
		}
		puts_("\n");
	}
	return 0;
}

/* ---------- payload ---------- */

void payload_main(void)
{
	puts_("\ngpu-id: milestone 0 (chainload+uart) reached\n");
	puts_("pmgr chain (pmp -> gfx):\n");
	if (power_chain()) {
		puts_("GPU_ID_RESULT FAIL power\n");
		goto park;
	}
	dsb();
	puts_("gpu power on; reading identity block:\n");

	uint32_t ver    = mmio_r(SGX_BASE, SGX_ID_VERSION);
	uint32_t unk08  = mmio_r(SGX_BASE, SGX_ID_UNK08);
	uint32_t cnt1   = mmio_r(SGX_BASE, SGX_ID_COUNTS_1);
	uint32_t cnt2   = mmio_r(SGX_BASE, SGX_ID_COUNTS_2);
	uint32_t unk18  = mmio_r(SGX_BASE, SGX_ID_UNK18);
	uint32_t nclu   = mmio_r(SGX_BASE, SGX_ID_CLUSTERS);
	uint32_t mask0  = mmio_r(SGX_BASE, SGX_CORE_MASK);
	uint32_t mask1  = mmio_r(SGX_BASE, SGX_CORE_MASK + 4);
	uint32_t mask2  = mmio_r(SGX_BASE, SGX_CORE_MASK + 8);

	puts_("  id_version   0x"); put_u32(ver);
	puts_("  id_unk08 0x");    put_u32(unk08);
	puts_("\n  id_counts1   0x"); put_u32(cnt1);
	puts_("  id_counts2   0x"); put_u32(cnt2);
	puts_("\n  id_unk18     0x"); put_u32(unk18);
	puts_("  id_clusters    0x"); put_u32(nclu);
	puts_("\n  core_mask    0x"); put_u32(mask0);
	puts_(" 0x");               put_u32(mask1);
	puts_(" 0x");               put_u32(mask2);
	puts_("\n");

	uint32_t family    = (ver >> 24) & 0xff;
	uint32_t variant   = (ver >> 16) & 0xff;
	uint32_t cores_pc  = cnt1 & 0xff;
	uint32_t clusters  = (cnt1 >> 8) & 0xff;
	uint32_t dies      = (cnt1 >> 16) & 0xf;

	puts_("decode: family 0x"); put_hex(family, 2);
	puts_(" variant 0x");       put_hex(variant, 2);
	puts_("  cores/cluster ");  put_hex(cores_pc, 2);
	puts_(" clusters ");        put_hex(clusters, 2);
	puts_(" dies ");            put_hex(dies, 1);
	puts_("\n");

	/* G13G golden: family 4, variant 2, 8 cores in 1 cluster, 1 die,
	 * core mask 0xff in word0. */
	int ok = family == 0x4 && variant == 0x2 &&
		 cores_pc == 8 && clusters == 1 && dies == 1 &&
		 mask0 == 0xff;

	puts_(ok ? "GPU_ID_RESULT PASS\n" : "GPU_ID_RESULT FAIL decode\n");
park:
	for (;;)
		__asm__ volatile("wfe");
}
