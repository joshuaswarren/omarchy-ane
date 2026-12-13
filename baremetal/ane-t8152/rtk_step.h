/* The RTKit management exchange: the paired-store mailbox protocol,
 * the HELLO version-range answer, EPMAP endpoint-bitmap accumulation
 * (LAST triggers the system-endpoint STARTEPs), the IOP_PWR_ACK ->
 * AP_PWR -> app-endpoint start handshake, the IOP_IDLE note, the
 * POFFICE_MAXSEND cap and the TX-never-free refusal. Shared verbatim
 * by payload.c (rungs 4-6 answer the firmware through fw_service)
 * and test_rtk_step.c (host proof: a scripted firmware on a fake
 * register file). po_load16/po_store16 stay with the MMIO helpers;
 * RTK_* and the mailbox addresses live in regs.h. */

/* Store one management message (endpoint 0) in TX as one paired store,
 * waiting briefly for a free slot; the firmware drains TX as it runs. */
static int rtk_tx(uint64_t msg0)
{
	uint32_t w[4] = { (uint32_t)msg0, (uint32_t)(msg0 >> 32), 0, 0 };
	uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_BOOT_WAIT_MS;

	while (!(mmio_r32(POFFICE_STATUS) & POFFICE_ST_TX_MASK))
		if (cntpct() > deadline) {
			put_hex("rung4: TX never freed, status ", mmio_r32(POFFICE_STATUS));
			return -1;
		}
	po_store16(POFFICE_TX, w);
	put_hex("rung4: tx ", msg0);
	return 0;
}

static struct {
	uint32_t eps[8];		/* announced endpoint bitmap */
	unsigned int sent;
	int hello, epmap_last, ap_sent, ap_on, app_started;
} rtk;

static int rtk_send(uint64_t msg0)
{
	if (rtk.sent >= POFFICE_MAXSEND) {
		put_hex("rung4: send cap reached, not sending ", msg0);
		return -1;
	}
	if (rtk_tx(msg0))
		return -1;
	rtk.sent++;
	return 0;
}

/* The kernel's other candidates: base-bank channels 12, 24 and 25 are
 * popped for logging each poll (ane_h18_po_pop on po_chan 0..2); only
 * the alias channel carries the answered exchange. If HELLO ever
 * arrives on a base channel the log names it — the failure readout
 * then says where the channel really is. */
#define POFFICE_BASE	0x316000000ULL
#define PO_STRIDE	0x80
static const unsigned int po_cand[3] = { 12, 24, 25 };

static int po_pop_log(unsigned int chan)
{
	uint64_t ap = POFFICE_BASE + chan * PO_STRIDE;
	uint32_t w[4] = { 0 };
	uint64_t msg0, msg1;

	if (!(mmio_r32(ap + 0x20) & POFFICE_ST_RX_MASK))
		return 0;
	po_load16(ap + 0x00, w);
	msg0 = ((uint64_t)w[1] << 32) | w[0];
	msg1 = ((uint64_t)w[3] << 32) | w[2];
	puts_("rung4: base ch"); put_u64(chan);
	put_hex(" msg0 ", msg0);
	put_hex(" msg1 ", msg1);
	return 1;
}

/* One management exchange: pop one RX message and answer it the way
 * ane_h18_rtkit_step does with rtkit_start=1. Returns 1 when a message
 * was read. */
static int rtk_step(void)
{
	uint32_t w[4] = { 0 };
	uint64_t msg0, msg1, reply;
	unsigned int type;

	if (!(mmio_r32(POFFICE_STATUS) & POFFICE_ST_RX_MASK))
		return 0;
	po_load16(POFFICE_RX, w);
	put_hex("rung4: rx w0 ", w[0]);
	put_hex("rung4: rx w1 ", w[1]);
	put_hex("rung4: rx w2 ", w[2]);
	put_hex("rung4: rx w3 ", w[3]);
	msg0 = ((uint64_t)w[1] << 32) | w[0];
	msg1 = ((uint64_t)w[3] << 32) | w[2];
	type = (unsigned int)(msg0 >> RTK_TYPE_SHIFT) & 0xff;
	put_hex("rung4: type ", type);
	put_hex("rung4: ep ", msg1 & 0xff);
	if (msg1 & 0xff)
		return 1;	/* another endpoint: logged, never answered */

	if (type == RTK_HELLO) {
		unsigned int minv = msg0 & 0xffff, maxv = (msg0 >> 16) & 0xffff;
		if (minv > RTK_VERSION || maxv < RTK_VERSION) {
			put_hex("rung4: fw versions out of range ", msg0);
			return 1;
		}
		reply = ((uint64_t)RTK_HELLO_REPLY << RTK_TYPE_SHIFT) |
			((uint64_t)RTK_VERSION << 16) | RTK_VERSION;
		if (!rtk_send(reply))
			rtk.hello = 1;
	} else if (type == RTK_EPMAP) {
		unsigned int base = RTK_EPMAP_BASE(msg0), i;
		int last = !!(msg0 & RTK_EPMAP_LAST);
		for (i = 0; i < 32; i++)
			if (msg0 & (1ULL << i)) {
				unsigned int ep = base * 32 + i;
				put_hex("rung4: endpoint ", ep);
				if (ep < sizeof(rtk.eps) * 8)
					rtk.eps[ep / 32] |= 1U << (ep % 32);
			}
		reply = ((uint64_t)RTK_EPMAP << RTK_TYPE_SHIFT) |
			(msg0 & (7ULL << 32)) | (last ? RTK_EPMAP_LAST : 1ULL);
		if (rtk_send(reply))
			return 1;
		if (last) {
			rtk.epmap_last = 1;
			for (i = 0; i < sizeof(rtk.eps) * 8; i++)
				if ((rtk.eps[i / 32] & (1U << (i % 32))) && rtk_system_ep(i))
					if (rtk_send(RTK_STARTEP_MSG(i)))
						break;
		}
	} else if (type == RTK_IOP_PWR_ACK) {
		put_hex("rung4: iop power ack ", msg0 & 0xffff);
		if (!rtk.ap_sent && (msg0 & 0xff) == RTK_PWR_ON &&
		    !rtk_send(((uint64_t)RTK_AP_PWR << RTK_TYPE_SHIFT) | RTK_PWR_ON))
			rtk.ap_sent = 1;
	} else if (type == RTK_AP_PWR) {
		put_hex("rung4: ap power ack ", msg0 & 0xffff);
		if ((msg0 & 0xff) == RTK_PWR_ON && !rtk.app_started) {
			unsigned int i;
			rtk.ap_on = 1;
			rtk.app_started = 1;
			for (i = RTK_APP_EP; i < sizeof(rtk.eps) * 8; i++)
				if (rtk.eps[i / 32] & (1U << (i % 32)))
					if (rtk_send(RTK_STARTEP_MSG(i)))
						break;
		}
	} else if (type == RTK_IOP_IDLE) {
		puts_("rung4: firmware reports iop idle\n");
	}
	return 1;
}
