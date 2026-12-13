/* Host harness for the register-sequence steps (reg_step.h, shared
 * verbatim with payload.c). A fake register file feeds mmio_r32 and
 * captures mmio_w32; a scripted device answers psd_request's mailbox
 * poll. Asserts rung 1's PSD contract (REQUEST word lands, VALID +
 * matching STATUS acks, wrong-state or silent device fails on the
 * deadline with DIAG read) and rung 3's tunable walk (per-instance
 * table, read-modify-write only where the value differs, unchanged
 * registers never written).
 *
 * Build: cc -O0 -Wall -Wextra -o test_reg_step test_reg_step.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "regs.h"
#include "dart_tunables.h"

static char out[65536];
static unsigned int outlen;
static int fails;
static uint64_t now_ticks;

static void puts_(const char *s)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%s", s);
}

static void put_u64(uint64_t v)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%llu",
			   (unsigned long long)v);
}

static void put_hex(const char *tag, uint64_t v)
{
	puts_(tag);
	outlen += snprintf(out + outlen, sizeof(out) - outlen,
			   "0x%016llx\n", (unsigned long long)v);
}

/* ---- fake register file ---- */

#define RMAX 4096
static struct { uint64_t pa; uint32_t v; unsigned int w; } regs[RMAX];
static unsigned int nregs, nwrites, diag_reads;
/* device modes for the psd mailbox */
static int dev_silent, dev_wrong_state;

static int ri(uint64_t pa)
{
	unsigned int i;
	for (i = 0; i < nregs; i++)
		if (regs[i].pa == pa)
			return i;
	if (nregs < RMAX)
		regs[nregs].pa = pa, regs[nregs].v = 0, regs[nregs].w = 0;
	return nregs < RMAX ? (int)nregs++ : -1;
}

static uint32_t mmio_r32(uint64_t pa)
{
	int i = ri(pa);
	uint32_t v = i >= 0 ? regs[i].v : 0;

	/* the mailbox device: once REQUEST is written it raises VALID
	 * with the state echoed back (or a wrong state when scripted) */
	if (pa >= PSD_BASE && pa < PSD_BASE + ((uint64_t)256 << 8)) {
		uint64_t base = pa & ~0xffULL;
		uint64_t off = pa & 0xff;
		int r;
		if (off == PSD_VALID) {
			r = ri(base + PSD_REQUEST);
			return (r >= 0 && regs[r].w && !dev_silent) ? 1 : 0;
		}
		if (off == PSD_STATUS) {
			r = ri(base + PSD_REQUEST);
			if (r >= 0 && regs[r].w && !dev_silent)
				return dev_wrong_state ? (regs[r].v ^ 1) : regs[r].v;
		}
		if (off == PSD_DIAG)
			diag_reads++;
	}
	return v;
}

static void mmio_w32(uint64_t pa, uint32_t v)
{
	int i = ri(pa);
	if (i >= 0) {
		regs[i].v = v;
		regs[i].w++;
	}
	nwrites++;
}

static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static uint64_t cntpct(void) { return now_ticks; }
static uint64_t cntfreq(void) { return 24000000ULL; }

#include "reg_step.h"

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static void setup(void)
{
	nregs = nwrites = diag_reads = 0;
	dev_silent = dev_wrong_state = 0;
	now_ticks = 0;
	outlen = 0;
	memset(regs, 0, sizeof(regs));
}

static uint64_t rd(uint64_t pa)
{
	int i = ri(pa);
	return i >= 0 ? regs[i].v : 0;
}

static unsigned int writes_to(uint64_t pa)
{
	int i = ri(pa);
	return i >= 0 ? regs[i].w : 0;
}

int main(void)
{
	/* ---- psd_pa / psd_request ---- */
	setup();
	chk(psd_pa(0) == PSD_BASE && psd_pa(3) == PSD_BASE + (3ULL << 8),
	    "psd_pa slot stride");

	chk(psd_request(PSD_SLOT0, PSD_P0_RUN) == 0, "psd ack returns 0");
	chk(writes_to(psd_pa(PSD_SLOT0) + PSD_REQUEST) == 1 &&
	    rd(psd_pa(PSD_SLOT0) + PSD_REQUEST) == PSD_P0_RUN,
	    "REQUEST word written once with the state");
	chk(diag_reads == 0, "no DIAG read on the ack path");

	setup();
	dev_silent = 1;
	chk(psd_request(PSD_SLOT0, PSD_P0_RUN) == -1, "silent device times out");
	chk(diag_reads > 0, "timeout path reads DIAG");

	setup();
	dev_wrong_state = 1;
	chk(psd_request(PSD_SLOT1, PSD_P0_RUN) == -1,
	    "wrong-state ack polls to the deadline");
	chk(diag_reads > 0, "wrong-state timeout reads DIAG");

	/* ---- dart_pa / dart_apply_tunables ---- */
	setup();
	chk(dart_pa(0) == DART0_PA &&
	    dart_pa(3) == DART0_PA + 3 * DART_INST_STRIDE,
	    "dart_pa instance stride");

	/* all-default registers: only fields that differ get written */
	chk(dart_apply_tunables(0) == 0, "inst0 walk runs");
	{
		unsigned int i, expect = 0, got = 0;
		for (i = 0; i < DART_TUN0_N; i++) {
			uint32_t want = dart_tun0[i].val;
			if (want) {
				expect++;
				if (writes_to(DART0_PA + dart_tun0[i].off) == 1 &&
				    rd(DART0_PA + dart_tun0[i].off) == want)
					got++;
			} else {
				if (writes_to(DART0_PA + dart_tun0[i].off))
					chk(0, "zero-value field written anyway");
			}
		}
		chk(got == expect, "inst0 writes exactly the non-default fields");
	}
	chk(strstr(out, " tunables changed ") != 0, "walk logs the count");

	/* inst 3 walks dart_tun3 at its own base */
	setup();
	chk(dart_apply_tunables(3) == 0, "inst3 walk runs");
	chk(writes_to(DART0_PA + dart_tun0[0].off) == 0,
	    "inst3 never touches the inst0 table");
	{
		unsigned int i, expect = 0, got = 0;
		uint64_t base = DART0_PA + 3 * DART_INST_STRIDE;
		for (i = 0; i < DART_TUN3_N; i++) {
			uint32_t want = dart_tun3[i].val;
			if (want) {
				expect++;
				if (writes_to(base + dart_tun3[i].off) == 1 &&
				    rd(base + dart_tun3[i].off) == want)
					got++;
			} else {
				if (writes_to(base + dart_tun3[i].off))
					chk(0, "zero-value tun3 field written anyway");
			}
		}
		chk(got == expect, "inst3 writes exactly the non-default tun3 fields");
	}

	/* pre-set registers already matching: zero writes */
	setup();
	{
		unsigned int i;
		for (i = 0; i < DART_TUN0_N; i++)
			if (dart_tun0[i].mask == ~0u)
				mmio_w32(DART0_PA + dart_tun0[i].off, dart_tun0[i].val);
			else {
				int r = ri(DART0_PA + dart_tun0[i].off);
				regs[r].v = dart_tun0[i].val;	/* pre-set, uncaptured */
			}
		nwrites = 0;
	}
	chk(dart_apply_tunables(0) == 0 && nwrites == 0,
	    "matching registers are not rewritten");

	/* RMW preserves bits outside the mask */
	setup();
	{
		int r = ri(DART0_PA + dart_tun0[0].off);
		regs[r].v = 0xaaaa5555;
	}
	chk(dart_apply_tunables(0) == 0, "rmw walk runs");
	if (dart_tun0[0].mask != ~0u)
		chk((rd(DART0_PA + dart_tun0[0].off) & ~dart_tun0[0].mask) ==
		    (0xaaaa5555 & ~dart_tun0[0].mask),
		    "bits outside the mask preserved");

	printf("test_reg_step: %d failure(s)\n", fails);
	return fails ? 1 : 0;
}
