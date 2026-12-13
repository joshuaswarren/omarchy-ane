/* Host harness for rung4_rtkit.h's RTKit bring-up (shared verbatim
 * with payload.c). The scripted mailbox reuses test_rtk_step.c's
 * seam: rx_q firmware->payload messages, tx_log payload->firmware
 * sends, po_load16 pops, POFFICE_STATUS from queue depth. A generic
 * register file adds the ASC block (CPU_STATUS/CONTROL, RVBAR via
 * r64), and a dart_flush_sids stub records the TLB flushes.
 *
 * Build: cc -O0 -Wall -Wextra -o test_rung4_rtkit test_rung4_rtkit.c */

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
static uint64_t cntpct(void);
static uint64_t cntfreq(void);
static void udelay(uint64_t us);
static int dart_flush_sids(uint64_t base, int sids);

#include "regs.h"

static char out[131072];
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

/* ~20ms per read: the 2000ms hello window and the 300ms grace window
 * both expire after a bounded number of polls. */
static uint64_t cntfreq(void) { return 24000000ULL; }
static uint64_t cntpct(void) { return now_ticks += 500000; }
static void udelay(uint64_t us) { now_ticks += us * 24 / 1000; }
static void dc_clean(void *p, uint64_t len) { (void)p; (void)len; }
static void dc_inval(void *p, uint64_t len) { (void)p; (void)len; }

/* ---- generic register file (ASC block) ---- */

#define RMAX 512
static struct { uint64_t pa; uint32_t v; unsigned int w; } regs[RMAX];
static unsigned int nregs;
static uint64_t rvbar_val;
static int rx_stuck;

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

static uint64_t mmio_r64(uint64_t pa)
{
	if (pa == ASC_RVBAR)
		return rvbar_val;
	return regs[ri(pa)].v;
}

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

#include "dart_tunables.h"
#include "dart_tables.h"
#include "reg_step.h"
#include "rtk_step.h"
#include "rung4_rtkit.h"

static void fw_post_base(unsigned int chan, uint64_t msg0, uint64_t msg1)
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
		return (rx_stuck ? 1 : ((rx_tail - rx_head) & POFFICE_ST_RX_MASK)) |
		       ((tx_free << POFFICE_ST_TX_SHIFT) & POFFICE_ST_TX_MASK);
	for (i = 0; i < 3; i++)
		if (pa == POFFICE_BASE + po_cand[i] * PO_STRIDE + 0x20)
			return base_rx_set[i] ? 1 : 0;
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

static uint64_t m0(unsigned int type, uint64_t low)
{
	return ((uint64_t)type << RTK_TYPE_SHIFT) | low;
}

static void reset(void)
{
	memset(&rtk, 0, sizeof(rtk));
	rx_head = rx_tail = tx_n = 0;
	tx_free = 4;
	outlen = 0;
	out[0] = 0;
	nregs = 0;
	now_ticks = 0;
	rvbar_val = RVBAR_EXPECT;
	rx_stuck = 0;
	flush_rc = 0;
	flush_calls = 0;
	memset(base_rx_set, 0, sizeof(base_rx_set));
	memset(dart_l3, 0, sizeof(dart_l3));
	memset(dart_l2, 0, sizeof(dart_l2));
	memset(dart_l1, 0, sizeof(dart_l1));
	dart_ntab = 3;
	dart_sids = 16;
}

int main(void)
{
	uint64_t leaf;

	/* ---- happy path: staged firmware, cold core, full exchange ---- */
	reset();
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST | (1ULL << 33) | 1), 0);
	check(rung4_rtkit() == 0, "staged+exchange rung4 green");
	check(logged("rung4: firmware segments mapped"), "segments mapped");
	check(logged("rung4: CPU_CONTROL <- RUN"), "RUN write logged");
	check(gwrote(ASC_CPU_CONTROL) == 1 &&
	      (greg(ASC_CPU_CONTROL) & CPU_RUN), "RUN bit written");
	check(flush_calls == DART_INSTANCES, "tlb flush per instance");
	leaf = dart_walk(FW_TEXT_IOVA, 3);
	check((leaf & DART_PTE_VALID) &&
	      (leaf & DART_PTE_PADDR(~0ULL)) == DART_PTE_PADDR(FW_TEXT_PA),
	      "fw text leaf resolves");
	leaf = dart_walk(FW_DATA_IOVA + FW_DATA_SIZE - DART_PGSZ, 3);
	check((leaf & DART_PTE_VALID) &&
	      (leaf & DART_PTE_PADDR(~0ULL)) ==
	      DART_PTE_PADDR(FW_DATA_PA + FW_DATA_SIZE - DART_PGSZ),
	      "fw data tail leaf resolves");
	check(rtk.hello && rtk.epmap_last, "hello+epmap latched");
	check(rtk.sent >= 2, "answers sent");
	check(logged("rung4: msgs seen "), "msg count logged");

	/* ---- RVBAR mismatch: refuse before RUN or any mapping ---- */
	reset();
	rvbar_val = 0xdeadbeefULL;
	check(rung4_rtkit() == -1, "rvbar mismatch refuses");
	check(logged("not the preload IOVA"), "staging message");
	check(gwrote(ASC_CPU_CONTROL) == 0, "RUN never written");
	check(flush_calls == 0, "no flush on refuse");
	check(!(dart_walk(FW_TEXT_IOVA, 3) & DART_PTE_VALID), "nothing mapped");

	/* ---- TLB flush failure propagates ---- */
	reset();
	flush_rc = -1;
	check(rung4_rtkit() == -1, "flush fail refuses");
	check(logged("tlb flush fail inst 0x"), "flush fail logged");
	check(gwrote(ASC_CPU_CONTROL) == 0, "RUN never written on flush fail");

	/* ---- core already running: RUN write skipped ---- */
	reset();
	sreg(ASC_CPU_STATUS, CPU_ST_RUNNING);
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST), 0);
	check(rung4_rtkit() == 0, "running core still completes");
	check(logged("core already running"), "skip logged");
	check(gwrote(ASC_CPU_CONTROL) == 0, "RUN write skipped");

	/* ---- mailbox never empties, hello never lands: deadline ---- */
	reset();
	rx_stuck = 1;
	check(rung4_rtkit() == -1, "never-empty mailbox times out");
	check(logged("TIMEOUT cpu_status"), "timeout status logged");
	check(logged("TIMEOUT po_status"), "timeout po logged");
	check(logged("rung4: hello 0x0000000000000000"), "hello=0 logged");

	/* ---- base-channel pop counts into msgs ---- */
	reset();
	fw_post_base(24, 0xfeedfaceULL, 0x1);
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST), 0);
	check(rung4_rtkit() == 0, "base-channel leg green");
	check(logged("rung4: base ch24"), "base channel logged");
	check(logged("rung4: msgs seen 0x0000000000000003"), "base pop counted");

	/* ---- grace drain still answers stragglers ---- */
	reset();
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST | (1ULL << (RTK_APP_EP % 32)) |
		 (1ULL << 32)), 0);
	fw_post(m0(RTK_IOP_PWR_ACK, RTK_PWR_ON), 0);
	fw_post(m0(RTK_AP_PWR, RTK_PWR_ON), 0);
	check(rung4_rtkit() == 0, "straggler leg green");
	check(rtk.ap_on == 1, "ap power ack landed in grace");
	check(logged("rung4: ap power on 0x0000000000000001"), "ap_on logged");

	if (fails) {
		printf("%d FAILURES\n", fails);
		return 1;
	}
	printf("PASS test_rung4_rtkit\n");
	return 0;
}
