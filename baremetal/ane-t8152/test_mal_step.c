/* Host harness for the SHAREDMALLOC answer step (mal_step.h,
 * shared verbatim with payload.c). Feeds mal_poll a fake ring of
 * crafted entries and asserts the kernel-side contract of
 * ane_h18_mal_step: idle and already-answered slots are skipped,
 * MALLOC gets the next free carve slot with the answer encoded
 * hdr=iova|1 / slot2=index+1, page-alignment and capacity are
 * enforced, FREE acks and clears the buffer for reuse, malformed
 * entries fail the rung, and each answered entry rings the ring's
 * doorbell bit and advances the cursor.
 *
 * Build: cc -O0 -Wall -Wextra -o test_mal_step test_mal_step.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[65536];
static unsigned int outlen;
static int fails;
static unsigned int doorbells;
static uint64_t last_doorbell;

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

static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }

#include "regs.h"
#include "surf_tables.h"
#include "mal_step.h"

#define SLOTS 4
static uint64_t ring[SLOTS * 8];

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

/* a MALLOC request slot: hdr 0, size in slot[1], mode word in
 * slot[2] at or under 0xffffffff */
static void req_malloc(unsigned int s, uint64_t size)
{
	memset(ring + s * 8, 0, HS_CH_SLOT);
	ring[s * 8 + 1] = size;
	ring[s * 8 + 2] = 0;
}

static void setup(void)
{
	memset(ring, 0, sizeof(ring));
	memset(mal_buf_iova, 0, sizeof(mal_buf_iova));
	memset(mal_buf_size, 0, sizeof(mal_buf_size));
	mal_buf_n = 0;
	mal_off = 0;
	mal_ring = ring;
	mal_slots = SLOTS;
	mal_bit = 3;
	mal_cursor = 0;
	doorbells = 0;
}

int main(void)
{
	setup();
	(void)fw_ptr; (void)pg_alloc;

	/* no ring armed: no-op */
	mal_ring = 0;
	chk(mal_poll() == 0, "unarmed ring is a no-op");
	setup();

	/* empty slot: hdr 0, size 0 -> nothing pending */
	chk(mal_poll() == 0 && doorbells == 0 && mal_cursor == 0,
	    "empty slot is a no-op");

	/* already-answered slot: hdr bit 0 set -> skip */
	ring[0] = HS_MAL_IOVA | 1;
	chk(mal_poll() == 0 && doorbells == 0 && mal_cursor == 0,
	    "answered slot is skipped");

	/* MALLOC: page-aligned inside the carve */
	setup();
	req_malloc(0, 0x4000);
	chk(mal_poll() == 1, "malloc answered");
	chk(ring[0] == (HS_MAL_IOVA | 1), "answer hdr is iova|1");
	chk(ring[1] == 0, "size field cleared");
	chk(ring[2] == 1, "answer names buffer index + 1");
	chk(mal_buf_iova[0] == HS_MAL_IOVA && mal_buf_size[0] == 0x4000,
	    "buffer 0 carved at carve base");
	chk(mal_buf_n == 1 && mal_off == 0x4000, "carve accounting advanced");
	chk(doorbells == 1 && last_doorbell == (1U << 3), "doorbell bit rung once");
	chk(mal_cursor == 1, "cursor advanced");

	/* second MALLOC lands in the next slot and the next buffer */
	req_malloc(1, 0x8000);
	chk(mal_poll() == 1, "second malloc answered");
	chk(mal_buf_iova[1] == HS_MAL_IOVA + 0x4000 && mal_buf_size[1] == 0x8000,
	    "buffer 1 carved after buffer 0");
	chk(ring[8 + 2] == 2, "answer names index + 1");
	chk(mal_cursor == 2, "cursor advanced again");

	/* refusals */
	setup();
	req_malloc(0, 0x2000 + 1);
	chk(mal_poll() == -1 && doorbells == 0, "misaligned size refused");
	req_malloc(0, HS_MAL_MAX_SIZE + DART_PGSZ);
	chk(mal_poll() == -1 && doorbells == 0, "over-max size refused");
	req_malloc(0, HS_MAL_MAX_SIZE);
	chk(mal_poll() == 1, "max-size malloc accepted");
	req_malloc(1, HS_MAL_MAX_SIZE);
	chk(mal_poll() == 1, "carve accepts two max-size buffers");
	req_malloc(2, DART_PGSZ);
	chk(mal_poll() == -1 && doorbells == 2, "over-carve refused");

	/* carve exhaustion via buffer-count cap */
	setup();
	{
		unsigned int i;
		for (i = 0; i < HS_MAL_MAX_BUFS; i++) {
			mal_buf_iova[i] = HS_MAL_IOVA + i * DART_PGSZ;
			mal_buf_size[i] = DART_PGSZ;
		}
		mal_buf_n = HS_MAL_MAX_BUFS;
		mal_off = HS_MAL_MAX_BUFS * DART_PGSZ;
	}
	req_malloc(0, DART_PGSZ);
	chk(mal_poll() == -1 && doorbells == 0, "no free buffer slot refused");

	/* malformed entry: hdr set without the answered bit, nonzero
	 * size and mode -> not a MALLOC, not a FREE */
	setup();
	ring[0] = 0xdead0000;		/* nonzero, bit0 clear */
	ring[1] = 0x1000;
	ring[2] = 0x100000000ULL;	/* mode above the MALLOC bound */
	chk(mal_poll() == -1 && doorbells == 0, "malformed entry refused");

	/* FREE: hdr is the iova, size and mode zero -> bare ack + clear */
	setup();
	mal_buf_iova[0] = HS_MAL_IOVA;
	mal_buf_size[0] = 0x4000;
	mal_buf_iova[1] = HS_MAL_IOVA + 0x4000;
	mal_buf_size[1] = 0x8000;
	mal_buf_n = 2;
	mal_off = 0xc000;
	ring[0] = HS_MAL_IOVA;		/* FREE the first buffer */
	ring[1] = 0;
	ring[2] = 0;
	chk(mal_poll() == 1, "free answered");
	chk(ring[0] == 1, "free ack is bare 1");
	chk(mal_buf_iova[0] == 0 && mal_buf_size[0] == 0, "freed buffer cleared");
	chk(mal_buf_iova[1] == HS_MAL_IOVA + 0x4000, "other buffer untouched");
	chk(doorbells == 1 && mal_cursor == 1, "free rings the doorbell");

	/* slot reuse: the freed index answers the next MALLOC */
	req_malloc(1, DART_PGSZ);
	chk(mal_poll() == 1, "malloc after free answered");
	chk(mal_buf_iova[0] == HS_MAL_IOVA + mal_off - DART_PGSZ &&
	    ring[8 + 2] == 1, "freed slot 0 reused for the new buffer");

	/* cursor wraps modulo mal_slots */
	setup();
	mal_cursor = SLOTS - 1;
	req_malloc(SLOTS - 1, DART_PGSZ);
	chk(mal_poll() == 1 && mal_cursor == 0, "cursor wraps at the ring end");

	printf("test_mal_step: %d failure(s)\n", fails);
	return fails ? 1 : 0;
}
