/* Host harness for rung5_handshake.h's SCRATCH handshake + settle
 * (shared verbatim with payload.c). The scripted mailbox reuses
 * test_rung4_rtkit.c's seam: rx_q firmware->payload messages, tx_log
 * sends, po_load16 pops, POFFICE_STATUS from queue depth. A generic
 * register file adds the MBI block (SCRATCH0..7, DOORBELL, IPI
 * PENDING/ACK) and ASC_CPU_STATUS. A scenario hook in mmio_r32 lets
 * the firmware advance the handshake (post the table address, clear
 * SCRATCH3) at scripted poll counts.
 *
 * Build: cc -O0 -Wall -Wextra -o test_rung5_handshake test_rung5_handshake.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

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

#include "regs.h"

static char out[262144];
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

/* ~20ms per read: the 1000ms wait windows expire after ~48 polls and
 * the 100ms settle after ~5 iterations. */
static uint64_t cntfreq(void) { return 24000000ULL; }
static uint64_t cntpct(void) { return now_ticks += 500000; }
static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }

/* ---- generic register file (MBI + ASC blocks) ---- */

#define RMAX 512
static struct { uint64_t pa; uint32_t v; unsigned int w; } regs[RMAX];
static unsigned int nregs;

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
static unsigned int gwrote(uint64_t pa) { return regs[ri(pa)].w; }

/* ---- scripted mailbox (test_rtk_step.c's seam) ---- */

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

static int flush_rc, flush_calls;

static int dart_flush_sids(uint64_t base, int sids)
{
	(void)base; (void)sids;
	flush_calls++;
	return flush_rc;
}

/* ---- mapping + init-block stubs (payload.c's at-site helpers) ---- */

static struct { uint64_t iova, pa, size; } map_log[64];
static unsigned int map_n, map_fail_at = ~0u;

static int dart_map_range(uint64_t iova, uint64_t pa, uint64_t size)
{
	map_log[map_n].iova = iova;
	map_log[map_n].pa = pa;
	map_log[map_n].size = size;
	map_n++;
	return map_n > map_fail_at ? -1 : 0;
}

/* payload.c's hs_put, verbatim semantics: little-endian field store. */
static void hs_put(uint8_t *b, unsigned int off, unsigned int sz, uint64_t v)
{
	unsigned int i;

	for (i = 0; i < sz; i++)
		b[off + i] = (uint8_t)(v >> (8 * i));
}

#include "dart_tunables.h"
#include "dart_tables.h"
#include "reg_step.h"
#include "rtk_step.h"
#include "surf_tables.h"
#include "mal_step.h"
#include "prog_parse.h"
#include "hs_chan.h"
#include "rung5_handshake.h"

/* ---- firmware-side scenario scripting ---- */

static int post_table_at;	/* SCRATCH0 poll count to post the table */
static uint64_t table_iova;
static int s0_polls;
static int clear_s3_at;		/* SCRATCH3 read count to clear it */
static int s3_polls;

static __attribute__((unused)) void fw_post_base(unsigned int chan, uint64_t msg0, uint64_t msg1)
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

static __attribute__((unused)) uint64_t mmio_r64(uint64_t pa)
{
	return regs[ri(pa)].v;
}

static void mmio_w32(uint64_t pa, uint32_t v)
{
	int i = ri(pa);
	if (i >= 0) {
		regs[i].v = v;
		regs[i].w++;
	}
}

static void po_load16(uint64_t pa, uint32_t w[4])
{
	uint64_t m0 = 0, m1 = 0;
	unsigned int i;

	if (pa == POFFICE_RX) {
		if (rx_head < rx_tail) {
			m0 = rx_q[rx_head][0];
			m1 = rx_q[rx_head][1];
			rx_head++;
		}
	} else {
		for (i = 0; i < 3; i++)
			if (pa == POFFICE_BASE + po_cand[i] * PO_STRIDE) {
				if (base_rx_set[i]) {
					m0 = base_rx[i][0];
					m1 = base_rx[i][1];
					base_rx_set[i] = 0;
				}
				break;
			}
	}
	w[0] = (uint32_t)m0;
	w[1] = (uint32_t)(m0 >> 32);
	w[2] = (uint32_t)m1;
	w[3] = (uint32_t)(m1 >> 32);
}

static void po_store16(uint64_t pa, const uint32_t w[4])
{
	if (pa == POFFICE_TX)
		tx_log[tx_n++] = ((uint64_t)w[1] << 32) | w[0];
}

/* ---- channel-table builder (test_hs_chan.c's convention) ---- */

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

	ent(0, "IO", 0, 0, 4, RING0);
	ent(1, "IO_T2H", 1, 1, 2, RING0 + 0x400);
	ent(2, "SHAREDMALLOC", 1, 2, 8, RING0 + 0x800);
	for (i = 3; i < HS_CH_COUNT; i++) {
		char nm[8];
		snprintf(nm, sizeof(nm), "A%u", i);
		ent(i, nm, 2, 0, 1, RING0 + 0xc00 + (i - 3) * 0x80);
	}
}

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

static uint64_t blk64(unsigned int off)
{
	uint64_t v;
	memcpy(&v, hs_pool_mem + off, 8);
	return v;
}

static uint32_t blk32(unsigned int off)
{
	uint32_t v;
	memcpy(&v, hs_pool_mem + off, 4);
	return v;
}

static void reset(void)
{
	memset(regs, 0, sizeof(regs));
	nregs = 0;
	rx_head = rx_tail = tx_n = 0;
	memset(base_rx_set, 0, sizeof(base_rx_set));
	memset(&rtk, 0, sizeof(rtk));
	memset(hs_pool_mem, 0, sizeof(hs_pool_mem));
	memset(hs_ipc_mem, 0, sizeof(hs_ipc_mem));
	memset(hs_mal_mem, 0, sizeof(hs_mal_mem));
	mal_ring = 0;
	mal_slots = mal_bit = mal_cursor = 0;
	mal_buf_n = 0;
	mal_off = 0;
	memset(mal_buf_iova, 0, sizeof(mal_buf_iova));
	memset(mal_buf_size, 0, sizeof(mal_buf_size));
	memset(map_log, 0, sizeof(map_log));
	map_n = 0;
	map_fail_at = ~0u;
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
	outlen = 0;
	out[0] = 0;
}

/* The standard firmware script: SCRATCH negotiation succeeds, table
 * posted on the 3rd poll, SCRATCH3 cleared on the 2nd read. */
static void good_scratch(void)
{
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), 0x3fff);	/* ipc 0x4000, exactly one page */
	sreg(MBI_SCRATCH(3), 0x10001);	/* heap 0x10001 -> 0x14000 */
	sreg(MBI_SCRATCH(7), HS_READY);
	post_table_at = 3;
	table_iova = TABLE_IOVA;
	clear_s3_at = 2;
}

int main(void)
{
	uint64_t *mal_slot0;
	int rc;

	/* 1. happy path: negotiate, map four surfaces, write the init
	 * block, take the table, parse it, clear SCRATCH3, settle once. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	good_table();
	mal_slot0 = (uint64_t *)surf_ptr(1, RING0 + 0x800);
	mal_slot0[0] = 0;
	mal_slot0[1] = 0x4000;	/* MALLOC, one page */
	mal_slot0[2] = 0;
	sreg(MBI_IPI_PENDING, 0x5);
	rc = rung5_handshake();
	check(rc == 0, "happy: rung5 passes");
	check(gwrote(MBI_SCRATCH(0)) >= 1, "happy: pub low written");
	check(gwrote(MBI_SCRATCH(1)) >= 1, "happy: pub high written");
	check(regs[ri(MBI_SCRATCH(0))].v == (uint32_t)HS_POOL_IOVA ||
	      s0_polls > 0, "happy: pub iova staged");
	check(regs[ri(MBI_SCRATCH(7))].v == HS_READY,
	      "happy: wake then ready");
	check(hs_ipc_size == 0x4000, "happy: ipc sized");
	check(hs_heap_size == 0x14000, "happy: heap rounded up");
	check(map_n == 4, "happy: four surfaces mapped");
	check(map_log[0].iova == HS_POOL_IOVA &&
	      map_log[0].size == HS_POOL_SIZE, "happy: pool mapped");
	check(map_log[1].iova == HS_IPC_IOVA &&
	      map_log[1].size == 0x4000, "happy: ipc mapped at sized length");
	check(map_log[2].iova == HS_MAL_IOVA &&
	      map_log[2].size == HS_MAL_CARVE, "happy: mal carve mapped");
	check(map_log[3].iova == HS_HEAP_IOVA &&
	      map_log[3].size == 0x14000, "happy: heap mapped");
	check(flush_calls == DART_INSTANCES, "happy: per-inst flush");
	check(blk64(0x00) == FW_TEXT_IOVA, "happy: blk[0x00] fw text");
	check(blk64(0x08) == HS_IPC_IOVA, "happy: blk[0x08] ipc");
	check(blk64(0x10) == HS_CFG_SIZE, "happy: blk[0x10] cfg size");
	check(blk64(0x18) == 0x10000000ULL - HS_CFG_SIZE,
	      "happy: blk[0x18] remainder");
	check(blk64(0x20) == HS_HEAP_IOVA, "happy: blk[0x20] heap iova");
	check(blk64(0x28) == 0x10001, "happy: blk[0x28] raw heap ask");
	check(blk64(0x50) == 0x4000, "happy: blk[0x50] raw ipc ask");
	check(blk64(0x58) == HS_POOL_IOVA, "happy: blk[0x58] pool iova");
	check(blk64(0x60) == HS_POOL_SIZE, "happy: blk[0x60] pool size");
	check(blk32(0x68) == 0x40, "happy: blk[0x68] 0x40");
	check(blk32(0x6c + 0xc0) == 4, "happy: blk[0x12c] 4");
	check(logged("rung5: surfaces mapped"), "happy: mapped log");
	check(logged("rung5: table iova "), "happy: table logged");
	check(logged("rung5: s0 "), "happy: change log s0");
	check(logged("rung5: SCRATCH3 cleared"), "happy: s3 cleared log");
	check(name_eq(ch[2].name, "SHAREDMALLOC"), "happy: mal chan parsed");
	check(mal_ring != 0 && mal_slots == 8 && mal_bit == 2,
	      "happy: SHAREDMALLOC bound");
	check(mal_buf_n == 1 && mal_off == 0x4000 &&
	      mal_buf_iova[0] == HS_MAL_IOVA, "happy: MALLOC granted");
	check(logged("rung5: fw MALLOC size "), "happy: malloc log");
	check(gwrote(MBI_DOORBELL) >= 1, "happy: mal doorbell rang");
	check(gwrote(MBI_IPI_ACK) >= 1, "happy: ipi acked");
	check(logged("rung5: msgs during hs "), "happy: msgs log");

	/* 2. AP power never acknowledged: empty mailbox, deadline hits. */
	reset();
	rtk.ap_on = 0;
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: AP power ON never acknowledged"),
	      "ap_deadline: refuses");

	/* 3. AP power arrives during the wait: the mailbox keeps the
	 * handshake alive while polling. */
	reset();
	rtk.ap_on = 0;
	fw_post(((uint64_t)RTK_AP_PWR << RTK_TYPE_SHIFT) | RTK_PWR_ON, 0);
	good_scratch();
	good_table();
	clear_s3_at = 1;
	rc = rung5_handshake();
	check(rc == 0, "ap_late: gate opens on mailbox");
	check(rtk.ap_on == 1, "ap_late: ap_on latched");

	/* 4. SCRATCH7 not READY. */
	reset();
	rtk.ap_on = 1;
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), 0x3fff);
	sreg(MBI_SCRATCH(7), 0xdead);
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: SCRATCH7 not READY"),
	      "not_ready: refuses");

	/* 5. SCRATCH0 request at/over the limit. */
	reset();
	rtk.ap_on = 1;
	sreg(MBI_SCRATCH(0), HS_REQ_LIMIT);
	sreg(MBI_SCRATCH(1), 0x3fff);
	sreg(MBI_SCRATCH(7), HS_READY);
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: SCRATCH0 above limit"),
	      "req_limit: refuses");

	/* 6. ipc request above the carve. */
	reset();
	rtk.ap_on = 1;
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), HS_IPC_MAX);	/* -> 0x100001 -> 0x104000 */
	sreg(MBI_SCRATCH(7), HS_READY);
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: firmware request above the carve"),
	      "ipc_carve: refuses");

	/* 7. heap request above the carve. */
	reset();
	rtk.ap_on = 1;
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), 0x3fff);
	sreg(MBI_SCRATCH(3), HS_HEAP_CARVE + 1);
	sreg(MBI_SCRATCH(7), HS_READY);
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: firmware request above the carve"),
	      "heap_carve: refuses");

	/* 8. second surface map fails. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	map_fail_at = 1;
	rc = rung5_handshake();
	check(rc == -1 && map_n == 2, "map_fail: stops on mapping");

	/* 9. TLB flush fails. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	flush_rc = -1;
	rc = rung5_handshake();
	check(rc == -1 && flush_calls == 1, "flush_fail: propagates");

	/* 10. firmware never posts the table address. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	post_table_at = 0;
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: no table address in time"),
	      "table_deadline: refuses");

	/* 11. table parse fails (chan 0 empty name). */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	ent(0, "", 0, 0, 4, RING0);
	rc = rung5_handshake();
	check(rc == -1, "bad_table: parse failure propagates");

	/* 12. SCRATCH3 never clears. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	good_table();
	clear_s3_at = 0;
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: SCRATCH3 stuck at"),
	      "s3_stuck: refuses");

	/* 13. SHAREDMALLOC ask above the carve fails the settle. */
	reset();
	rtk.ap_on = 1;
	good_scratch();
	good_table();
	mal_slot0 = (uint64_t *)surf_ptr(1, RING0 + 0x800);
	mal_slot0[0] = 0;
	mal_slot0[1] = HS_MAL_CARVE + DART_PGSZ;	/* over the carve */
	mal_slot0[2] = 0;
	rc = rung5_handshake();
	check(rc == -1 && logged("rung5: SHAREDMALLOC answer failed"),
	      "mal_refuse: settle fails");

	/* 14. zero heap request: no heap map, blk[0x20] stays 0. */
	reset();
	rtk.ap_on = 1;
	sreg(MBI_SCRATCH(0), 0x10);
	sreg(MBI_SCRATCH(1), 0x3fff);
	sreg(MBI_SCRATCH(3), 0);
	sreg(MBI_SCRATCH(7), HS_READY);
	post_table_at = 3;
	table_iova = TABLE_IOVA;
	clear_s3_at = 2;
	good_table();
	rc = rung5_handshake();
	check(rc == 0, "no_heap: passes");
	check(hs_heap_size == 0 && map_n == 3, "no_heap: three surfaces");
	check(blk64(0x20) == 0, "no_heap: blk[0x20] zero");

	if (!fails)
		puts("PASS test_rung5_handshake");
	return fails ? 1 : 0;
}
