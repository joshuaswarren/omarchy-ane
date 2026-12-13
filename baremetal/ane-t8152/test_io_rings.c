/* Host harness for the rung-6 IO/T2H ring step (io_rings.h, shared
 * verbatim with payload.c). Fake rings feed t2h_drain posted events
 * and feed pg_cmd_body a stub fw_service that plays the firmware:
 * asserts the slot hand-back, the PROG_COOKIE finish match, the
 * command-block encoding (op LE at +4, body at the tail), and the
 * reply contract of ane_h18_cmd_body (dma|1 echo, len echo, zero
 * slot ack, op echo; nonzero ack -> -2, wrong reply -> -1, deadline
 * -> -3). A wrong slot ack or a loose cookie match ends the run
 * early or holds the firmware forever.
 *
 * Build: cc -O0 -Wall -Wextra -o test_io_rings test_io_rings.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[65536];
static unsigned int outlen;
static int fails;
static unsigned int doorbells;
static uint64_t last_doorbell;
static uint64_t now_ticks;	/* fake cntpct: 24000 ticks per ms */

static void puts_(const char *s)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%s", s);
}

static void put_hex(const char *tag, uint64_t v)
{
	puts_(tag);
	outlen += snprintf(out + outlen, sizeof(out) - outlen,
			   "0x%016llx\n", (unsigned long long)v);
}

static void mmio_w32(uint64_t pa, uint32_t v)
{
	(void)pa;
	doorbells++;
	last_doorbell = v;
}

static uint32_t mmio_r32(uint64_t pa) { (void)pa; return 0; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }
static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static uint64_t cntpct(void) { return now_ticks; }
static uint64_t cntfreq(void) { return 24000000ULL; }

static uint32_t le32(const void *p)
{
	const uint8_t *b = p;
	return b[0] | (b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

static uint64_t le64(const void *p)
{
	return le32(p) | (uint64_t)le32((const uint8_t *)p + 4) << 32;
}

#include "regs.h"
#include "surf_tables.h"
#include "io_rings.h"

/* ---- the fake firmware: on call `reply_at`, post the io reply ---- */

static int fw_calls, reply_at, reply_ack, reply_bad;

static int fw_service(void)
{
	uint64_t *slot, dma;

	fw_calls++;
	if (fw_calls == reply_at) {
		slot = io_ring->base + (uint64_t)io_cursor * 8;
		dma = slot[0];
		if (reply_bad)
			slot[0] = (dma ^ 0x80) | 1;	/* wrong iova echo */
		else
			slot[0] = dma | 1;
		slot[1] = slot[1];			/* len echo stands */
		slot[2] = 0;				/* zero slot ack */
		/* ack word at cmd+6 inside the command block */
		hs_pool_mem[HS_CMD_OFF + 6] = reply_ack;
		hs_pool_mem[HS_CMD_OFF + 7] = reply_ack >> 8;
	}
	return 0;
}

#define SLOTS 4
static uint64_t ioring[SLOTS * 8], t2hring[SLOTS * 8];
static struct hs_ring io_desc = { ioring, 0, SLOTS, 2, 0, "io" };
static struct hs_ring t2h_desc = { t2hring, 0, SLOTS, 3, 0, "t2h" };

static void setup(void)
{
	memset(ioring, 0, sizeof(ioring));
	memset(t2hring, 0, sizeof(t2hring));
	memset(mal_buf_iova, 0, sizeof(mal_buf_iova));
	memset(mal_buf_size, 0, sizeof(mal_buf_size));
	mal_buf_n = 0;
	io_ring = &io_desc;
	t2h_ring = &t2h_desc;
	io_cursor = t2h_cursor = 0;
	t2h_fin = 0;
	fw_calls = reply_at = reply_ack = reply_bad = 0;
	now_ticks = 0;
	doorbells = 0;
	outlen = 0;
}

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

/* one posted t2h event: slot hdr = event iova, len at +1; the event
 * lives in the mal carve so fw_ptr can resolve it */
static void post_t2h(unsigned int s, uint64_t iova, uint64_t len,
		     uint64_t cookie, uint32_t state)
{
	uint8_t *ev = hs_mal_mem + (iova - HS_MAL_IOVA);

	memset(ev, 0, 0x28);
	ev[8] = cookie; ev[9] = cookie >> 8; ev[10] = cookie >> 16;
	ev[11] = cookie >> 24; ev[12] = cookie >> 32; ev[13] = cookie >> 40;
	ev[14] = cookie >> 48; ev[15] = cookie >> 56;
	ev[0x1c] = state; ev[0x1d] = state >> 8;
	ev[0x1e] = state >> 16; ev[0x1f] = state >> 24;
	t2hring[s * 8] = iova;
	t2hring[s * 8 + 1] = len;
}

int main(void)
{
	setup();
	(void)pg_alloc; (void)mmio_r32; (void)mal_off;

	/* ---- t2h_drain ---- */
	t2h_ring = 0;
	t2h_drain();
	chk(doorbells == 0, "unarmed t2h ring is a no-op");
	setup();

	mal_buf_iova[0] = HS_MAL_IOVA;
	mal_buf_size[0] = 0x4000;
	mal_buf_n = 1;

	t2h_drain();
	chk(doorbells == 0 && t2h_cursor == 0, "empty t2h slot is a no-op");

	post_t2h(0, HS_MAL_IOVA, 0x28, PROG_COOKIE, 1);
	t2h_drain();
	chk(t2hring[0] == (HS_MAL_IOVA | 1), "t2h slot handed back hdr|1");
	chk(doorbells == 1 && last_doorbell == (1U << 3), "t2h doorbell rung");
	chk(t2h_cursor == 1, "t2h cursor advanced");
	chk(t2h_fin == 1, "finish cookie sets t2h_fin");

	setup();
	mal_buf_iova[0] = HS_MAL_IOVA;
	mal_buf_size[0] = 0x4000;
	mal_buf_n = 1;
	post_t2h(0, HS_MAL_IOVA, 0x28, PROG_COOKIE + 1, 1);	/* wrong cookie */
	t2h_drain();
	chk(t2h_fin == 0, "wrong cookie does not finish");
	chk(t2hring[0] == (HS_MAL_IOVA | 1) && t2h_cursor == 1,
	    "wrong-cookie slot still handed back");

	setup();
	t2hring[0] = 0xdead0000ULL;			/* iova no surface resolves */
	t2hring[1] = 0x28;
	t2h_drain();
	chk(t2h_fin == 0 && t2hring[0] == (0xdead0000ULL | 1) &&
	    t2h_cursor == 1, "unreadable iova logged, slot returned");
	chk(strstr(out, "t2h event iova unreadable") != 0, "unreadable iova logged");

	setup();
	t2hring[0] = HS_MAL_IOVA | 1;			/* already answered */
	t2h_drain();
	chk(doorbells == 0 && t2h_cursor == 0, "answered t2h slot stops the drain");

	/* ---- pg_cmd_body refusals (slot must be host-owned to reach any) ---- */
	setup();
	ioring[0] = HS_POOL_IOVA | 1;
	chk(pg_cmd_body(0x10, HS_CMD_BLOCK + 8, 0, 0) == -1 &&
	    doorbells == 0, "over-block len refused");
	chk(pg_cmd_body(0x10, 0x100, (const uint8_t *)"x", 0x200) == -1,
	    "body_len > len refused");
	chk(pg_cmd_body(0x10, 0x40, (const uint8_t *)"x", 0x3c) == -1,
	    "body tail under 8 bytes refused");
	ioring[0] = 0;
	chk(pg_cmd_body(0x10, 0x40, 0, 0) == -1, "not-host-owned slot refused");

	/* ---- pg_cmd_body happy path ---- */
	setup();
	ioring[0] = HS_POOL_IOVA | 1;
	reply_at = 2;					/* firmware answers on the 2nd wait pass */
	chk(pg_cmd_body(0x0204, 0x40, (const uint8_t *)"\xde\xad\xbe\xef", 4) == 0,
	    "command answered");
	chk(hs_pool_mem[HS_CMD_OFF + 4] == 0x04 &&
	    hs_pool_mem[HS_CMD_OFF + 5] == 0x02, "op encoded LE at cmd+4");
	chk(hs_pool_mem[HS_CMD_OFF + 0x3c] == 0xde &&
	    hs_pool_mem[HS_CMD_OFF + 0x3f] == 0xef, "body placed at the tail");
	chk(hs_pool_mem[HS_CMD_OFF + 8] != 0xde &&
	    hs_pool_mem[HS_CMD_OFF + 0x38] != 0xde, "body only at the tail");
	chk(doorbells == 1 && last_doorbell == (1U << 2), "io doorbell rung");
	chk(io_cursor == 1, "io cursor advanced on reply");

	/* ---- reply contract ---- */
	setup();
	ioring[0] = HS_POOL_IOVA | 1;
	reply_at = 1;
	reply_bad = 1;					/* wrong iova echo */
	chk(pg_cmd_body(0x10, 0x40, 0, 0) == -1, "wrong-reply hdr refused");
	chk(io_cursor == 1, "cursor advanced past the bad reply");

	setup();
	ioring[0] = HS_POOL_IOVA | 1;
	reply_at = 1;
	reply_ack = 7;					/* firmware refuses */
	chk(pg_cmd_body(0x10, 0x40, 0, 0) == -2, "fw ack nonzero -> -2");

	setup();
	ioring[0] = HS_POOL_IOVA | 1;
	reply_at = 0;					/* firmware never answers */
	chk(pg_cmd_body(0x10, 0x40, 0, 0) == -3, "deadline -> -3");
	chk(io_cursor == 0, "cursor held on timeout");

	/* ---- pg_settle ---- */
	setup();
	now_ticks = 0;
	chk(pg_settle(1) == 0, "settle returns on deadline");
	printf("test_io_rings: %d failure(s)\n", fails);
	return fails ? 1 : 0;
}
