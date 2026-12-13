/* Host harness for the whole rung-6 program exchange (rung6_prog.h,
 * shared verbatim with payload.c). The blob is the checked-in
 * matvec-h18g.anep — the same bytes prog.S links on target. A scripted
 * fake firmware inside the stubbed fw_service answers every posted
 * IO-ring command: echoes the op, hands the slot back, plants the
 * program/process ids, and on PROCEDURE_CALL writes the output
 * buffer — 4094 zero words then two words solved offline so the
 * FNV-1a u32 digest lands exactly on PG_OUT_DIGEST (the FNV prime is
 * invertible mod 2^64) — then posts the finish event to the T2H ring.
 * Asserts: the CSNE command order, the LOAD_PROGRAM section records
 * (sec 2 -> PG_KERN_IOVA minus its 16 KiB head, sec 3 -> PG_TEXT_IOVA,
 * the rest bumping from PG_SEC_IOVA), the PROCEDURE_CALL header and
 * element encodings, the staged bytes incl. the text_const overlap,
 * the DART l3 graft and the 4-instance sid flush, the finish-cookie
 * match and the digest gate; plus the refused-command, no-finish,
 * wrong-digest, bad-magic, missing-text and missing-IO exits.
 *
 * Build: cc -O0 -Wall -Wextra -o test_rung6_prog test_rung6_prog.c
 * (run from this directory so the .anep resolves) */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[131072];
static unsigned int outlen;
static int fails;
static unsigned int doorbells;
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

static void put_u64(uint64_t v)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%llu",
			   (unsigned long long)v);
}

static void mmio_w32(uint64_t pa, uint32_t v) { (void)pa; (void)v; doorbells++; }
static uint32_t mmio_r32(uint64_t pa) { (void)pa; return 0; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }
static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static uint64_t cntpct(void) { return now_ticks; }
static uint64_t cntfreq(void) { return 24000000ULL; }

static int flushes;		/* dart_flush_sids stub call count */
static int last_flush_sids;
static int dart_flush_sids(uint64_t base, int sids)
{
	(void)base;
	flushes++;
	last_flush_sids = sids;
	return 0;
}

#include "regs.h"
#include "dart_tunables.h"
#include "reg_step.h"
#include "dart_tables.h"
#include "surf_tables.h"
#include "prog_parse.h"
#include "io_rings.h"

/* the helpers payload.c owns — the harness supplies the same shapes */
static struct hs_ring ch[HS_CH_COUNT];

static void hs_put(uint8_t *b, unsigned int off, unsigned int sz, uint64_t v)
{
	unsigned int i;

	for (i = 0; i < sz; i++)
		b[off + i] = (uint8_t)(v >> (8 * i));
}

static int name_eq(const char *a, const char *b)
{
	while (*a && *a == *b) {
		a++;
		b++;
	}
	return *a == *b;
}

/* the checked-in blob, loaded so negative cases can mutate a copy */
static uint8_t anep[0x40000];
static uint64_t anep_len;
#define prog_anep_start anep
#define prog_anep_end (anep + anep_len)

#include "rung6_prog.h"

/* ---- fake firmware state ---- */

#define FAKE_PROG 7U
#define FAKE_PROC 3U
#define EV_IOVA (HS_POOL_IOVA + 0x20000)

static int fw_calls, nops;
static unsigned int ops[16];
static unsigned int refuse_op = ~0u;	/* ack 1 for this op */
static int bad_out, no_finish;
static uint64_t lp_iova[PROG_MAX_SECS + 1], lp_size[PROG_MAX_SECS + 1];
static uint32_t pc_prog, pc_proc, pc_prio, pc_count, pc_elem_id[4],
		pc_elem_type[4];
static uint64_t pc_cookie, pc_elem_iova[4], pc_elem_size[4];

static void w32(uint8_t *p, uint32_t v)
{
	p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
}

/* The arena carve sequence rung6_prog performs, replayed so the
 * harness can name each surface (the leaf PTE truncates to device-PA
 * width, so the va cannot come back through the table on host). */
static uint64_t sec_off(unsigned int i)
{
	uint64_t off = 0, al;
	unsigned int j;

	for (j = 0; j < i; j++) {
		al = pd.sec[j].id == 3 ? 0x8000 : DART_PGSZ;
		off += (pd.sec[j].size + al - 1) & ~(al - 1);
	}
	return off;
}

static uint64_t kern_off(void)
{
	return sec_off(pd.nsec);
}

static uint64_t io_off(unsigned int idx)
{
	uint64_t off = kern_off(), ksz = 0;
	unsigned int i;

	for (i = 0; i < pd.nsec; i++)
		if (pd.sec[i].id == 2)
			ksz = pd.sec[i].size - PG_KERN_HEAD;
	off += (ksz + DART_PGSZ - 1) & ~(DART_PGSZ - 1);
	for (i = 0; i < idx; i++)
		off += (pd.io[i].size + DART_PGSZ - 1) & ~(DART_PGSZ - 1);
	return off;
}

static void post_finish(void)
{
	uint8_t *ev = hs_pool_mem + (EV_IOVA - HS_POOL_IOVA);
	uint64_t *slot = t2h_ring->base + (uint64_t)t2h_cursor * 8;
	int i;

	for (i = 0; i < 0x28; i++)
		ev[i] = 0;
	hs_put(ev, 8, 8, PROG_COOKIE);
	hs_put(ev, 0x1c, 4, 1);
	slot[0] = EV_IOVA;
	slot[1] = 0x28;
}

static int fw_service(void)
{
	uint64_t *slot = io_ring->base + (uint64_t)io_cursor * 8;
	uint8_t *cmd = hs_pool_mem + HS_CMD_OFF;
	uint64_t dma;
	unsigned int op;

	fw_calls++;
	if (slot[0] & 1)
		return 0;	/* host-owned: nothing posted */
	dma = slot[0];
	if (dma != HS_POOL_IOVA + HS_CMD_OFF)
		return 0;
	op = le16(cmd + 4);
	ops[nops++] = op;
	switch (op) {
	case CSNE_LOAD_PROGRAM: {
		unsigned int id;

		for (id = 1; id <= PROG_MAX_SECS; id++) {
			const uint8_t *r = cmd + 8 + (uint64_t)(id - 1) * 0x30;

			lp_iova[id] = le64(r + 0x18);
			lp_size[id] = le64(r + 0x20);
		}
		w32(cmd + 0x1b8, FAKE_PROG);
		break;
	}
	case CSNE_CREATE_PROCESS:
		pc_prog = le32(cmd + 8);
		w32(cmd + 0xc, FAKE_PROC);
		break;
	case CSNE_PROCEDURE_CALL: {
		unsigned int i;

		pc_prog = le32(cmd + 8);
		pc_proc = le32(cmd + 0xc);
		pc_prio = le32(cmd + 0x18);
		pc_cookie = le64(cmd + 0x20);
		pc_count = le32(cmd + 0x28);
		for (i = 0; i < pc_count && i < 4; i++) {
			const uint8_t *r = cmd + 0x60 + (uint64_t)i * 0x30;

			pc_elem_id[i] = le32(r + 0x04);
			pc_elem_type[i] = le32(r + 0x08);
			pc_elem_iova[i] = le64(r + 0x18);
			pc_elem_size[i] = le64(r + 0x20);
		}
		for (i = 0; i < pc_count; i++) {
			uint8_t *b;

			if (pc_elem_type[i] != 1)
				continue;
			b = pg_arena + io_off(i);
			memset(b, 0, pc_elem_size[i]);
			/* words 4094/4095 solved offline so the digest
			 * equals PG_OUT_DIGEST */
			if (bad_out)
				w32(b + pc_elem_size[i] - 8, 0x4eba8215U ^ 1);
			else {
				w32(b + pc_elem_size[i] - 8, 0x4eba8215U);
				w32(b + pc_elem_size[i] - 4, 0x1830b8dfU);
			}
		}
		if (!no_finish)
			post_finish();
		break;
	}
	default:
		break;
	}
	w32(cmd + 4, op);
	w32(cmd + 6, op == refuse_op);
	slot[2] = 0;		/* slot ack: zero means accepted */
	slot[0] = dma | 1;
	return 0;
}

/* ---- fixture ---- */

static uint64_t io_slots[8 * 8], t2h_slots[8 * 8];

static void load_anep(void)
{
	FILE *f = fopen("matvec-h18g.anep", "rb");

	if (!f || !(anep_len = fread(anep, 1, sizeof(anep), f))) {
		fprintf(stderr, "matvec-h18g.anep unreadable\n");
		fails++;
		return;
	}
	fclose(f);
}

static void reset(void)
{
	int i;

	load_anep();
	memset(&pd, 0, sizeof(pd));
	memset(dart_l3, 0, sizeof(dart_l3));
	memset(dart_l2, 0, sizeof(dart_l2));
	memset(dart_l1, 0, sizeof(dart_l1));
	memset(dart_l2_pg, 0, sizeof(dart_l2_pg));
	memset(dart_l1_pg, 0, sizeof(dart_l1_pg));
	dart_l2_pg_idx = -1;
	dart_ntab = 3;
	dart_sids = 0xf;
	pg_arena_off = 0;
	io_ring = t2h_ring = 0;
	io_cursor = t2h_cursor = 0;
	t2h_fin = 0;
	fw_calls = nops = flushes = doorbells = 0;
	refuse_op = ~0u;
	bad_out = no_finish = last_flush_sids = 0;
	outlen = 0;
	memset(lp_iova, 0, sizeof(lp_iova));
	memset(lp_size, 0, sizeof(lp_size));
	memset(ch, 0, sizeof(ch));
	memset(io_slots, 0, sizeof(io_slots));
	memset(t2h_slots, 0, sizeof(t2h_slots));
	for (i = 0; i < 8; i++)
		io_slots[i * 8] = 1;	/* all io slots host-owned */
	ch[0].type = 0; ch[0].bit = 0; ch[0].slots = 8;
	ch[0].base = io_slots;
	memcpy(ch[0].name, "IO", 3);
	ch[1].type = 1; ch[1].bit = 1; ch[1].slots = 8;
	ch[1].base = t2h_slots;
	memcpy(ch[1].name, "IO_T2H", 7);
}

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

int main(void)
{
	static const unsigned int want_ops[] = {
		CSNE_PRINT_ENABLE, CSNE_START, CSNE_CONFIG_GET,
		CSNE_RESOURCE_INFO_GET, CSNE_LOAD_PROGRAM,
		CSNE_CREATE_PROCESS, CSNE_PROCEDURE_CALL,
		CSNE_TERMINATE_PROCESS, CSNE_DESTROY_PROGRAM
	};
	unsigned int i;
	uint8_t *t3, *kn;
	uint64_t s2off, s3off;

	/* the whole proven exchange on the real blob, digest matched */
	reset();
	chk(rung6_prog() == 0, "proven run returns 0");
	chk(nops == 9, "nine csne commands issued");
	for (i = 0; i < (unsigned int)nops && i < 9; i++)
		chk(ops[i] == want_ops[i], "csne op order");
	chk(lp_iova[2] == PG_KERN_IOVA, "sec2 record iovas at the kern surface");
	chk(lp_size[2] == pd.sec[1].size - PG_KERN_HEAD,
	    "sec2 record size drops the kern head");
	chk(lp_iova[3] == PG_TEXT_IOVA, "sec3 record iovas at the text surface");
	chk(lp_size[3] == pd.sec[2].size, "sec3 record size is whole");
	chk(lp_iova[1] == PG_SEC_IOVA + sec_off(0),
	    "sec1 record bumps from PG_SEC_IOVA");
	chk(lp_size[1] == pd.sec[0].size, "sec1 record size is whole");
	chk(pc_prog == FAKE_PROG && pc_proc == FAKE_PROC,
	    "procedure call carries the planted ids");
	chk(pc_prio == PROG_PRIORITY && pc_cookie == PROG_COOKIE,
	    "procedure call priority and cookie");
	chk(pc_count == 2, "procedure call element count");
	chk(pc_elem_id[0] == 4 && pc_elem_type[0] == 1 &&
	    pc_elem_iova[0] == PG_BUFS_IOVA && pc_elem_size[0] == 0x4000,
	    "out element record");
	chk(pc_elem_id[1] == 5 && pc_elem_type[1] == 0 &&
	    pc_elem_iova[1] == PG_BUFS_IOVA + 0x4000 && pc_elem_size[1] == 0x4000,
	    "in element record");
	chk(flushes == DART_INSTANCES && last_flush_sids == 0xf,
	    "sid flush ran on every instance");
	/* staging proof: the surfaces carry the blob's bytes */
	s3off = pd.sec[2].off;
	s2off = pd.sec[1].off;
	t3 = pg_arena + sec_off(2);
	chk(!memcmp(t3, anep + s3off, pd.sec[2].size),
	    "text surface carries sec3 bytes");
	chk(!memcmp(t3 + PG_TEXT_CONST, anep + s2off, PG_KERN_HEAD),
	    "text_const overlap carries sec2's head");
	kn = pg_arena + kern_off();
	chk(!memcmp(kn, anep + s2off + PG_KERN_HEAD,
		    pd.sec[1].size - PG_KERN_HEAD),
	    "kern surface carries sec2's tail");
	chk(dart_l3[(PG_BUFS_IOVA >> DART_LEVEL_SHIFT(3)) & (DART_PTES - 1)] ==
	    (DART_PTE_PADDR((uint64_t)dart_l2_pg) | DART_PTE_VALID),
	    "pg window grafted onto the l3 top");
	chk(strstr(out, "digest matches the pinned output") != 0,
	    "digest gate passed");

	/* firmware refusal on LOAD_PROGRAM -> rung6 fails */
	reset();
	refuse_op = CSNE_LOAD_PROGRAM;
	chk(rung6_prog() == -1, "refused load_program fails");
	chk(nops == 5, "refusal stops the sequence");

	/* firmware never posts the finish event -> deadline, then the
	 * TERMINATE/DESTROY unload pair still runs */
	reset();
	no_finish = 1;
	chk(rung6_prog() == -1, "no finish event fails");
	chk(strstr(out, "no finish event") != 0, "finish timeout reported");
	chk(nops == 9 && ops[7] == CSNE_TERMINATE_PROCESS &&
	    ops[8] == CSNE_DESTROY_PROGRAM,
	    "unload pair ran after the timeout");

	/* wrong output words -> digest mismatch after a clean unload */
	reset();
	bad_out = 1;
	chk(rung6_prog() == -1, "wrong digest fails");
	chk(strstr(out, "digest mismatch") != 0, "mismatch reported");
	chk(nops == 9, "teardown ops still ran");

	/* corrupt blob -> pg_parse refuses before any command */
	reset();
	anep[0] = 'X';
	chk(rung6_prog() == -1 && nops == 0, "bad magic refuses early");

	/* pack without section 3 -> layout refusal before any command */
	reset();
	anep[0x60] = 8;	/* relabel the id-3 section record */
	chk(rung6_prog() == -1 && nops == 0, "missing text section refuses");

	/* channel table without an IO channel -> immediate refusal */
	reset();
	ch[0].name[0] = 'X';
	chk(rung6_prog() == -1 && nops == 0, "missing IO channel refuses");
	chk(strstr(out, "no IO channel") != 0, "channel miss reported");

	printf("test_rung6_prog: %d failure(s)\n", fails);
	return fails != 0;
}
