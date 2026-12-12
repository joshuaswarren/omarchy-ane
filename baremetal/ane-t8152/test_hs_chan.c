/* Host harness for the rung-5 channel-table parse (hs_chan.h, shared
 * verbatim with payload.c). A scripted table is written into the real
 * handshake surface memory (hs_ipc_mem behind surf_ptr), and the
 * asserts cover ane_h18_chan_step's contract: well-formed tables parse
 * (fields decode, H2T slots owned, SHAREDMALLOC bound for mal_poll),
 * every refusal fires (unsurfaced table, empty name, type > 2,
 * bit >= 32, zero or over-limit slots, unaligned ring, ring in another
 * surface, ring-ring overlap, ring-table overlap), and a table without
 * SHAREDMALLOC parses leaving mal_ring unset.
 *
 * Build: cc -O0 -Wall -Wextra -o test_hs_chan test_hs_chan.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[65536];
static unsigned int outlen;
static int fails;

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

static void mmio_w32(uint64_t pa, uint32_t v) { (void)pa; (void)v; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }

#include "regs.h"
#include "surf_tables.h"
#include "prog_parse.h"
#include "mal_step.h"
#include "hs_chan.h"

#define TABLE_IOVA	(HS_IPC_IOVA + 0x1000)
#define RING0		(HS_IPC_IOVA + 0x2000)

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static int logged(const char *needle)
{
	out[outlen] = 0;
	return strstr(out, needle) != NULL;
}

static void reset(void)
{
	memset(ch, 0, sizeof(ch));
	memset(hs_ipc_mem, 0, sizeof(hs_ipc_mem));
	memset(hs_pool_mem, 0, sizeof(hs_pool_mem));
	mal_ring = 0;
	mal_slots = mal_bit = mal_cursor = 0;
	hs_ipc_size = 0x10000;
	hs_heap_size = 0;
	outlen = 0;
	out[0] = 0;
}

/* Write one table entry at index i: name, type, bit, slots, ring iova. */
static void ent(unsigned int i, const char *name, uint32_t type,
		uint32_t bit, uint64_t slots, uint64_t ring)
{
	uint8_t *e = surf_ptr(1, TABLE_IOVA) + i * HS_CH_ENTRY;
	unsigned int k;

	memset(e, 0, HS_CH_ENTRY);
	for (k = 0; name[k] && k < HS_CH_NAME_LEN - 1; k++)
		e[k] = (uint8_t)name[k];
	*(uint32_t *)(e + 0x40) = type;
	*(uint32_t *)(e + 0x44) = bit;
	*(uint64_t *)(e + 0x48) = slots;
	*(uint64_t *)(e + 0x50) = ring;
}

/* A baseline table: IO h2t (type 0), IO_T2H t2h (type 1),
 * SHAREDMALLOC (type 1) and five filler type-2 channels, each with a
 * distinct non-overlapping ring below the table. */
static void good_table(void)
{
	unsigned int i;

	ent(0, "IO", 0, 0, 4, RING0);
	ent(1, "IO_T2H", 1, 1, 2, RING0 + 0x400);
	ent(2, "SHAREDMALLOC", 1, 2, 8, RING0 + 0x800);
	for (i = 3; i < HS_CH_COUNT; i++) {
		char nm[8];
		snprintf(nm, sizeof(nm), "A%u", i);
		ent(i, nm, 2, 0, 1, RING0 + 0xc00 + (i - 3) * 0x80);
	}
}

int main(void)
{
	uint8_t *slotmem;

	/* 1. a well-formed table parses end to end */
	reset();
	good_table();
	chk(rung5_table_parse(TABLE_IOVA) == 0, "good table parses");
	chk(name_eq(ch[0].name, "IO") && ch[0].type == 0 &&
	    ch[0].bit == 0 && ch[0].slots == 4 && ch[0].iova == RING0,
	    "chan 0 decodes");
	chk(name_eq(ch[2].name, "SHAREDMALLOC"), "chan 2 decodes");
	chk(mal_ring == ch[2].base && mal_slots == 8 && mal_bit == 2 &&
	    mal_cursor == 0, "SHAREDMALLOC bound for mal_poll");
	/* every H2T slot owned: 24 zeroed bytes then s[0]=1 */
	slotmem = surf_ptr(1, RING0);
	chk(slotmem[0] == 1 && slotmem[1] == 0 && slotmem[23] == 0,
	    "h2t slot 0 owned");
	chk(slotmem[3 * HS_CH_SLOT] == 1, "h2t last slot owned");
	/* t2h ring untouched by the own-loop */
	chk(surf_ptr(1, RING0 + 0x400)[0] == 0, "t2h ring not owned");

	/* 2. table iova outside every surface refuses */
	reset();
	chk(rung5_table_parse(HS_IPC_IOVA + 0x80000) == -1,
	    "table outside surfaces refuses");
	chk(logged("not in our surfaces"), "unsurfaced table logged");

	/* 3. per-entry refusals, one defect each */
	reset();
	good_table();
	ent(1, "", 1, 1, 2, RING0 + 0x400);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "empty name refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 3, 1, 2, RING0 + 0x400);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "type 3 refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 1, 32, 2, RING0 + 0x400);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "bit 32 refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 1, 1, 0, RING0 + 0x400);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "zero slots refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 1, 1, HS_CH_MAX_SLOTS + 1, RING0 + 0x400);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "over-limit slots refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 1, 1, 2, RING0 + 0x400 + 0x20);	/* 0x20-aligned */
	chk(rung5_table_parse(TABLE_IOVA) == -1, "unaligned ring refuses");

	reset();
	good_table();
	ent(1, "IO_T2H", 1, 1, 2, HS_POOL_IOVA + 0x400);	/* pool surface */
	chk(rung5_table_parse(TABLE_IOVA) == -1,
	    "ring in another surface refuses");

	/* 4. ring-vs-ring overlap: chan 3's ring covers chan 2's */
	reset();
	good_table();
	ent(3, "A3", 2, 0, 12, RING0 + 0x800 - 0x40);	/* starts inside chan 2's ring */
	chk(rung5_table_parse(TABLE_IOVA) == -1, "ring-ring overlap refuses");
	chk(logged("rings overlap"), "ring overlap logged");

	/* 5. ring-vs-table overlap: chan 3's ring covers the table */
	reset();
	good_table();
	ent(3, "A3", 2, 0, 1, TABLE_IOVA + 0x40);
	chk(rung5_table_parse(TABLE_IOVA) == -1, "ring-table overlap refuses");
	chk(logged("overlaps table"), "table overlap logged");

	/* 6. no SHAREDMALLOC: parses, mal_ring stays unset, noted */
	reset();
	ent(0, "IO", 0, 0, 4, RING0);
	ent(1, "IO_T2H", 1, 1, 2, RING0 + 0x400);
	{
		unsigned int i;
		for (i = 2; i < HS_CH_COUNT; i++) {
			char nm[8];
			snprintf(nm, sizeof(nm), "A%u", i);
			ent(i, nm, 2, 0, 1, RING0 + 0xc00 + (i - 2) * 0x80);
		}
	}
	chk(rung5_table_parse(TABLE_IOVA) == 0, "no-mal table parses");
	chk(mal_ring == 0, "mal_ring stays unset");
	chk(logged("no SHAREDMALLOC ring"), "missing malloc ring noted");

	if (fails == 0)
		printf("PASS test_hs_chan\n");
	return fails != 0;
}
