/*
 * Host-side proof for the gpu-id T8103 payload (BMN-GPUID-1).
 *
 * Compiles the shipped gpu_id_io.h/gpu_id.h verbatim over a scripted
 * MMIO register file, and drives the real payload_main through the
 * milestone 0+1 path: the two-word PMGR chain (ps_pmp -> ps_gfx), the
 * six-word SGX identity block plus the three core-mask words, and the
 * G13G golden decode.  The payload's terminal `for(;;) wfe` park is
 * exited by longjmp out of the uart seam when the GPU_ID_RESULT line
 * completes — payload.c stays verbatim.
 *
 *   ./test_gpu_id            run every case
 *   ./test_gpu_id <case>     run one named case
 *
 * No hardware, no boot.
 */

#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <setjmp.h>
#include "regs.h"

/* ---------- scripted register file (sparse: SGX offsets are large) -- */

struct ent { uintptr_t base; uint32_t off, v; };
#define RCAP	4096
static struct ent regfile[RCAP];
static size_t nreg;

static uint32_t *regp(uintptr_t base, uint32_t off)
{
	for (size_t i = 0; i < nreg; i++)
		if (regfile[i].base == base && regfile[i].off == off)
			return &regfile[i].v;
	if (nreg < RCAP) {
		regfile[nreg].base = base; regfile[nreg].off = off;
		regfile[nreg].v = 0;
		return &regfile[nreg++].v;
	}
	return 0;
}

struct iorec { uintptr_t base; uint32_t off, v; };
#define WCAP	4096
static struct iorec wlog[WCAP]; static size_t nwr;
static struct iorec rlog[16384]; static size_t nrd;

/* scripting knobs */
static int pmgr_never;		/* ACTUAL never follows target */
static int pmgr_busy;		/* ACTUAL lands with BUSY latched */
static int pmgr_armed;
static uint32_t id_version = 0x04020000;	/* G13G: fam 4, var 2 */
static uint32_t id_counts1 = 0x00010108;	/* 8c / 1 cluster / 1 die */
static uint32_t core_mask0 = 0x000000ff;

static void mmio_w(uintptr_t base, uint32_t off, uint32_t v)
{
	uint32_t *p = regp(base, off);
	if (p) *p = v;
	if (nwr < WCAP) {
		wlog[nwr].base = base; wlog[nwr].off = off;
		wlog[nwr].v = v; nwr++;
	}
	if (base == PMGR_BASE)
		pmgr_armed = 1;
}

static uint32_t mmio_r(uintptr_t base, uint32_t off)
{
	uint32_t *p = regp(base, off);
	uint32_t v = p ? *p : 0;
	if (nrd < 16384) {
		rlog[nrd].base = base; rlog[nrd].off = off;
		rlog[nrd].v = v; nrd++;
	}
	if (base == PMGR_BASE && pmgr_armed && !pmgr_never) {
		v &= ~PMGR_PS_ACTUAL;
		v |= PMGR_PS_ACTIVE << 4;
		if (pmgr_busy)
			v |= PMGR_BUSY;
		if (p) *p = v;
		return v;
	}
	if (base == SGX_BASE) {
		if (off == SGX_ID_VERSION)  return id_version;
		if (off == SGX_ID_COUNTS_1) return id_counts1;
		if (off == SGX_CORE_MASK)   return core_mask0;
		return v;
	}
	return v;
}

static void dsb(void) {}

/* ---------- uart capture + park escape ---------- */

static char out_buf[65536];
static size_t out_n;
static jmp_buf park_jmp;

static void uart_putc(char c)
{
	if (out_n < sizeof(out_buf) - 1)
		out_buf[out_n++] = c;
	out_buf[out_n] = 0;
}

__attribute__((noreturn)) static void park(void)
{
	longjmp(park_jmp, 1);
}

#include "gpu_id_io.h"
#include "gpu_id.h"

/* ---------- checks ---------- */

static int fails, checks;

static void ok(int cond, const char *msg)
{
	checks++;
	if (!cond) {
		fails++;
		printf("FAIL: %s\n", msg);
	}
}

static int out_has(const char *s)
{
	out_buf[out_n] = 0;
	return strstr(out_buf, s) != NULL;
}

static void reset_state(void)
{
	nreg = nwr = nrd = 0; out_n = 0; out_buf[0] = 0;
	pmgr_never = pmgr_busy = pmgr_armed = 0;
	id_version = 0x04020000; id_counts1 = 0x00010108;
	core_mask0 = 0x000000ff;
}

static void run_main(void)
{
	if (setjmp(park_jmp) == 0)
		payload_main();
}

/* pmgr chain writes in order, each carrying target=0xf and no
 * disable/reset/auto/busy bits */
static void check_pmgr_order(void)
{
	long at = 0;
	for (unsigned i = 0; i < sizeof(PMGR_CHAIN)/sizeof(PMGR_CHAIN[0]);
	     i++) {
		size_t k;
		for (k = (size_t)at; k < nwr; k++)
			if (wlog[k].base == PMGR_BASE &&
			    wlog[k].off == PMGR_CHAIN[i])
				break;
		ok(k < nwr, "pmgr chain write missing/out of order");
		if (k >= nwr) return;
		ok((wlog[k].v & PMGR_PS_TARGET) == PMGR_PS_ACTIVE &&
		   !(wlog[k].v & (PMGR_DEV_DISABLE | PMGR_PS_RESET |
				  PMGR_AUTO_ENABLE | PMGR_BUSY |
				  PMGR_PS_FLAGS)),
		   "pmgr write did not carry target=0xf");
		at = (long)k + 1;
	}
}

/* the nine identity reads in payload order after the chain */
static void check_id_order(void)
{
	static const uint32_t offs[9] = {
		SGX_ID_VERSION, SGX_ID_UNK08, SGX_ID_COUNTS_1,
		SGX_ID_COUNTS_2, SGX_ID_UNK18, SGX_ID_CLUSTERS,
		SGX_CORE_MASK, SGX_CORE_MASK + 4, SGX_CORE_MASK + 8 };
	size_t at = 0;
	for (int i = 0; i < 9; i++) {
		size_t k;
		for (k = at; k < nrd; k++)
			if (rlog[k].base == SGX_BASE &&
			    rlog[k].off == offs[i])
				break;
		ok(k < nrd, "identity read missing/out of order");
		if (k >= nrd) return;
		at = k + 1;
	}
}

static void case_happy(void)
{
	reset_state();
	run_main();
	ok(out_has("GPU_ID_RESULT PASS"), "happy: PASS marker");
	ok(out_has("id_version   0x04020000"), "happy: id_version");
	ok(out_has("core_mask    0x000000ff"), "happy: core_mask w0");
	ok(out_has("decode: family 0x04 variant 0x02  cores/cluster 08"),
	   "happy: decode line");
	check_pmgr_order();
	check_id_order();
}

static void case_pmgr_timeout(void)
{
	reset_state();
	pmgr_never = 1;
	run_main();
	ok(out_has("pmgr 0x003d8"), "pmgr_timeout: first chain word");
	ok(out_has(" FAIL rc=-1"), "pmgr_timeout: timeout rc");
	ok(out_has("GPU_ID_RESULT FAIL power"),
	   "pmgr_timeout: power FAIL");
}

static void case_pmgr_busy(void)
{
	reset_state();
	pmgr_busy = 1;
	run_main();
	ok(out_has(" FAIL rc=-2"), "pmgr_busy: busy-latch rc");
	ok(out_has("GPU_ID_RESULT FAIL power"), "pmgr_busy: power FAIL");
}

static void case_decode_fail(void)
{
	reset_state();
	id_version = 0x05020000;	/* family 0x5, not G13 */
	run_main();
	ok(out_has("decode: family 0x05"), "decode_fail: readback");
	ok(out_has("GPU_ID_RESULT FAIL decode"),
	   "decode_fail: decode FAIL");
	/* the failure is post-power: chain + identity reads still ran */
	check_pmgr_order();
	check_id_order();
}

struct { const char *name; void (*fn)(void); } cases[] = {
	{ "happy", case_happy },
	{ "pmgr_timeout", case_pmgr_timeout },
	{ "pmgr_busy", case_pmgr_busy },
	{ "decode_fail", case_decode_fail },
};

int main(int argc, char **argv)
{
	for (unsigned i = 0; i < sizeof(cases)/sizeof(cases[0]); i++) {
		if (argc > 1 && strcmp(argv[1], cases[i].name))
			continue;
		cases[i].fn();
	}
	printf("%s: %d checks, %d failed\n",
	       fails ? "FAIL" : "PASS", checks, fails);
	return fails ? 1 : 0;
}
