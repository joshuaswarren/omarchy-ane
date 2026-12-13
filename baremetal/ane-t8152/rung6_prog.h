/* The whole rung-6 program exchange: stage the ANEP blob sections and
 * buffers into the arena, graft the program DART window, send the
 * proven CSNE command order (PRINT_ENABLE, START, CONFIG_GET,
 * RESOURCE_INFO_GET, LOAD_PROGRAM with nine 0x30 section records —
 * section 2 as the kern_slot tail — CREATE_PROCESS, PROCEDURE_CALL
 * with one 0x30 element per buffer), wait out the finish event while
 * answering the firmware, then FNV-1a the output buffer against the
 * pinned digest and unload process then program. Shared verbatim by
 * payload.c (rung 6) and test_rung6_prog.c (host proof of the staging,
 * the record encodings, the command order, the finish wait and the
 * digest gate). pg_cmd_body and the rings live in io_rings.h, the
 * surfaces in surf_tables.h, the blob parser in prog_parse.h, the
 * DART program window in dart_tables.h. */

static int rung6_prog(void)
{
	const uint8_t *fw = prog_anep_start;
	uint64_t fwsize = prog_anep_end - prog_anep_start;
	uint8_t cmd[0x400], *sec_va[PROG_MAX_SECS], *io_va[PROG_MAX_IO];
	uint64_t sec_iova[PROG_MAX_SECS], io_iova[PROG_MAX_IO], bufs_at;
	uint32_t prog = ~0u, proc = ~0u, i;
	uint64_t t0, digest = 0, off;
	const uint8_t *blk = hs_pool_mem + HS_CMD_OFF;
	unsigned int inst, s2 = PROG_MAX_SECS, s3 = PROG_MAX_SECS;
	int ret;

	for (i = 0; i < HS_CH_COUNT; i++) {
		if (ch[i].type == 0 && name_eq(ch[i].name, "IO"))
			io_ring = &ch[i];
		if (ch[i].type == 1 && name_eq(ch[i].name, "IO_T2H"))
			t2h_ring = &ch[i];
	}
	if (!io_ring) {
		puts_("rung6: no IO channel in the table\n");
		return -1;
	}
	if (!t2h_ring)
		puts_("rung6: no IO_T2H ring; finish events undrained\n");
	put_hex("rung6: IO slots ", io_ring->slots);
	put_hex("rung6: IO bit ", io_ring->bit);

	if (pg_parse(fw, fwsize))
		return -1;
	put_hex("rung6: anep sections ", pd.nsec);
	put_hex("rung6: anep buffers ", pd.nio);

	/* Surfaces: each section and buffer gets a 16 KiB aligned carve,
	 * copied from the blob, DART-mapped at its load iova. Section 3
	 * goes to the text iova (0x8000 aligned), section 2's tail past
	 * its first 16 KiB goes to the kern iova and takes the LOAD_PROGRAM
	 * record — the H18G kern_slot layout the proven run needed. */
	for (i = 0; i < pd.nsec; i++) {
		if (pd.sec[i].id == 2)
			s2 = i;
		if (pd.sec[i].id == 3)
			s3 = i;
	}
	bufs_at = PG_BUFS_IOVA;
	for (i = 0; i < pd.nsec; i++) {
		uint64_t al = pd.sec[i].id == 3 ? 0x8000 : DART_PGSZ;
		uint64_t sz = (pd.sec[i].size + al - 1) & ~(al - 1);

		sec_va[i] = pg_alloc(sz);
		if (!sec_va[i]) {
			puts_("rung6: arena exhausted on a section\n");
			return -1;
		}
		for (off = 0; off < pd.sec[i].size; off++)
			sec_va[i][off] = fw[pd.sec[i].off + off];
		if (pd.sec[i].id == 3)
			sec_iova[i] = PG_TEXT_IOVA;
		else
			sec_iova[i] = PG_SEC_IOVA + (sec_va[i] - pg_arena);
		if (sec_iova[i] >= PG_SEC_IOVA + PG_SEC_SPAN) {
			puts_("rung6: section iova outside the pg window\n");
			return -1;
		}
		if (dart_map_pg(sec_iova[i], (uint64_t)sec_va[i], sz)) {
			put_hex("rung6: dart map fail sec ", pd.sec[i].id);
			return -1;
		}
	}
	if (s3 == PROG_MAX_SECS || s2 == PROG_MAX_SECS ||
	    pd.sec[s3].size > PG_TEXT_CONST ||
	    pd.sec[s2].size <= PG_KERN_HEAD) {
		puts_("rung6: pack lacks the text/const sections the layout needs\n");
		return -1;
	}
	/* text_const: the const head of section 2 lands inside the text
	 * surface at +0x280 (the proven run's overlap). */
	for (off = 0; off < PG_KERN_HEAD; off++)
		sec_va[s3][PG_TEXT_CONST + off] = fw[pd.sec[s2].off + off];
	{
		uint64_t ksz = pd.sec[s2].size - PG_KERN_HEAD;
		uint8_t *kern = pg_alloc((ksz + DART_PGSZ - 1) & ~(DART_PGSZ - 1));

		if (!kern) {
			puts_("rung6: arena exhausted on the kern surface\n");
			return -1;
		}
		for (off = 0; off < ksz; off++)
			kern[off] = fw[pd.sec[s2].off + PG_KERN_HEAD + off];
		if (dart_map_pg(PG_KERN_IOVA, (uint64_t)kern,
				(ksz + DART_PGSZ - 1) & ~(DART_PGSZ - 1))) {
			puts_("rung6: dart map fail kern\n");
			return -1;
		}
	}
	for (i = 0; i < pd.nio; i++) {
		uint64_t sz = (pd.io[i].size + DART_PGSZ - 1) & ~(DART_PGSZ - 1);

		io_va[i] = pg_alloc(sz);
		if (!io_va[i]) {
			puts_("rung6: arena exhausted on a buffer\n");
			return -1;
		}
		for (off = 0; off < pd.io[i].dsize; off++)
			io_va[i][off] = fw[pd.io[i].doff + off];
		io_iova[i] = bufs_at;
		bufs_at += sz;
		if (dart_map_pg(io_iova[i], (uint64_t)io_va[i], sz)) {
			put_hex("rung6: dart map fail buf ", pd.io[i].id);
			return -1;
		}
	}
	dc_clean(pg_arena, pg_arena_off);
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l2_pg, sizeof(dart_l2_pg));
	dc_clean(dart_l1_pg, sizeof(dart_l1_pg));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids)) {
			put_hex("rung6: tlb flush fail inst ", inst);
			return -1;
		}
	put_hex("rung6: arena used ", pg_arena_off);

	/* macOS's order before the program commands: PRINT_ENABLE,
	 * START, CONFIG_GET, RESOURCE_INFO_GET (the proven run's set — the
	 * module-parameter extras stay off here as they were there). */
	for (i = 0; i < HS_CMD_BLOCK; i++)
		cmd[i] = 0;
	ret = pg_cmd_body(CSNE_PRINT_ENABLE, 12, cmd, 0);
	if (ret)
		return -1;
	ret = pg_cmd_body(CSNE_START, 12, cmd, 0);
	if (ret)
		return -1;
	ret = pg_cmd_body(CSNE_CONFIG_GET, 16, cmd, 0);
	if (ret)
		return -1;
	put_hex("rung6: config_get reply ", le32(blk + 8));
	ret = pg_cmd_body(CSNE_RESOURCE_INFO_GET, 100, cmd, 0);
	if (ret)
		return -1;

	/* LOAD_PROGRAM: nine 0x30-byte section records at +8 (flags 1,
	 * id +4, iova +0x18, size +0x20); section 2's record points at the
	 * kern surface (kern_slot). The program id comes back at +0x1b8. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	for (i = 0; i < pd.nsec; i++) {
		uint8_t *r = cmd + 8 + (uint64_t)(pd.sec[i].id - 1) * 0x30;
		uint64_t iova, size;

		if (pd.sec[i].id == 2) {
			iova = PG_KERN_IOVA;
			size = pd.sec[i].size - PG_KERN_HEAD;
		} else {
			iova = sec_iova[i];
			size = pd.sec[i].size;
		}
		hs_put(r, 0x00, 4, 1);
		hs_put(r, 0x04, 4, pd.sec[i].id);
		hs_put(r, 0x18, 8, iova);
		hs_put(r, 0x20, 8, size);
	}
	hs_put(cmd, 0x1b8, 4, ~0u);
	ret = pg_cmd_body(CSNE_LOAD_PROGRAM, 0x1c0, cmd + 8, 0x1c0 - 8);
	if (ret)
		return -1;
	prog = le32(blk + 0x1b8);
	put_hex("rung6: LOAD_PROGRAM program ", prog);
	if (prog == ~0u)
		return -1;
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	/* CREATE_PROCESS: program id at +8, process id back at +0xc. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, ~0u);
	ret = pg_cmd_body(CSNE_CREATE_PROCESS, 0x10, cmd + 8, 8);
	if (ret)
		goto unload_prog;
	proc = le32(blk + 0xc);
	put_hex("rung6: CREATE_PROCESS process ", proc);
	if (proc == ~0u) {
		ret = -1;
		goto unload_prog;
	}
	if (pg_settle(PG_SETTLE_MS))
		goto unload_both;

	/* PROCEDURE_CALL: prog/proc/priority/cookie/count then one 0x30
	 * byte element per buffer (flags 1, id +4, type +8, iova +0x18,
	 * size +0x20). The finish event carries the cookie and state 1. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	hs_put(cmd, 0x18, 4, PROG_PRIORITY);
	hs_put(cmd, 0x20, 8, PROG_COOKIE);
	hs_put(cmd, 0x28, 4, pd.nio);
	for (i = 0; i < pd.nio; i++) {
		uint8_t *r = cmd + 0x60 + (uint64_t)i * 0x30;

		hs_put(r, 0x00, 4, 1);
		hs_put(r, 0x04, 4, pd.io[i].id);
		hs_put(r, 0x08, 4, pd.io[i].dir == 1 ? 1 : 0);
		hs_put(r, 0x18, 8, io_iova[i]);
		hs_put(r, 0x20, 8, pd.io[i].size);
	}
	t2h_fin = 0;
	t0 = cntpct();
	ret = pg_cmd_body(CSNE_PROCEDURE_CALL, 0x60 + (uint64_t)pd.nio * 0x30,
			  cmd + 8, 0x60 + (uint64_t)pd.nio * 0x30 - 8);
	if (ret)
		goto unload_both;

	/* Wait for the finish event while answering the firmware. */
	{
		uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * PG_CMD_WAIT_MS;

		while (!t2h_fin) {
			if (fw_service() < 0) {
				puts_("rung6: SHAREDMALLOC answer failed in finish wait\n");
				goto unload_both;
			}
			t2h_drain();
			if (cntpct() > deadline) {
				puts_("rung6: no finish event\n");
				goto unload_both;
			}
			udelay(500);
		}
	}
	put_hex("rung6: call finished, send-to-event ms ",
		(cntpct() - t0) / (cntfreq() / 1000 + 1));

	/* The proof: FNV-1a over the output buffer's u32 words must be
	 * the pinned digest of the proven run. */
	{
		unsigned int nout = 0;

		for (i = 0; i < pd.nio; i++) {
			uint64_t h = 0xcbf29ce484222325ULL, words, k;
			const uint8_t *o;
			unsigned int nz = 0;

			if (pd.io[i].dir != 1)
				continue;
			nout++;
			o = io_va[i];
			dc_inval((void *)o, pd.io[i].size);
			words = pd.io[i].size / 4;
			for (k = 0; k < words; k++) {
				uint32_t v = le32(o + k * 4);
				nz += v != 0;
				h ^= v;
				h *= 0x100000001b3ULL;
			}
			put_hex("rung6: out buf ", pd.io[i].id);
			put_hex("  nonzero words ", nz);
			put_hex("  digest ", h);
			put_hex("  words ", o[0] | (o[1] << 8) | ((uint64_t)o[2] << 16) | ((uint64_t)o[3] << 24));
			digest = h;
		}
		if (!nout) {
			puts_("rung6: the pack has no output buffer\n");
			goto unload_both;
		}
	}
	if (pg_settle(PG_SETTLE_MS))
		goto unload_both;

	/* Unload: the process first, then the program. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	ret = pg_cmd_body(CSNE_TERMINATE_PROCESS, 0x10, cmd + 8, 8);
	if (ret) {
		puts_("rung6: TERMINATE_PROCESS unanswered\n");
		return -1;
	}
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	ret = pg_cmd_body(CSNE_DESTROY_PROGRAM, 0x0c, cmd + 8, 4);
	if (ret) {
		puts_("rung6: DESTROY_PROGRAM unanswered\n");
		return -1;
	}
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	if (digest != PG_OUT_DIGEST) {
		put_hex("rung6: digest mismatch, got ", digest);
		return -1;
	}
	puts_("rung6: matvec digest matches the pinned output\n");
	return 0;

unload_both:
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	if (pg_cmd_body(CSNE_TERMINATE_PROCESS, 0x10, cmd + 8, 8))
		puts_("rung6: unload: TERMINATE_PROCESS also unanswered\n");
	pg_settle(PG_SETTLE_MS);
unload_prog:
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	if (prog != ~0u && pg_cmd_body(CSNE_DESTROY_PROGRAM, 0x0c, cmd + 8, 4))
		puts_("rung6: unload: DESTROY_PROGRAM also unanswered\n");
	pg_settle(PG_SETTLE_MS);
	return -1;
}
