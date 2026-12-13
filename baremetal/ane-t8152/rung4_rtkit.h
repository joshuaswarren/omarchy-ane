/* Rung 4: RTKit bring-up — the IORVBAR staging gate (fail before RUN),
 * FW_TEXT/FW_DATA segment mapping through dart_map_one, the
 * per-instance TLB flush, the CPU_ST_RUNNING-gated RUN write, the
 * deadline-bounded hello/epmap exchange over rtk_step, and the
 * boot-wait grace drain. Shared verbatim by payload.c and
 * test_rung4_rtkit.c; regs.h, dart_tables.h, reg_step.h (dart_pa)
 * and rtk_step.h precede this include; mmio/cntpct/cntfreq/udelay/
 * dc_clean and dart_flush_sids are supplied by both sides. */

static int rung4_rtkit(void)
{
	uint64_t deadline, off;
	uint32_t st;
	unsigned int msgs = 0, inst;

	/* iBoot stages the ANE firmware at its preload IOVAs and leaves
	 * IORVBAR pointing at TEXT|valid (the ane_h18 soc row's
	 * rvbar_expect). If that staging is absent the coprocessor has
	 * nowhere to run — this is the doc's rung-5 kill case, so fail
	 * before writing RUN. */
	st = mmio_r32(ASC_CPU_STATUS);
	put_hex("rung4: CPU_STATUS ", st);
	put_hex("rung4: IORVBAR    ", mmio_r64(ASC_RVBAR));
	if (mmio_r64(ASC_RVBAR) != RVBAR_EXPECT) {
		puts_("rung4: IORVBAR is not the preload IOVA — firmware staging (rung 5) needed first\n");
		return -1;
	}
	/* Rung 3's tables replaced whatever the stage-1 boot left: map
	 * the staged firmware TEXT and DATA segments at their IOVAs
	 * before RUN so an engine-side access resolves to the image,
	 * not a hole (the kernel's handshake=1 does the same into the
	 * default DMA domain; the ane_h18_soc.c fw_seg row carries the
	 * addresses). */
	for (off = 0; off < FW_TEXT_SIZE; off += DART_PGSZ)
		if (dart_map_one(FW_TEXT_IOVA + off, FW_TEXT_PA + off, dart_ntab)) {
			put_hex("rung4: fw text map fail at ", off);
			return -1;
		}
	for (off = 0; off < FW_DATA_SIZE; off += DART_PGSZ)
		if (dart_map_one(FW_DATA_IOVA + off, FW_DATA_PA + off, dart_ntab)) {
			put_hex("rung4: fw data map fail at ", off);
			return -1;
		}
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids)) {
			put_hex("rung4: tlb flush fail inst ", inst);
			return -1;
		}
	puts_("rung4: firmware segments mapped\n");
	if (!(st & CPU_ST_RUNNING)) {
		puts_("rung4: CPU_CONTROL <- RUN (first engine-side write)\n");
		mmio_w32(ASC_CPU_CONTROL, mmio_r32(ASC_CPU_CONTROL) | CPU_RUN);
	} else {
		puts_("rung4: core already running, RUN write skipped\n");
	}

	/* Poll the channel the way ane_h18_core_start does: read RX while
	 * it fills, answer management messages, bound the whole exchange.
	 * No message-count cap: the deadline bounds every loop (a flood
	 * of chunks still drains, and a flood that never empties still
	 * times out), and the kernel's 8-message cap is per boot-wait
	 * window, not per exchange. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_HELLO_WAIT_MS;
	for (;;) {
		int i;
		while (rtk_step() && cntpct() < deadline)
			msgs++;
		for (i = 0; i < 3; i++)
			msgs += po_pop_log(po_cand[i]);
		if (rtk.hello && rtk.epmap_last)
			break;
		if (cntpct() > deadline) {
			put_hex("rung4: TIMEOUT cpu_status ", mmio_r32(ASC_CPU_STATUS));
			put_hex("rung4: TIMEOUT po_status ", mmio_r32(POFFICE_STATUS));
			put_hex("rung4: hello ", rtk.hello);
			put_hex("rung4: epmap_last ", rtk.epmap_last);
			return -1;
		}
		udelay(500);
	}
	/* Handshake complete. Drain for a short grace so the stragglers
	 * (IOP power ack, AP power ack, IOP idle) are still answered — the
	 * kernel keeps rtkit_stepping through its whole wait. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_BOOT_WAIT_MS;
	for (;;) {
		if (cntpct() > deadline)
			break;
		if (rtk_step()) {
			msgs++;
			continue;
		}
		udelay(500);
	}
	put_hex("rung4: msgs seen ", msgs);
	put_hex("rung4: msgs sent ", rtk.sent);
	put_hex("rung4: ap power on ", rtk.ap_on);
	put_hex("rung4: cpu_status ", mmio_r32(ASC_CPU_STATUS));
	return 0;
}

