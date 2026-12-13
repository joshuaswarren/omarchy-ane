/* Host harness for payload_main.h's full rung orchestration (shared
 * verbatim with payload.c). One integration drive: every per-rung seam
 * merged so the real rung0_adt .. rung6_prog run end to end against a
 * scripted world — FDT blob, PSD mailbox, DART register file, RTKit
 * mailbox, SCRATCH handshake + channel table, and a fake firmware
 * answering the IO ring. payload_main ends in for(;;) once the
 * ANE_T8152_RESULT marker prints, so puts_ longjmps out on it.
 *
 * Build: cc -O0 -Wall -Wextra -o test_payload_main test_payload_main.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <setjmp.h>

static uint32_t mmio_r32(uint64_t pa);
static uint64_t mmio_r64(uint64_t pa);
static void mmio_w32(uint64_t pa, uint32_t v);
static void po_load16(uint64_t pa, uint32_t w[4]);
static void po_store16(uint64_t pa, const uint32_t w[4]);
static void puts_(const char *s);
static void put_u64(uint64_t v);
static void put_hex(const char *tag, uint64_t v);
static void dc_clean(void *p, uint64_t len);
static void dc_inval(void *p, uint64_t len);
static uint64_t cntpct(void);
static uint64_t cntfreq(void);
static void udelay(uint64_t us);
static int dart_flush_sids(uint64_t base, int sids);
static int dart_map_range(uint64_t iova, uint64_t pa, uint64_t size);
static void hs_put(uint8_t *b, unsigned int off, unsigned int sz, uint64_t v);
static int fw_service(void);

#include "regs.h"

static char out[524288];
static unsigned int outlen;
static int fails;
static uint64_t now_ticks;
static jmp_buf done_jb;
static int done_jmp;

static void puts_(const char *s)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%s", s);
	if (strstr(s, "ANE_T8152_RESULT") && done_jmp)
		longjmp(done_jb, 1);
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

static uint64_t cntfreq(void) { return 24000000ULL; }
static uint64_t cntpct(void) { return now_ticks += 500000; }
static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }

/* payload.c's hs_put, verbatim semantics: little-endian field store. */
static void hs_put(uint8_t *b, unsigned int off, unsigned int sz, uint64_t v)
{
	unsigned int i;

	for (i = 0; i < sz; i++)
		b[off + i] = (uint8_t)(v >> (8 * i));
}

/* ---- at-site globals the headers reference ---- */

static char result_log[RESULT_LOG_BYTES];
uint64_t fdt_ptr, entry_mode, fdt_size;
#include "adt.h"
static uint8_t adt_dapf[DAPF_MAX_SLICES * DAPF_SLICE_BYTES];
static unsigned int adt_dapf_slices;

__attribute__((aligned(16384)))
static uint8_t dma_buf[DART_PGSZ];

/* the checked-in blob, loaded so negative cases can mutate a copy */
static uint8_t anep[0x40000];
static uint64_t anep_len;
#define prog_anep_start anep
#define prog_anep_end (anep + anep_len)

/* ---- generic register file + scripted mailbox ---- */

#define RMAX 8192
static struct { uint64_t pa; uint32_t v; unsigned int w; } regs[RMAX];
static unsigned int nregs;
static uint64_t rvbar_val;
static int lock_stuck;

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

static void sreg(uint64_t pa, uint32_t v) { regs[ri(pa)].v = v; }
static uint32_t greg(uint64_t pa) { return regs[ri(pa)].v; }
static unsigned int gwrote(uint64_t pa) { return regs[ri(pa)].w; }

static uint64_t rx_q[64][2];
static unsigned int rx_head, rx_tail;
static uint64_t base_rx[3][2];
static int base_rx_set[3];
static uint64_t tx_log[64];
static unsigned int tx_n;
static unsigned int tx_free = 4;

static void fw_post(uint64_t msg0, uint64_t msg1)
{
	rx_q[rx_tail][0] = msg0;
	rx_q[rx_tail][1] = msg1;
	rx_tail++;
}

static uint64_t m0(unsigned int type, uint64_t low)
{
	return ((uint64_t)type << RTK_TYPE_SHIFT) | low;
}

static int flush_rc, flush_calls;

static int dart_flush_sids(uint64_t base, int sids)
{
	(void)base; (void)sids;
	flush_calls++;
	return flush_rc;
}

static struct { uint64_t iova, pa, size; } map_log[64];
static unsigned int map_n;

static int dart_map_range(uint64_t iova, uint64_t pa, uint64_t size)
{
	map_log[map_n].iova = iova;
	map_log[map_n].pa = pa;
	map_log[map_n].size = size;
	map_n++;
	return 0;
}

#include "rung0_fdt.h"
#include "dart_tunables.h"
#include "dart_tables.h"
#include "reg_step.h"
#include "rung3_dart.h"
#include "rtk_step.h"
#include "rung4_rtkit.h"
#include "surf_tables.h"
#include "mal_step.h"
#include "prog_parse.h"
#include "hs_chan.h"
#include "rung5_handshake.h"
#include "io_rings.h"
#include "rung6_prog.h"
#include "payload_main.h"

/* ---- firmware-side scenario scripting ---- */

static int post_table_at;	/* SCRATCH0 poll count to post the table */
static uint64_t table_iova;
static int s0_polls;
static int clear_s3_at;		/* SCRATCH3 read count to clear it */
static int s3_polls;

static __attribute__((unused)) void
fw_post_base(unsigned int chan, uint64_t msg0, uint64_t msg1)
{
	unsigned int i;
	for (i = 0; i < 3; i++)
		if (po_cand[i] == chan)
			break;
	base_rx[i][0] = msg0;
	base_rx[i][1] = msg1;
	base_rx_set[i] = 1;
}

static uint32_t mmio_r32(uint64_t pa)
{
	unsigned int i;

	/* the scratch page round-trip reads through a host pointer */
	if (pa >= (uint64_t)(uintptr_t)dma_buf &&
	    pa < (uint64_t)(uintptr_t)(dma_buf + sizeof(dma_buf)))
		return *(volatile uint32_t *)(uintptr_t)pa;
	if (pa == POFFICE_STATUS)
		return ((rx_tail - rx_head) & POFFICE_ST_RX_MASK) |
		       ((tx_free << POFFICE_ST_TX_SHIFT) & POFFICE_ST_TX_MASK);
	for (i = 0; i < 3; i++)
		if (pa == POFFICE_BASE + po_cand[i] * PO_STRIDE + 0x20)
			return base_rx_set[i] ? 1 : 0;
	if (pa == MBI_SCRATCH(0) && gwrote(MBI_SCRATCH(7))) {
		/* The pub write + WAKE already happened: this read is a
		 * table-wait poll. */
		s0_polls++;
		if (post_table_at > 0 && s0_polls >= post_table_at) {
			sreg(MBI_SCRATCH(0), (uint32_t)table_iova);
			sreg(MBI_SCRATCH(1), (uint32_t)(table_iova >> 32));
			sreg(MBI_SCRATCH(7), HS_READY);
		}
	}
	if (pa == MBI_SCRATCH(3) && gwrote(MBI_SCRATCH(3))) {
		s3_polls++;
		if (clear_s3_at > 0 && s3_polls >= clear_s3_at)
			sreg(MBI_SCRATCH(3), 0);
	}
	return regs[ri(pa)].v;
}

static uint64_t mmio_r64(uint64_t pa)
{
	if (pa == ASC_RVBAR)
		return rvbar_val;
	return regs[ri(pa)].v;
}

static void mmio_w32(uint64_t pa, uint32_t v)
{
	uint64_t off = pa & 0x1ffff;
	uint64_t base = pa & ~0x1ffffULL;
	int i;

	if (off == DART_ERROR) {		/* W1C: write back to clear */
		i = ri(pa);
		if (i >= 0) { regs[i].v &= ~v; regs[i].w++; }
		return;
	}
	if (off == DART_UNPROTECT) {	/* release PROTECT bits */
		i = ri(base + DART_PROTECT);
		if (i >= 0 && !lock_stuck)
			regs[i].v &= ~v;
		return;
	}
	if (off == DART_PROTECT_LOCK)
		return;				/* set-once: writes drop */
	if (pa >= PSD_BASE && pa < PSD_BASE + 0x40 * PSD_WIN_SIZE &&
	    (pa & (PSD_WIN_SIZE - 1)) == PSD_REQUEST) {
		/* The mailbox acks instantly: valid + status echo. */
		sreg((pa & ~(uint64_t)(PSD_WIN_SIZE - 1)) + PSD_STATUS,
		     v & PSD_STATE_MASK);
		sreg((pa & ~(uint64_t)(PSD_WIN_SIZE - 1)) + PSD_VALID, 1);
	}
	i = ri(pa);
	if (i >= 0) { regs[i].v = v; regs[i].w++; }
}

static void po_load16(uint64_t pa, uint32_t w[4])
{
	uint64_t m0v = 0, m1 = 0;
	unsigned int i;

	if (pa == POFFICE_RX) {
		if (rx_head < rx_tail) {
			m0v = rx_q[rx_head][0];
			m1 = rx_q[rx_head][1];
			rx_head++;
		}
	} else {
		for (i = 0; i < 3; i++)
			if (pa == POFFICE_BASE + po_cand[i] * PO_STRIDE) {
				if (base_rx_set[i]) {
					m0v = base_rx[i][0];
					m1 = base_rx[i][1];
					base_rx_set[i] = 0;
				}
				break;
			}
	}
	w[0] = (uint32_t)m0v;
	w[1] = (uint32_t)(m0v >> 32);
	w[2] = (uint32_t)m1;
	w[3] = (uint32_t)(m1 >> 32);
}

static void po_store16(uint64_t pa, const uint32_t w[4])
{
	if (pa == POFFICE_TX)
		tx_log[tx_n++] = ((uint64_t)w[1] << 32) | w[0];
}

/* ---------- synthetic FDT writer (big-endian) ---------- */

static uint8_t stb[4096], strb[1024], fdt[8192];
static uint32_t stl, stroff;

static void e32(uint8_t *p, uint32_t v)
{
	p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v;
}

static void tok32(uint32_t v)
{
	e32(stb + stl, v);
	stl += 4;
}

static uint32_t str_add(const char *s)
{
	uint32_t o = stroff;
	strcpy((char *)strb + o, s);
	stroff += strlen(s) + 1;
	return o;
}

static void node_open(const char *name)
{
	tok32(FDT_BEGIN_NODE);
	do { stb[stl++] = (uint8_t)*name; } while (*name++);
	while (stl & 3)
		stb[stl++] = 0;
}

static void node_close(void)
{
	tok32(FDT_END_NODE);
}

static void prop_fdt(const char *name, const void *d, uint32_t len)
{
	tok32(FDT_PROP);
	tok32(len);
	tok32(str_add(name));
	memcpy(stb + stl, d, len);
	stl += len;
	while (stl & 3)
		stb[stl++] = 0;
}

static void prop_be32(const char *name, uint32_t v)
{
	uint8_t d[4];
	e32(d, v);
	prop_fdt(name, d, 4);
}

static uint32_t fdt_done(void)
{
	uint32_t ts = 40 + stl + stroff;
	e32(fdt + 0, FDT_MAGIC);
	e32(fdt + 4, ts);
	e32(fdt + 8, 40);		/* off_dt_struct */
	e32(fdt + 12, 40 + stl);	/* off_dt_strings */
	e32(fdt + 20, 17);		/* version */
	e32(fdt + 32, stroff);		/* size_dt_strings */
	e32(fdt + 36, stl);		/* size_dt_struct */
	memcpy(fdt + 40, stb, stl);
	memcpy(fdt + 40 + stl, strb, stroff);
	return ts;
}

static void fdt_reset(void)
{
	stl = stroff = 0;
	memset(fdt, 0, sizeof(fdt));
}

/* The kernel-entry devtree: ane0 with reg/ane-type/power props and
 * dart-ane0 carrying two dapf slices. */
static uint32_t build_good_fdt(void)
{
	uint8_t reg[32], dapf[520];
	uint32_t i;

	for (i = 0; i < 32; i++)
		reg[i] = 0;
	e32(reg + 0, 0); e32(reg + 4, 0x01616000);
	e32(reg + 8, 0); e32(reg + 12, 0x0006c000);
	e32(reg + 16, 0); e32(reg + 20, 0x01140000);
	e32(reg + 24, 0); e32(reg + 28, 0x00004000);
	for (i = 0; i < sizeof(dapf); i++)
		dapf[i] = (uint8_t)i;
	fdt_reset();
	node_open("");
		node_open("arm-io");
			node_open("ane0");
			prop_be32("ane-type", 176);
			prop_fdt("reg", reg, 32);
			prop_fdt("power-gates", reg, 8);
			node_close();
			node_open("dart-ane0");
			prop_fdt("dapf-instance-1", dapf, 52);
			prop_fdt("dapf-instance-2", dapf + 52, 52);
			node_close();
		node_close();
	node_close();
	tok32(FDT_END);
	return fdt_done();
}

/* ---------- channel-table builder (test_hs_chan.c's convention) ---- */

#define TABLE_IOVA	(HS_IPC_IOVA + 0x1000)
#define RING0		(HS_IPC_IOVA + 0x2000)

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

static void good_table(void)
{
	unsigned int i;
	uint64_t *io;

	ent(0, "IO", 0, 0, 8, RING0);
	ent(1, "IO_T2H", 1, 1, 8, RING0 + 0x400);
	ent(2, "SHAREDMALLOC", 1, 2, 8, RING0 + 0x800);
	for (i = 3; i < HS_CH_COUNT; i++) {
		char nm[8];
		snprintf(nm, sizeof(nm), "A%u", i);
		ent(i, nm, 2, 0, 1, RING0 + 0xc00 + (i - 3) * 0x80);
	}
	/* channels come up with the io ring's slots host-owned */
	io = (uint64_t *)surf_ptr(1, RING0);
	for (i = 0; i < 8; i++)
		io[i * 8] = 1;
}

/* ---- fake firmware state (test_rung6_prog.c's model) ---- */

#define FAKE_PROG 7U
#define FAKE_PROC 3U
#define EV_IOVA (HS_POOL_IOVA + 0x20000)

static int fw_calls, nops;
static unsigned int ops[16];
static int bad_out, no_finish;
static uint64_t lp_iova[PROG_MAX_SECS + 1], lp_size[PROG_MAX_SECS + 1];
static uint32_t pc_prog, pc_proc, pc_prio, pc_count, pc_elem_id[4],
		pc_elem_type[4];
static uint64_t pc_cookie, pc_elem_iova[4], pc_elem_size[4];

static void w32(uint8_t *p, uint32_t v)
{
	p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
}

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
	if (!io_ring)
		return 0;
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
	w32(cmd + 6, 0);	/* accepted */
	slot[2] = 0;
	slot[0] = dma | 1;
	return 0;
}

/* ---------- fixture ---------- */

static void check(int cond, const char *name)
{
	if (!cond) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static int logged(const char *needle)
{
	out[outlen] = 0;
	return strstr(out, needle) != NULL;
}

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

static void seed_params(unsigned int inst, uint32_t ias, uint32_t sids)
{
	uint64_t b = DART0_PA + (uint64_t)inst * DART_INST_STRIDE;
	sreg(b + DART_PARAMS3, (ias << 16));
	sreg(b + DART_PARAMS4, sids);
}

static void reset(void)
{
	unsigned int i;

	memset(regs, 0, sizeof(regs));
	nregs = 0;
	rx_head = rx_tail = tx_n = 0;
	memset(base_rx_set, 0, sizeof(base_rx_set));
	memset(&rtk, 0, sizeof(rtk));
	memset(hs_pool_mem, 0, sizeof(hs_pool_mem));
	memset(hs_ipc_mem, 0, sizeof(hs_ipc_mem));
	memset(hs_mal_mem, 0, sizeof(hs_mal_mem));
	memset(pg_arena, 0, sizeof(pg_arena));
	pg_arena_off = 0;
	mal_ring = 0;
	mal_slots = mal_bit = mal_cursor = 0;
	mal_buf_n = 0;
	mal_off = 0;
	memset(mal_buf_iova, 0, sizeof(mal_buf_iova));
	memset(mal_buf_size, 0, sizeof(mal_buf_size));
	memset(map_log, 0, sizeof(map_log));
	map_n = 0;
	flush_rc = 0;
	flush_calls = 0;
	hs_ipc_size = hs_heap_size = 0;
	now_ticks = 0;
	post_table_at = 0;
	table_iova = 0;
	s0_polls = s3_polls = 0;
	clear_s3_at = 0;
	tx_free = 4;
	memset(ch, 0, sizeof(ch));
	memset(dart_l3, 0, sizeof(dart_l3));
	memset(dart_l2, 0, sizeof(dart_l2));
	memset(dart_l1, 0, sizeof(dart_l1));
	memset(dart_l2_pg, 0, sizeof(dart_l2_pg));
	memset(dart_l1_pg, 0, sizeof(dart_l1_pg));
	dart_l2_pg_idx = -1;
	dart_ntab = dart_sids = 0;
	io_ring = t2h_ring = 0;
	io_cursor = t2h_cursor = 0;
	t2h_fin = 0;
	fw_calls = nops = 0;
	bad_out = no_finish = 0;
	memset(lp_iova, 0, sizeof(lp_iova));
	memset(lp_size, 0, sizeof(lp_size));
	memset(ops, 0, sizeof(ops));
	memset(&pd, 0, sizeof(pd));
	adt_dapf_slices = 0;
	fdt_ptr = fdt_size = 0;
	entry_mode = 1;
	rvbar_val = RVBAR_EXPECT;
	lock_stuck = 0;
	load_anep();
	for (i = 0; i < DART_INSTANCES; i++)
		seed_params(i, 42, 16);
	outlen = 0;
	out[0] = 0;
}

/* Stage the full happy world: devtree, psd, mailbox exchange, scratch
 * script, channel table, malloc answer. */
static void good_world(void)
{
	uint64_t *mal_slot0;

	entry_mode = 1;
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	fdt_size = build_good_fdt();
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST | (1ULL << 33) | 1), 0);
	fw_post(m0(RTK_AP_PWR, RTK_PWR_ON), 0);
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), 0x3fff);
	sreg(MBI_SCRATCH(3), 0x10001);
	sreg(MBI_SCRATCH(7), HS_READY);
	post_table_at = 3;
	table_iova = TABLE_IOVA;
	clear_s3_at = 2;
	good_table();
	mal_slot0 = (uint64_t *)surf_ptr(1, RING0 + 0x800);
	mal_slot0[0] = 0;
	mal_slot0[1] = 0x4000;
	mal_slot0[2] = 0;
	sreg(MBI_IPI_PENDING, 0x5);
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

	/* 1. full happy path: every rung passes, RESULT PASS. */
	reset();
	good_world();
	done_jmp = 1;
	if (!setjmp(done_jb))
		payload_main();
	done_jmp = 0;
	check(logged("rung0: PASS"), "full: rung0 pass");
	check(logged("rung1: PASS"), "full: rung1 pass");
	check(logged("rung2: PASS"), "full: rung2 pass");
	check(logged("rung2: CPU_STATUS"), "full: rung2 reads ran");
	check(logged("rung3: PASS"), "full: rung3 pass");
	check(logged("rung4: PASS"), "full: rung4 pass");
	check(gwrote(ASC_CPU_CONTROL) == 1 &&
	      (greg(ASC_CPU_CONTROL) & CPU_RUN), "full: RUN written");
	check(logged("rung5: PASS"), "full: rung5 pass");
	check(logged("rung6: PASS"), "full: rung6 pass");
	check(logged("ANE_T8152_RESULT PASS"), "full: RESULT PASS");
	check(!logged("ANE_T8152_RESULT FAIL"), "full: no FAIL marker");
	check(nops == 9, "full: nine commands answered");
	for (i = 0; i < sizeof(want_ops) / sizeof(want_ops[0]); i++)
		check(ops[i] == want_ops[i], "full: cmd sequence in order");
	check(pc_prog == FAKE_PROG && pc_proc == FAKE_PROC,
	      "full: procedure bound");
	check(pc_cookie == PROG_COOKIE, "full: cookie carried");
	check(greg(PSD_BASE + (PSD_SLOT0 << 8) + PSD_REQUEST) == PSD_P0_RUN,
	      "full: slot0 requested RUN");
	check(greg(PSD_BASE + (PSD_SLOT1 << 8) + PSD_REQUEST) == PSD_P0_RUN,
	      "full: slot1 requested RUN");
	check(rtk.ap_on == 1, "full: ap power latched");

	/* 2. no ane node in the FDT: rung0 fails, rung1 still runs, then
	 * the early-out — no later rungs, RESULT FAIL. */
	reset();
	good_world();
	fdt_reset();
	node_open("");
		node_open("arm-io");
			node_open("display0");
			node_close();
		node_close();
	node_close();
	tok32(FDT_END);
	fdt_size = fdt_done();
	done_jmp = 1;
	if (!setjmp(done_jb))
		payload_main();
	done_jmp = 0;
	check(logged("rung0: FAIL (devtree walked, no ane* node)"),
	      "no_ane: rung0 fail logged");
	check(greg(PSD_BASE + (PSD_SLOT0 << 8) + PSD_REQUEST) == PSD_P0_RUN,
	      "no_ane: rung1 requests still issued");
	check(!logged("rung1: PASS"), "no_ane: early-out skips rung1 pass");
	check(!logged("rung2"), "no_ane: early-out before rung2");
	check(logged("ANE_T8152_RESULT FAIL"), "no_ane: RESULT FAIL");

	/* 3. firmware never posts the table: rung5 fails, RESULT FAIL. */
	reset();
	good_world();
	post_table_at = 0;
	done_jmp = 1;
	if (!setjmp(done_jb))
		payload_main();
	done_jmp = 0;
	check(logged("rung4: PASS"), "no_table: rung4 still passed");
	check(logged("rung5: no table address in time"),
	      "no_table: deadline logged");
	check(logged("rung5: FAIL"), "no_table: rung5 fail logged");
	check(!logged("rung6: cmd"), "no_table: no rung6 commands");
	check(logged("ANE_T8152_RESULT FAIL"), "no_table: RESULT FAIL");

	/* 4. bad output digest: rung6 fails, RESULT FAIL. */
	reset();
	good_world();
	bad_out = 1;
	done_jmp = 1;
	if (!setjmp(done_jb))
		payload_main();
	done_jmp = 0;
	check(logged("rung5: PASS"), "bad_out: rung5 still passed");
	check(logged("rung6: FAIL"), "bad_out: rung6 fail logged");
	check(logged("ANE_T8152_RESULT FAIL"), "bad_out: RESULT FAIL");

	if (fails) {
		printf("%d FAILURES\n", fails);
		return 1;
	}
	printf("PASS test_payload_main\n");
	return 0;
}
