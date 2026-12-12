/* The rung-5 channel-table parse ane_h18_chan_step does before any
 * ring write: the table must sit inside one of the handshake surfaces,
 * every entry carries a name, type <= 2, bit < 32, a bounded slot count
 * and a HS_CH_SLOT-aligned ring inside the table's own surface; no ring
 * may overlap the table or another ring. Then the payload owns every
 * H2T slot and binds the SHAREDMALLOC ring for mal_poll. Shared
 * verbatim by payload.c (rung5_handshake) and test_hs_chan.c (host
 * proof over scripted surface memory). ch[] and name_eq live here so
 * io_rings.h and rung6_prog.h see the same channel state. */

static struct hs_ring ch[HS_CH_COUNT];

static int name_eq(const char *a, const char *b)
{
	while (*a && *a == *b) {
		a++;
		b++;
	}
	return *a == *b;
}

static int rung5_table_parse(uint64_t table)
{
	unsigned int i, k, off;
	int t_surf;

	/* Check the table the way ane_h18_chan_step does before any
	 * ring write: sane entries, rings inside the table's surface,
	 * nothing overlapping the table or another ring. */
	t_surf = surf_of(table, HS_CH_COUNT * HS_CH_ENTRY);
	if (t_surf < 0) {
		put_hex("rung5: table not in our surfaces ", table);
		return -1;
	}
	for (i = 0; i < HS_CH_COUNT; i++) {
		const uint8_t *e = surf_ptr(t_surf, table) + i * HS_CH_ENTRY;
		uint64_t size, ring;
		int r_surf;

		dc_inval((void *)e, HS_CH_ENTRY);
		for (k = 0; k < HS_CH_NAME_LEN; k++)
			ch[i].name[k] = e[k];
		ch[i].name[HS_CH_NAME_LEN - 1] = 0;
		ch[i].type = le32(e + 0x40);
		ch[i].bit = le32(e + 0x44);
		size = le64(e + 0x48);
		ring = le64(e + 0x50);
		puts_("rung5: chan "); put_u64(i);
		puts_(" name "); puts_(ch[i].name);
		puts_(" type "); put_u64(ch[i].type);
		put_hex(" bit ", ch[i].bit);
		put_hex(" slots ", size);
		put_hex(" ring ", ring);
		r_surf = surf_of(ring, size * HS_CH_SLOT);
		if (!ch[i].name[0] || ch[i].type > 2 || ch[i].bit >= 32 ||
		    !size || size > HS_CH_MAX_SLOTS || ring % HS_CH_SLOT || r_surf != t_surf) {
			put_hex("rung5: chan entry fails checks ", i);
			return -1;
		}
		ch[i].iova = ring;
		ch[i].slots = size;
		ch[i].base = (uint64_t *)surf_ptr(r_surf, ring);
	}
	for (i = 0; i < HS_CH_COUNT; i++) {
		uint64_t lo = ch[i].iova, hi = lo + ch[i].slots * HS_CH_SLOT;
		for (k = 0; k < i; k++)
			if (lo < ch[k].iova + ch[k].slots * HS_CH_SLOT && hi > ch[k].iova) {
				put_hex("rung5: rings overlap ", i);
				return -1;
			}
		if (lo < table + HS_CH_COUNT * HS_CH_ENTRY && hi > table) {
			put_hex("rung5: ring overlaps table ", i);
			return -1;
		}
	}
	/* Own every H2T slot, then READY in SCRATCH3. */
	for (i = 0; i < HS_CH_COUNT; i++) {
		uint8_t *e;
		if (ch[i].type)
			continue;
		e = (uint8_t *)ch[i].base;
		for (k = 0; k < ch[i].slots; k++) {
			uint8_t *s = e + k * HS_CH_SLOT;
			for (off = 0; off < 24; off++)
				s[off] = 0;
			s[0] = 1;
		}
		dc_clean(e, ch[i].slots * HS_CH_SLOT);
	}
	for (i = 0; i < HS_CH_COUNT; i++)
		if (ch[i].type == 1 && name_eq(ch[i].name, "SHAREDMALLOC")) {
			mal_ring = ch[i].base;
			mal_slots = ch[i].slots;
			mal_bit = ch[i].bit;
			mal_cursor = 0;
		}
	if (!mal_ring)
		puts_("rung5: no SHAREDMALLOC ring; fw memory asks unanswered\n");
	return 0;
}
