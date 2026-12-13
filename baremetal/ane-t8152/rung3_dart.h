/* Rung 3: the DART bank program. dart_program clears a stale ERROR
 * latch upstream-style and refuses a re-raised one, releases the
 * TTBR/TCR lock, writes the hw_reset order, attaches stream 0 with
 * TCR_FOUR_LEVEL at 3 tables and proves the readback; dapf_probe
 * honors the set-once PROTECT_LOCK trap and restores the lock it
 * cleared; rung3_dart probes PARAMS3/4, derives ntab from the
 * measured ias and walks the scratch-page leaf back. Shared
 * verbatim by payload.c and test_rung3_dart.c; dart_tables.h,
 * reg_step.h, rung0_fdt.h (be32) and the dma_buf/adt_dapf globals
 * precede this include; mmio/cntpct/cntfreq/dc_clean and
 * dart_flush_sids are supplied by both sides. */

static int dart_program(unsigned int inst, uint64_t top_pa, int ntab, int sids)
{
	uint64_t base = dart_pa(inst);
	uint32_t v, lock, tcr_w, ttbr_w;
	uint64_t deadline;
	int sid;

	puts_("rung3: program inst "); put_u64(inst); puts_("\n");

	/* Survival rule: a landed fault hangs the SoC on the next engine
	 * read — check the latch before touching anything else. A stale
	 * latch from an earlier run is cleared the upstream way (write the
	 * word back); one that re-raises fails the rung visibly. */
	v = mmio_r32(base + DART_ERROR);
	if (v & DART_ERROR_FLAG) {
		put_hex("  ERROR latched ", v);
		mmio_w32(base + DART_ERROR, v);
		v = mmio_r32(base + DART_ERROR);
		if (v & DART_ERROR_FLAG) {
			put_hex("  ERROR persists ", v);
			return -1;
		}
	}
	lock = mmio_r32(base + DART_PROTECT);
	put_hex("  PROTECT ", lock);
	put_hex("  PROTECT_LOCK ", mmio_r32(base + DART_PROTECT_LOCK));

	if (lock & DART_LOCK_TTBR_TCR) {
		mmio_w32(base + DART_UNPROTECT, DART_LOCK_TTBR_TCR);
		deadline = cntpct() + (cntfreq() / 1000 + 1) * 10;
		while ((mmio_r32(base + DART_PROTECT) & DART_LOCK_TTBR_TCR))
			if (cntpct() > deadline) {
				puts_("  TTBR/TCR lock did not release\n");
				return -1;
			}
		puts_("  unlocked TTBR/TCR\n");
	}

	/* hw_reset order: disable every stream's translation, clear all
	 * TTBRs, enable all stream bits globally (TCR is the isolation
	 * gate), clear the error latch, unmask it, flush. */
	for (sid = 0; sid < sids; sid++) {
		mmio_w32(base + DART_TCR + sid * 4, 0);
		mmio_w32(base + DART_TTBR + sid * 4, 0);
	}
	for (sid = 0; sid < (sids + 31) / 32; sid++)
		mmio_w32(base + DART_ENABLE_STREAMS + sid * 4, 0xffffffffU);
	v = mmio_r32(base + DART_ERROR);
	if (v)
		mmio_w32(base + DART_ERROR, v);
	mmio_w32(base + DART_ERROR_MASK, 0);
	if (dart_flush_sids(base, sids))
		return -1;

	/* Domain attach: stream 0 gets the shared top table + translate;
	 * TCR_FOUR_LEVEL when the walk is 3 tables deep (ias ~42). */
	ttbr_w = DART_TTBR_VALID | DART_TTBR_ADDR(top_pa);
	tcr_w = DART_TCR_TRANSLATE | (ntab == 3 ? DART_TCR_FOUR_LEVEL : 0);
	mmio_w32(base + DART_TTBR, ttbr_w);
	mmio_w32(base + DART_TCR, tcr_w);

	/* Invalidate the armed domain's sidmap — upstream flushes each
	 * sid in the map; ours is stream 0 only, but flushing all sids is
	 * the reset-path behaviour and costs nothing. */
	if (dart_flush_sids(base, sids))
		return -1;
	if (lock)
		mmio_w32(base + DART_PROTECT, lock);

	/* Round-trip of the program path: every write reads back. */
	put_hex("  en_streams ", mmio_r32(base + DART_ENABLE_STREAMS));
	put_hex("  TTBR0 ", mmio_r32(base + DART_TTBR));
	put_hex("  TCR0 ", mmio_r32(base + DART_TCR));
	if (mmio_r32(base + DART_TTBR) != ttbr_w ||
	    mmio_r32(base + DART_TCR) != tcr_w) {
		puts_("  readback mismatch\n");
		return -1;
	}
	return 0;
}

/* The DAPF aperture (5th ADT window, "not described"). T6021's m1n1
 * order: dart0 PROTECT bit1 gates the aperture — write 0x2 to UNPROTECT,
 * verify bit1 clear, write 0x40-stride records, re-protect 0x6. The
 * set-once trap: PROTECT_LOCK bit1, if raised before this session, means
 * every aperture write is dropped by silicon (t6021-dapf-lock receipt).
 * T8152 carries no confirmed record format and our dtsi ships no
 * dapf-instance data, so this is a probe: read the record region and any
 * ADT slices rung 0 captured; write nothing to the aperture. */
static void dapf_probe(void)
{
	uint64_t b0 = DART0_PA;
	uint32_t prot, plock;
	int i;
	static const unsigned int rec_fields[] = { 0x00, 0x04, 0x08, 0x10, 0x20 };

	prot = mmio_r32(b0 + DART_PROTECT);
	plock = mmio_r32(b0 + DART_PROTECT_LOCK);
	put_hex("rung3: dapf PROTECT ", prot);
	put_hex("rung3: dapf PROTECT_LOCK ", plock);

	if (plock & DART_LOCK_DAPF) {
		puts_("rung3: dapf: set-once lock held, writes would drop — probe stays read-only\n");
		return;
	}
	if (prot & DART_LOCK_DAPF) {
		uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * 10;
		mmio_w32(b0 + DART_UNPROTECT, DART_LOCK_DAPF);
		while (mmio_r32(b0 + DART_PROTECT) & DART_LOCK_DAPF)
			if (cntpct() > deadline) {
				puts_("rung3: dapf: unlock timed out — probe stays read-only\n");
				return;
			}
	}
	for (i = 0; i < 5; i++) {
		unsigned int j;
		for (j = 0; j < sizeof(rec_fields) / sizeof(rec_fields[0]); j++) {
			uint64_t a = DART_DAPF_PA + i * 0x40 + rec_fields[j];
			puts_("  dapf rec "); put_u64(i); puts_(" off ");
			put_u64(rec_fields[j]); puts_(" = ");
			put_u64(mmio_r32(a)); puts_("\n");
		}
	}
	puts_("rung3: dapf adt slices "); put_u64(adt_dapf_slices); puts_("\n");
	for (i = 0; i < (int)adt_dapf_slices; i++) {
		unsigned int j;
		for (j = 0; j < DAPF_SLICE_BYTES; j += 4)
			put_hex("    slice word ",
				be32(adt_dapf + i * DAPF_SLICE_BYTES + j));
	}
	/* Restore the aperture lock we cleared. */
	if (prot & DART_LOCK_DAPF)
		mmio_w32(b0 + DART_PROTECT, prot);
	puts_("rung3: dapf: probe done — record writes wait on a confirmed T8152 format\n");
}

static int rung3_dart(void)
{
	uint32_t p3, p4, ias0 = 0;
	int inst, sids = 16, ntab;
	uint64_t iova, top_pa, leaf;
	int i;

	/* Probe: params, error latch, locks — reads only. */
	for (inst = 0; inst < DART_INSTANCES; inst++) {
		uint64_t base = dart_pa(inst);
		p3 = mmio_r32(base + DART_PARAMS3);
		p4 = mmio_r32(base + DART_PARAMS4);
		puts_("rung3: inst "); put_u64(inst);
		puts_(" va "); put_u64(DART_PARAMS3_VA(p3));
		puts_(" pa "); put_u64(DART_PARAMS3_PA(p3));
		puts_(" ver "); put_u64((p3 >> 8) & 0xffff);
		puts_(" sids "); put_u64(DART_PARAMS4_SIDS(p4));
		puts_("\n");
		if (!inst) {
			ias0 = DART_PARAMS3_VA(p3);
			sids = DART_PARAMS4_SIDS(p4);
			if (!sids || sids > 256)
				sids = 256;
		} else if (DART_PARAMS3_VA(p3) != ias0) {
			put_hex("rung3: ias mismatch inst ", inst);
			return -1;
		}
	}

	/* Table depth from the measured input-address size:
	 * io-pgtable-dart dart_alloc_pgtable — 16K granule, 11 bits per
	 * level, max 3 tables below the TTBR (4 levels total). */
	ntab = (ias0 - 14 + 10) / 11;
	if (ntab < 2)
		ntab = 2;
	if (ntab > 3) {
		put_hex("rung3: ias too wide ", ias0);
		return -1;
	}
	iova = DART_BUF_IOVA;
	if (iova >> ias0) {
		put_hex("rung3: iova outside ias ", ias0);
		return -1;
	}
	put_hex("rung3: ias ", ias0);
	put_hex("rung3: ntab ", ntab);
	put_hex("rung3: scratch iova ", iova);
	put_hex("rung3: buffer pa ", (uint64_t)dma_buf);

	if (dart_map_one(iova, (uint64_t)dma_buf, ntab))
		return -1;
	dart_ntab = ntab;
	dart_sids = sids;
	top_pa = (ntab == 3) ? (uint64_t)dart_l3 : (uint64_t)dart_l2;
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));

	for (inst = 0; inst < DART_INSTANCES; inst++) {
		if (dart_apply_tunables(inst))
			return -1;
		if (dart_program(inst, top_pa, ntab, sids))
			return -1;
	}

	dapf_probe();

	/* Buffer round-trip: fill the page, clean it out, walk the tables
	 * from the TTBR we wrote to the leaf, and prove the leaf resolves
	 * back to the same physical page whose contents verify. The
	 * engine-side DMA proof is rung 5's; this rung proves the route
	 * exists and the registers hold it. */
	for (i = 0; i < DART_PGSZ; i++)
		dma_buf[i] = (uint8_t)(i * 131 + 0x5a);
	dc_clean(dma_buf, sizeof(dma_buf));
	leaf = dart_walk(iova, ntab);
	put_hex("rung3: leaf pte ", leaf);
	if (!(leaf & DART_PTE_VALID) ||
	    (leaf & DART_PTE_PADDR(~0ULL)) != DART_PTE_PADDR((uint64_t)dma_buf)) {
		puts_("rung3: leaf does not resolve to the buffer\n");
		return -1;
	}
	for (i = 0; i < DART_PGSZ; i++)
		if (dma_buf[i] != (uint8_t)(i * 131 + 0x5a)) {
			put_hex("rung3: buffer corrupt at ", i);
			return -1;
		}
	put_hex("rung3: buffer round-trip ok, word0 ", mmio_r32((uint64_t)dma_buf));
	/* The scratch page was the proof, not a held window: drop its
	 * leaf so rung 5's handshake surfaces can take this span. */
	dart_unmap_one(iova, ntab);
	dc_clean(dart_l1, sizeof(dart_l1));
	return 0;
}
