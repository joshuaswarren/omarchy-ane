#ifndef RUNG5_HANDSHAKE_H
#define RUNG5_HANDSHAKE_H

static int rung5_handshake(void)
{
	uint64_t deadline, table, pub;
	uint32_t w[8], s0, s1, s7;
	uint32_t last3[3] = { ~0u, ~0u, ~0u };
	uint8_t *blk;
	unsigned int i;
	int inst;

	/* The kernel handshakes only with AP power ON acknowledged —
	 * rung 4's drain may end before the ack arrives. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	while (!rtk.ap_on) {
		rtk_step();
		if (cntpct() > deadline) {
			puts_("rung5: AP power ON never acknowledged\n");
			return -1;
		}
		udelay(200);
	}

	for (i = 0; i < 8; i++) {
		w[i] = mmio_r32(MBI_SCRATCH(i));
		put_hex("rung5: scratch ", w[i]);
	}
	if (w[7] != HS_READY) {
		put_hex("rung5: SCRATCH7 not READY ", w[7]);
		return -1;
	}
	if (w[0] >= HS_REQ_LIMIT) {
		put_hex("rung5: SCRATCH0 above limit ", w[0]);
		return -1;
	}
	hs_ipc_size = (uint64_t)w[1] + 1;
	if (hs_ipc_size < DART_PGSZ)
		hs_ipc_size = DART_PGSZ;
	hs_ipc_size = (hs_ipc_size + DART_PGSZ - 1) & ~((uint64_t)DART_PGSZ - 1);
	hs_heap_size = w[3] ? ((w[3] + DART_PGSZ - 1) & ~((uint64_t)DART_PGSZ - 1)) : 0;
	put_hex("rung5: fw wants ipc ", hs_ipc_size);
	put_hex("rung5: fw wants heap ", hs_heap_size);
	if (hs_ipc_size > HS_IPC_MAX || hs_heap_size > HS_HEAP_CARVE) {
		puts_("rung5: firmware request above the carve\n");
		return -1;
	}

	if (dart_map_range(HS_POOL_IOVA, (uint64_t)hs_pool_mem, HS_POOL_SIZE) ||
	    dart_map_range(HS_IPC_IOVA, (uint64_t)hs_ipc_mem, hs_ipc_size) ||
	    dart_map_range(HS_MAL_IOVA, (uint64_t)hs_mal_mem, HS_MAL_CARVE) ||
	    (hs_heap_size && dart_map_range(HS_HEAP_IOVA, (uint64_t)hs_heap_mem, hs_heap_size)))
		return -1;
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids))
			return -1;
	puts_("rung5: surfaces mapped\n");

	/* The init block, ane_h18_handshake's field map — everything not
	 * listed stays zero. */
	blk = hs_pool_mem;
	for (i = 0; i < HS_BLOCK_SIZE; i++)
		blk[i] = 0;
	hs_put(blk, 0x00, 8, FW_TEXT_IOVA);
	hs_put(blk, 0x08, 8, HS_IPC_IOVA);
	hs_put(blk, 0x10, 8, HS_CFG_SIZE);
	hs_put(blk, 0x18, 8, 0x10000000ULL - HS_CFG_SIZE);
	hs_put(blk, 0x20, 8, hs_heap_size ? HS_HEAP_IOVA : 0);
	hs_put(blk, 0x28, 8, w[3]);
	hs_put(blk, 0x50, 8, (uint64_t)w[1] + 1);
	hs_put(blk, 0x58, 8, HS_POOL_IOVA);
	hs_put(blk, 0x60, 8, HS_POOL_SIZE);
	hs_put(blk, 0x68, 4, 0x40);
	hs_put(blk, 0x6c + 0xc0, 4, 4);
	dc_clean(blk, HS_BLOCK_SIZE);
	pub = HS_POOL_IOVA;
	put_hex("rung5: init block at iova ", pub);
	mmio_w32(MBI_SCRATCH(0), (uint32_t)pub);
	mmio_w32(MBI_SCRATCH(1), (uint32_t)(pub >> 32));
	mmio_w32(MBI_SCRATCH(7), HS_WAKE);

	/* Wait for the firmware's table address; the kernel keeps
	 * answering RTKit management through this window, so do we. */
	table = 0;
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	for (;;) {
		s0 = mmio_r32(MBI_SCRATCH(0));
		s1 = mmio_r32(MBI_SCRATCH(1));
		s7 = mmio_r32(MBI_SCRATCH(7));
		if (s0 != last3[0] || s1 != last3[1] || s7 != last3[2]) {
			put_hex("rung5: s0 ", s0);
			put_hex("rung5: s1 ", s1);
			put_hex("rung5: s7 ", s7);
			last3[0] = s0;
			last3[1] = s1;
			last3[2] = s7;
		}
		rtk_step();
		table = ((uint64_t)s1 << 32) | s0;
		if (table != pub && s7 == HS_READY)
			break;
		if (cntpct() > deadline) {
			puts_("rung5: no table address in time\n");
			return -1;
		}
		udelay(1000);
	}
	put_hex("rung5: table iova ", table);

	if (rung5_table_parse(table))
		return -1;
	mmio_w32(MBI_SCRATCH(3), HS_READY);
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	for (;;) {
		s7 = mmio_r32(MBI_SCRATCH(3));
		if (!s7)
			break;
		rtk_step();
		if (cntpct() > deadline) {
			put_hex("rung5: SCRATCH3 stuck at ", s7);
			return -1;
		}
		udelay(1000);
	}
	puts_("rung5: SCRATCH3 cleared — channels live\n");

	/* The settle: let the firmware run while answering what it asks
	 * for — RTKit management, the SHAREDMALLOC ring, and an IPI
	 * ack the way the kernel's chan_poll does. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_SETTLE_MS;
	for (;;) {
		uint32_t pend;
		if (cntpct() > deadline)
			break;
		rtk_step();
		pend = mmio_r32(MBI_IPI_PENDING);
		if (pend)
			mmio_w32(MBI_IPI_ACK, pend);
		if (mal_poll() < 0) {
			puts_("rung5: SHAREDMALLOC answer failed\n");
			return -1;
		}
		udelay(1000);
	}
	put_hex("rung5: mal bufs granted ", mal_buf_n);
	put_hex("rung5: mal carve used ", mal_off);
	put_hex("rung5: msgs during hs ", rtk.sent);
	put_hex("rung5: cpu_status ", mmio_r32(ASC_CPU_STATUS));
	return 0;
}

#endif
