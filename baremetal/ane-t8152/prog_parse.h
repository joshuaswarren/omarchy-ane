/* ANEP v1 program-blob parser — pure RAM parsing, no MMIO. Shared by
 * payload.c (rung 6 checks the embedded program blob before staging
 * its surfaces) and test_pg_parse.c (host proof of every check).
 * The record layout and limits follow ane_h18_prog_parse: a 0x20
 * header (magic 'ANEP', version 1, section and buffer counts, the
 * file size), then nsec + nio 0x20 records, then the payload bytes
 * every record points into. PROG_* bounds live in regs.h. */

static uint32_t le32(const void *p)
{
	const uint8_t *b = p;
	return b[0] | (b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

static uint64_t le64(const void *p)
{
	const uint8_t *b = p;
	uint64_t v = 0;
	int i;

	for (i = 0; i < 8; i++)
		v |= (uint64_t)b[i] << (8 * i);
	return v;
}

/* The ANEP file, parsed the way ane_h18_prog_parse checks it. */
static struct {
	struct { uint32_t id; uint64_t size, off; } sec[PROG_MAX_SECS];
	struct { uint32_t id, dir; uint64_t size, doff, dsize; } io[PROG_MAX_IO];
	unsigned int nsec, nio;
} pd;

static int pg_parse(const uint8_t *d, uint64_t n)
{
	uint64_t fsize, total = 0, pos;
	uint32_t nsec, nio, i, j;

	if (n < 0x20 || le32(d) != PROG_MAGIC || le32(d + 4) != PROG_VERSION) {
		puts_("rung6: not an ANEP v1 blob\n");
		return -1;
	}
	nsec = le32(d + 8);
	nio = le32(d + 12);
	fsize = le64(d + 16);
	if (fsize != n) {
		puts_("rung6: ANEP size field != blob size\n");
		return -1;
	}
	if (!nsec || nsec > PROG_MAX_SECS || !nio || nio > PROG_MAX_IO) {
		puts_("rung6: section/buffer count out of range\n");
		return -1;
	}
	pos = 0x20 + (uint64_t)(nsec + nio) * 0x20;
	if (pos > n) {
		puts_("rung6: record tables do not fit\n");
		return -1;
	}
	pd.nsec = nsec;
	pd.nio = nio;
	for (i = 0; i < nsec; i++) {
		const uint8_t *r = d + 0x20 + (uint64_t)i * 0x20;
		uint32_t id = le32(r);
		uint64_t size = le64(r + 8), off = le64(r + 16);

		if (id < 1 || id > PROG_MAX_SECS || !size || size > PROG_MAX_BUF ||
		    off % 16 || off < pos || off > n || size > n - off) {
			puts_("rung6: section record out of range\n");
			return -1;
		}
		for (j = 0; j < i; j++)
			if (pd.sec[j].id == id) {
				puts_("rung6: two sections with the same id\n");
				return -1;
			}
		pd.sec[i].id = id;
		pd.sec[i].size = size;
		pd.sec[i].off = off;
		total += size;
	}
	for (i = 0; i < nio; i++) {
		const uint8_t *r = d + 0x20 + ((uint64_t)nsec + i) * 0x20;
		uint32_t id = le32(r), dir = le32(r + 4);
		uint64_t size = le64(r + 8), doff = le64(r + 16), dsize = le64(r + 24);

		if (dir > 2 || !size || size > PROG_MAX_BUF || dsize > size ||
		    (dsize && (doff > n || dsize > n - doff))) {
			puts_("rung6: buffer record out of range\n");
			return -1;
		}
		for (j = 0; j < i; j++)
			if (pd.io[j].id == id) {
				puts_("rung6: two buffers with the same id\n");
				return -1;
			}
		pd.io[i].id = id;
		pd.io[i].dir = dir;
		pd.io[i].size = size;
		pd.io[i].doff = doff;
		pd.io[i].dsize = dsize;
		total += size;
	}
	if (total > PROG_MAX_BYTES) {
		puts_("rung6: buffers together over the limit\n");
		return -1;
	}
	return 0;
}
