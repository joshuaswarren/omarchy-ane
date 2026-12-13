/* The rung-6 IO and IO_T2H ring step: both rings are plain memory,
 * the only hardware touches are the doorbell write and the cache
 * ops. Shared by payload.c (rung 6's program-command exchange the
 * way ane_h18_cmd_body and ane_h18_prog_t2h do it) and
 * test_io_rings.c (host proof of the ring hand-back, the event
 * cookie match, the command-block encoding and the reply/refusal
 * contract). The surface lookups and mal bookkeeping live in
 * surf_tables.h. */

static int fw_service(void);	/* defined below in payload.c; the host harness stubs it */

static uint16_t le16(const void *p)
{
	const uint8_t *b = p;
	return b[0] | (b[1] << 8);
}

/* The command and event rings from the channel table. */
static struct hs_ring *io_ring, *t2h_ring;
static unsigned int io_cursor, t2h_cursor;
static int t2h_fin;

/* Give every firmware-posted IO_T2H slot back and flag the finish
 * event of our cookie (ane_h18_prog_t2h: header = event iova, len at
 * +1; the event is 0x28 bytes with the cookie at +8 and state at
 * +0x1c, state 1 = the procedure finished). */
static void t2h_drain(void)
{
	unsigned int n = 0;

	if (!t2h_ring)
		return;
	while (n < t2h_ring->slots) {
		uint64_t *slot = t2h_ring->base + (uint64_t)t2h_cursor * 8;
		uint64_t hdr, len, cookie;
		const uint8_t *ev;

		dc_inval(slot, HS_CH_SLOT);
		hdr = slot[0];
		if ((hdr & 1) || !hdr)
			break;
		len = slot[1];
		ev = len >= 0x20 && len <= 0x1000 ? fw_ptr(hdr, len) : 0;
		if (ev) {
			dc_inval((void *)ev, len);
			cookie = le64(ev + 8);
			if (cookie == PROG_COOKIE && le32(ev + 0x1c) == 1)
				t2h_fin = 1;
		} else {
			put_hex("rung6: t2h event iova unreadable ", hdr);
		}
		slot[0] = hdr | 1;
		dc_clean(slot, HS_CH_SLOT);
		mmio_w32(MBI_DOORBELL, 1U << t2h_ring->bit);
		t2h_cursor = (t2h_cursor + 1) % t2h_ring->slots;
		n++;
	}
}

/* One command on the IO ring, ane_h18_cmd_body: the block in the pool
 * surface, slot header = its iova, doorbell BIT(bit), then wait for
 * the firmware to hand the slot back (header | 1) with a zero
 * acknowledgement at +6 and the command id still at +4. The wait keeps
 * answering the firmware; every wait is deadline-bounded. */
static int pg_cmd_body(unsigned int op, uint64_t len, const uint8_t *body, uint64_t body_len)
{
	uint64_t *slot = io_ring->base + (uint64_t)io_cursor * 8;
	uint8_t *cmd = hs_pool_mem + HS_CMD_OFF;
	uint64_t dma = HS_POOL_IOVA + HS_CMD_OFF, deadline, hdr, i;

	if (len > HS_CMD_BLOCK || body_len > len || (body_len && len - body_len < 8)) {
		put_hex("rung6: cmd len does not fit ", len);
		return -1;
	}
	dc_inval(slot, HS_CH_SLOT);
	if (!(slot[0] & 1)) {
		put_hex("rung6: IO slot not host owned at cursor ", io_cursor);
		return -1;
	}
	for (i = 0; i < HS_CMD_BLOCK; i++)
		cmd[i] = 0;
	cmd[4] = op;
	cmd[5] = op >> 8;
	if (body_len)
		for (i = 0; i < body_len; i++)
			cmd[len - body_len + i] = body[i];
	dc_clean(cmd, HS_CMD_BLOCK);
	slot[1] = len;
	slot[2] = len;
	dc_clean(slot, HS_CH_SLOT);
	slot[0] = dma;
	dc_clean(slot, HS_CH_SLOT);
	put_hex("rung6: cmd ", op);
	mmio_w32(MBI_DOORBELL, 1U << io_ring->bit);
	deadline = cntpct() + (cntfreq() / 1000 + 1) * PG_CMD_WAIT_MS;
	for (;;) {
		if (fw_service() < 0) {
			puts_("rung6: SHAREDMALLOC answer failed in cmd wait\n");
			return -1;
		}
		t2h_drain();
		dc_inval(slot, HS_CH_SLOT);
		hdr = slot[0];
		if (hdr & 1) {
			dc_inval(cmd, HS_CMD_BLOCK);
			io_cursor = (io_cursor + 1) % io_ring->slots;
			if (hdr != (dma | 1) || slot[1] != len || slot[2] != 0 ||
			    le16(cmd + 4) != op) {
				put_hex("rung6: reply is not this command, hdr ", hdr);
				return -1;
			}
			if (le16(cmd + 6)) {
				put_hex("rung6: fw refused cmd, ack ", le16(cmd + 6));
				return -2;
			}
			return 0;
		}
		if (cntpct() > deadline) {
			put_hex("rung6: no answer to cmd ", op);
			return -3;
		}
		udelay(500);
	}
}

/* settle the way ane_h18_prog_settle does after a command: keep
 * answering the firmware for ms milliseconds. */
static int pg_settle(unsigned int ms)
{
	uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * ms;

	while (cntpct() < deadline) {
		if (fw_service() < 0) {
			puts_("rung6: SHAREDMALLOC answer failed in settle\n");
			return -1;
		}
		t2h_drain();
		udelay(1000);
	}
	return 0;
}
