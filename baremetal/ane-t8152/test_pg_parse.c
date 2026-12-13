/* Host harness for the rung-6 ANEP program parser (prog_parse.h,
 * shared verbatim with payload.c). Builds synthetic ANEP v1 blobs
 * and asserts the parser fills the pd descriptor table on a well-
 * formed program, and refuses each malformed shape ane_h18's own
 * parser rejects: wrong magic or version, a size field that does
 * not match the blob, section/buffer counts of zero or over the
 * record-table bound, record tables overrunning the blob, section
 * records with a bad id, zero or over-limit size, misaligned or
 * out-of-blob offsets, and duplicate ids; buffer records with a
 * direction over 2, a zero or over-limit size, a data span bigger
 * than the buffer or outside the blob, and duplicate ids; and an
 * aggregate over PROG_MAX_BYTES. A parser that accepts any of these
 * hands the firmware a corrupt program image.
 *
 * Build: cc -O0 -Wall -Wextra -o test_pg_parse test_pg_parse.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[65536];
static unsigned int outlen;
static int fails;

static void puts_(const char *s)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%s", s);
}

#include "regs.h"
#include "prog_parse.h"

#define BLOB 4096
static uint8_t blob[BLOB];
static uint64_t cur_n;

static void w32(uint8_t *p, uint32_t v)
{
	p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
}

static void w64(uint8_t *p, uint64_t v)
{
	unsigned int i;
	for (i = 0; i < 8; i++)
		p[i] = v >> (8 * i);
}

/* Write a well-formed ANEP: nsec small in-blob sections + nio buffers
 * (dir 1, no preset data). Returns blob length; records live at
 * blob + 0x20 + i*0x20. */
static uint64_t mk(unsigned int nsec, unsigned int nio)
{
	uint64_t pos = 0x20 + (uint64_t)(nsec + nio) * 0x20, end = pos;
	unsigned int i;
	memset(blob, 0, sizeof(blob));
	w32(blob, PROG_MAGIC);
	w32(blob + 4, PROG_VERSION);
	w32(blob + 8, nsec);
	w32(blob + 12, nio);
	for (i = 0; i < nsec; i++) {
		uint8_t *r = blob + 0x20 + i * 0x20;
		w32(r, i + 1);
		w64(r + 8, 0x10);
		w64(r + 16, end);
		end += 0x10;
	}
	for (i = 0; i < nio; i++) {
		uint8_t *r = blob + 0x20 + ((uint64_t)nsec + i) * 0x20;
		w32(r, i + 1);
		w32(r + 4, 1);
		w64(r + 8, 0x1000);
		w64(r + 16, 0);
		w64(r + 24, 0);
	}
	w64(blob + 16, end);
	cur_n = end;
	return end;
}

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static int refuse(const char *name, uint64_t n)
{
	outlen = 0;
	pd.nsec = pd.nio = 0;
	if (pg_parse(blob, n ? n : cur_n) == 0) {
		fails++;
		printf("FAIL %s (accepted)\n", name);
		return 1;
	}
	return 0;
}

static int refuse_msg(const char *name, uint64_t n, const char *want)
{
	outlen = 0;
	pd.nsec = pd.nio = 0;
	if (pg_parse(blob, n ? n : cur_n) == 0) {
		fails++;
		printf("FAIL %s (accepted)\n", name);
		return 1;
	}
	if (!strstr(out, want)) {
		fails++;
		printf("FAIL %s (refused for the wrong reason)\n", name);
		return 1;
	}
	return 0;
}

int main(void)
{
	uint64_t n = mk(2, 1);

	chk(pg_parse(blob, n) == 0, "well-formed ANEP accepted");
	chk(pd.nsec == 2 && pd.nio == 1, "counts recorded");
	chk(pd.sec[0].id == 1 && pd.sec[0].size == 0x10 && pd.sec[0].off == 0x20 + 3 * 0x20,
	    "section 0 decoded");
	chk(pd.sec[1].id == 2 && pd.sec[1].size == 0x10, "section 1 decoded");
	chk(pd.io[0].id == 1 && pd.io[0].dir == 1 && pd.io[0].size == 0x1000 &&
	    pd.io[0].doff == 0 && pd.io[0].dsize == 0,
	    "buffer record decoded");

	/* header refusals */
	w32(blob, 0); chk(refuse("bad magic", 0) == 0, "x"); w32(blob, PROG_MAGIC);
	w32(blob + 4, 2); chk(refuse("bad version", 0) == 0, "x"); w32(blob + 4, PROG_VERSION);
	w64(blob + 16, n + 0x10); chk(refuse("size field != blob size", 0) == 0, "x"); w64(blob + 16, n);
	w32(blob + 8, 0); chk(refuse("zero sections", 0) == 0, "x"); w32(blob + 8, 2);
	w32(blob + 12, 0); chk(refuse("zero buffers", 0) == 0, "x"); w32(blob + 12, 1);
	w32(blob + 8, PROG_MAX_SECS + 1); chk(refuse("over-limit sections", 0) == 0, "x"); w32(blob + 8, 2);
	w32(blob + 12, PROG_MAX_IO + 1); chk(refuse("over-limit buffers", 0) == 0, "x"); w32(blob + 12, 1);
	chk(pg_parse(blob, 0x10) == -1, "blob shorter than header refused");
	w64(blob + 16, 0x30);	/* size field must match n or the size-field check fires first */
	chk(refuse_msg("record tables overrun blob", 0x30,
	    "record tables do not fit") == 0, "x");
	w64(blob + 16, n);

	/* section record refusals (record 0 at blob+0x20) */
	w32(blob + 0x20, 0); chk(refuse("section id 0", 0) == 0, "x");
	w32(blob + 0x20, PROG_MAX_SECS + 1); chk(refuse("section id over max", 0) == 0, "x");
	w32(blob + 0x20, 1);
	w64(blob + 0x28, 0); chk(refuse("zero section size", 0) == 0, "x");
	w64(blob + 0x28, PROG_MAX_BUF + 0x10); chk(refuse("section size over limit", 0) == 0, "x");
	w64(blob + 0x28, 0x10);
	w64(blob + 0x30, (0x20 + 3 * 0x20) | 1); chk(refuse("misaligned section offset", 0) == 0, "x");
	w64(blob + 0x30, 0x10); chk(refuse("section offset before tables end", 0) == 0, "x");
	w64(blob + 0x30, n + 0x100); chk(refuse("section offset past blob", 0) == 0, "x");
	w64(blob + 0x30, n - 0x10);	w64(blob + 0x28, 0x20);	/* off aligned, size > n - off */
	chk(refuse("section span past blob end", 0) == 0, "x");
	w64(blob + 0x28, 0x10);	w64(blob + 0x30, 0x20 + 3 * 0x20);
	w32(blob + 0x40, 1); chk(refuse("duplicate section id", 0) == 0, "x"); w32(blob + 0x40, 2);

	/* buffer record refusals (record at blob+0x60, nsec=2 nio=1) */
	w32(blob + 0x64, 3); chk(refuse("buffer dir over 2", 0) == 0, "x"); w32(blob + 0x64, 1);
	w64(blob + 0x68, 0); chk(refuse("zero buffer size", 0) == 0, "x");
	w64(blob + 0x68, PROG_MAX_BUF + 0x10); chk(refuse("buffer size over limit", 0) == 0, "x");
	w64(blob + 0x68, 0x1000);
	w64(blob + 0x78, 0x2000); chk(refuse("data span bigger than buffer", 0) == 0, "x");
	w64(blob + 0x78, 0x10);	/* dsize <= size, else the span>size check masks the doff checks */
	w64(blob + 0x70, n + 0x10); chk(refuse("buffer data offset past blob", 0) == 0, "x");
	w64(blob + 0x70, n - 0x08); chk(refuse("buffer data span past blob end", 0) == 0, "x");
	w64(blob + 0x70, 0); w64(blob + 0x78, 0);
	/* duplicate buffer id needs nio=2 so both records are checked */
	n = mk(1, 2);
	w32(blob + 0x40 + 0x20, 1);		/* io[1].id = io[0].id */
	chk(refuse("duplicate buffer id", 0) == 0, "x");

	/* aggregate over PROG_MAX_BYTES: buffers whose data need not sit
	 * in the blob (dsize 0) — five at PROG_MAX_BUF exceed the cap */
	n = mk(1, 5);
	{
		unsigned int i;
		for (i = 0; i < 5; i++)
			w64(blob + 0x40 + (uint64_t)i * 0x20 + 8, PROG_MAX_BUF);
	}
	chk(refuse("aggregate over PROG_MAX_BYTES", 0) == 0, "x");

	n = mk(2, 1);
	chk(pg_parse(blob, n) == 0, "restored blob re-accepted");
	printf("test_pg_parse: %d failure(s)\n", fails);
	return fails ? 1 : 0;
}
