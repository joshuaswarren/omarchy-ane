/* Host harness for the RTKit mailbox step (rtk_step.h, shared verbatim
 * with payload.c). A fake register file feeds mmio_r32's status reads
 * and po_load16's RX pops; po_store16's TX pushes land in a capture
 * list the asserts decode. A scripted firmware drives the whole
 * ane_h18_rtkit_step exchange: HELLO version range, EPMAP bitmap
 * accumulation with system-endpoint STARTEPs on LAST, the
 * IOP_PWR_ACK -> AP_PWR -> app-endpoint start handshake, IOP_IDLE,
 * the nonzero-endpoint drop, the POFFICE_MAXSEND cap and the
 * TX-never-free refusal.
 *
 * Build: cc -O0 -Wall -Wextra -o test_rtk_step test_rtk_step.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "regs.h"

/* The seam payload.c owns: declared here so rtk_step.h's calls
 * resolve, defined after the include where its po_cand/POFFICE_BASE/
 * PO_STRIDE names are visible. */
static uint64_t cntpct(void);
static uint64_t cntfreq(void);
static uint32_t mmio_r32(uint64_t pa);
static void po_load16(uint64_t pa, uint32_t w[4]);
static void po_store16(uint64_t pa, const uint32_t w[4]);
static void puts_(const char *s);
static void put_u64(uint64_t v);
static void put_hex(const char *tag, uint64_t v);

#include "rtk_step.h"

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

/* The fake counter: each read advances ~20ms so the TX-wait deadline
 * (RTK_BOOT_WAIT_MS = 300ms) expires after a bounded number of polls. */
static uint64_t cntfreq(void) { return 24000000ULL; }
static uint64_t cntpct(void) { return now_ticks += 500000; }

/* The scripted mailbox: rx_q holds firmware->payload messages the
 * harness queues before stepping; tx_log captures payload->firmware
 * sends. tx_free=0 makes every send hit the never-freed refusal. */
static uint64_t rx_q[64][2];	/* [msg0, msg1] */
static unsigned int rx_head, rx_tail;
static uint64_t base_rx[3][2];	/* one scripted message per base channel */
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
		return ((rx_tail - rx_head) & POFFICE_ST_RX_MASK) |
		       ((tx_free << POFFICE_ST_TX_SHIFT) & POFFICE_ST_TX_MASK);
	for (i = 0; i < 3; i++)
		if (pa == POFFICE_BASE + po_cand[i] * PO_STRIDE + 0x20)
			return base_rx_set[i] ? 1 : 0;
	return 0;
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

static void reset(void)
{
	memset(&rtk, 0, sizeof(rtk));
	rx_head = rx_tail = tx_n = 0;
	tx_free = 4;
	outlen = 0;
	out[0] = 0;
	memset(base_rx_set, 0, sizeof(base_rx_set));
}

static uint64_t m0(unsigned int type, uint64_t low)
{
	return ((uint64_t)type << RTK_TYPE_SHIFT) | low;
}

static unsigned int sent_type(unsigned int i)
{
	return (unsigned int)(tx_log[i] >> RTK_TYPE_SHIFT) & 0xff;
}

int main(void)
{
	uint64_t reply;
	unsigned int i;

	/* Empty mailbox: nothing to do. */
	reset();
	check(rtk_step() == 0, "empty rx returns 0");

	/* HELLO in range (12..12 covers RTK_VERSION): the v12 answer
	 * goes out and the flag latches. */
	reset();
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	check(rtk_step() == 1, "hello in range returns 1");
	check(tx_n == 1, "hello answered once");
	reply = ((uint64_t)RTK_HELLO_REPLY << RTK_TYPE_SHIFT) |
		((uint64_t)RTK_VERSION << 16) | RTK_VERSION;
	check(tx_log[0] == reply, "hello reply carries v12 both fields");
	check(rtk.hello == 1, "hello flag latched");

	/* HELLO out of range: logged, never answered. */
	reset();
	fw_post(m0(RTK_HELLO, 20 | (21 << 16)), 0);
	check(rtk_step() == 1, "hello oor returns 1");
	check(tx_n == 0, "hello oor never answered");
	check(rtk.hello == 0, "hello flag stays clear oor");
	check(logged("versions out of range"), "oor logged");

	/* Nonzero endpoint: logged, dropped, never answered. */
	reset();
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0x37);
	check(rtk_step() == 1, "nonzero ep returns 1");
	check(tx_n == 0, "nonzero ep never answered");
	check(rtk.hello == 0, "no hello latch on other ep");

	/* EPMAP non-LAST: bitmap accumulates, echo reply carries the
	 * base field and the not-last flag, no STARTEPs yet. */
	reset();
	fw_post(m0(RTK_EPMAP, (1ULL << 32) | (1U << 0) | (1U << 1)), 0);
	check(rtk_step() == 1, "epmap returns 1");
	check(tx_n == 1, "epmap echoed once");
	check(sent_type(0) == RTK_EPMAP, "epmap echo type");
	check((tx_log[0] & (7ULL << 32)) == (1ULL << 32),
	      "epmap echo carries base");
	check(!(tx_log[0] & RTK_EPMAP_LAST), "non-last echo flag clear");
	check(rtk.eps[1] == 0x3, "epmap bitmap accumulated bank 1");
	check(rtk.epmap_last == 0, "no last yet");

	/* EPMAP LAST on bank 0 with all six system endpoints plus a
	 * non-system endpoint (5) and app endpoints in bank 1: the
	 * LAST echo goes out, then STARTEP for each system endpoint
	 * in ascending order — ep 5 skipped, app eps not started
	 * (AP_PWR hasn't arrived). */
	reset();
	fw_post(m0(RTK_EPMAP, (1ULL << 32) | (1U << 0) | (1U << 1)), 0);
	rtk_step();			/* bank 1: eps 32,33 */
	check(tx_n == 1 && sent_type(0) == RTK_EPMAP, "bank1 echo");
	fw_post(m0(RTK_EPMAP, RTK_EPMAP_LAST |
		(1U << 1) | (1U << 2) | (1U << 3) | (1U << 4) |
		(1U << 5) | (1U << 8) | (1U << 10)), 0);
	check(rtk_step() == 1, "epmap last returns 1");
	check(rtk.epmap_last == 1, "epmap_last latched");
	check(tx_n == 8, "last echo + 6 system starteps");
	check(sent_type(1) == RTK_EPMAP, "last echo is epmap");
	check((tx_log[1] & RTK_EPMAP_LAST) != 0, "last echo flag set");
	{
		static const unsigned int sysep[6] = { 1, 2, 3, 4, 8, 0xa };
		for (i = 0; i < 6; i++)
			check(tx_log[2 + i] == RTK_STARTEP_MSG(sysep[i]),
			      "startep in ascending system order");
	}

	/* IOP_PWR_ACK(ON): AP_PWR goes out once; a second ack does
	 * not resend. */
	reset();
	fw_post(m0(RTK_IOP_PWR_ACK, RTK_PWR_ON), 0);
	check(rtk_step() == 1, "pwr ack returns 1");
	check(tx_n == 1 && sent_type(0) == RTK_AP_PWR, "ap_pwr sent");
	check((tx_log[0] & 0xff) == RTK_PWR_ON, "ap_pwr carries ON");
	check(rtk.ap_sent == 1, "ap_sent latched");
	fw_post(m0(RTK_IOP_PWR_ACK, RTK_PWR_ON), 0);
	rtk_step();
	check(tx_n == 1, "second ack does not resend ap_pwr");

	/* AP_PWR(ON): app endpoints from the bitmap start once, in
	 * order; system endpoints are not re-started here. */
	reset();
	fw_post(m0(RTK_EPMAP, (1ULL << 32) | (1U << 0) | (1U << 2)), 0);
	rtk_step();			/* bank 1: eps 32 and 34 */
	check(tx_n == 1, "bank1 echo only");
	fw_post(m0(RTK_AP_PWR, RTK_PWR_ON), 0);
	check(rtk_step() == 1, "ap_pwr returns 1");
	check(rtk.ap_on == 1 && rtk.app_started == 1, "app start latched");
	check(tx_n == 3, "ap_pwr starts 2 app eps");
	check(tx_log[1] == RTK_STARTEP_MSG(0x20), "app ep 32 started");
	check(tx_log[2] == RTK_STARTEP_MSG(0x22), "app ep 34 started");
	fw_post(m0(RTK_AP_PWR, RTK_PWR_ON), 0);
	rtk_step();
	check(tx_n == 3, "ap_pwr not repeated");

	/* IOP_IDLE: noted, returns 1, sends nothing. */
	reset();
	fw_post(m0(RTK_IOP_IDLE, 0), 0);
	check(rtk_step() == 1, "idle returns 1");
	check(tx_n == 0, "idle sends nothing");
	check(logged("iop idle"), "idle noted");

	/* Unknown type: consumed, no answer. */
	reset();
	fw_post(m0(0x77, 0xdead), 0);
	check(rtk_step() == 1, "unknown type consumed");
	check(tx_n == 0, "unknown type unanswered");

	/* Send cap: past POFFICE_MAXSEND the send refuses and the
	 * hello flag never latches. */
	reset();
	rtk.sent = POFFICE_MAXSEND;
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	check(rtk_step() == 1, "capped step still consumes");
	check(tx_n == 0, "cap refuses the send");
	check(rtk.hello == 0, "hello flag stays clear on cap");
	check(logged("send cap reached"), "cap logged");

	/* TX never free: the deadline expires, the refusal logs and
	 * returns without the send. */
	reset();
	tx_free = 0;
	fw_post(m0(RTK_HELLO, 12 | (12 << 16)), 0);
	check(rtk_step() == 1, "stuck tx still consumes rx");
	check(tx_n == 0, "stuck tx never posts");
	check(rtk.hello == 0, "hello flag stays clear on stuck tx");
	check(logged("TX never freed"), "stuck tx logged");

	/* Base channels: a message on chan 24 is popped and logged,
	 * a quiet channel reports nothing. */
	reset();
	fw_post_base(24, 0xfeedfacecafef00dULL, 0x1122334455667788ULL);
	check(po_pop_log(24) == 1, "base ch 24 popped");
	check(logged("base ch") && logged("msg0 0xfeedfacecafef00d"),
	      "base ch logged msg0");
	check(po_pop_log(12) == 0, "quiet base ch returns 0");

	if (fails == 0)
		printf("PASS test_rtk_step\n");
	return fails != 0;
}
