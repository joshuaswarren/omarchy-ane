/* Host harness for the chainload ADT walker (adt.h, used by
 * payload.c rung 0 under entry_mode == 0). Serializes a synthetic
 * flattened ADT shaped like the j613ap capture in
 * omarchy-mplus-private docs/research/ane-nodes-26A434.json
 * (ane-type 176, power/clock-gates 209,389, five interrupts, u64
 * reg pairs) plus a dart-ane0 carrying a 52-byte dapf-instance-1,
 * and asserts the walker's output lines and slice fill.
 *
 * Build: cc -O0 -Wall -Wextra -o test_adt_walk test_adt_walk.c */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char out[65536];
static unsigned int outlen;

static void puts_(const char *s)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen, "%s", s);
}

static void put_hex(const char *tag, uint64_t v)
{
	outlen += snprintf(out + outlen, sizeof(out) - outlen,
			   "%s0x%016llx\n", tag, (unsigned long long)v);
}

#include "adt.h"

/* ---------- synthetic flattened-ADT writer ---------- */

static uint8_t blob[16384];
static uint32_t blen;
static uint32_t nstk[16], pcnt[16], ccnt[16];
static int ns;

static void ew32(uint32_t v)
{
	blob[blen++] = v;
	blob[blen++] = v >> 8;
	blob[blen++] = v >> 16;
	blob[blen++] = v >> 24;
}

static void nopen(void)
{
	nstk[ns] = blen;
	pcnt[ns] = 0;
	ccnt[ns] = 0;
	if (ns)
		ccnt[ns - 1]++;
	ns++;
	ew32(0);
	ew32(0);
}

static void nclose(void)
{
	uint32_t p = nstk[--ns];
	blob[p] = pcnt[ns]; blob[p + 1] = pcnt[ns] >> 8;
	blob[p + 2] = pcnt[ns] >> 16; blob[p + 3] = pcnt[ns] >> 24;
	blob[p + 4] = ccnt[ns]; blob[p + 5] = ccnt[ns] >> 8;
	blob[p + 6] = ccnt[ns] >> 16; blob[p + 7] = ccnt[ns] >> 24;
}

static void prop(const char *name, const void *data, uint32_t len)
{
	char f[32] = {0};
	uint32_t i;

	for (i = 0; name[i] && i < 31; i++)
		f[i] = name[i];
	memcpy(blob + blen, f, 32);
	blen += 32;
	ew32(len);
	memcpy(blob + blen, data, len);
	blen += len;
	while (blen & 3)
		blob[blen++] = 0;
	pcnt[ns - 1]++;
}

static void prop_str(const char *name, const char *s)
{
	prop(name, s, (uint32_t)strlen(s) + 1);
}

static void prop_u32(const char *name, uint32_t v)
{
	uint8_t d[4] = { v, v >> 8, v >> 16, v >> 24 };
	prop(name, d, 4);
}

static void prop_u32v(const char *name, const uint32_t *v, unsigned int n)
{
	uint8_t d[64];
	unsigned int i;
	for (i = 0; i < n; i++) {
		d[i * 4] = v[i]; d[i * 4 + 1] = v[i] >> 8;
		d[i * 4 + 2] = v[i] >> 16; d[i * 4 + 3] = v[i] >> 24;
	}
	prop(name, d, n * 4);
}

static void st64(uint8_t *p, uint64_t v)
{
	int i;
	for (i = 0; i < 8; i++)
		p[i] = (uint8_t)(v >> (8 * i));
}

/* root -> arm-io -> {ane0, dart-ane0, ane1} */
static uint32_t build_tree(void)
{
	uint8_t reg[32];
	uint8_t dapf[52];
	static const uint32_t gates[] = { 209, 389 };
	static const uint32_t irq[] = { 507, 506, 509, 508, 524 };
	int i;

	blen = 0;
	ns = 0;
	st64(reg, 0x1616000); st64(reg + 8, 0x6c000);	/* reg[0] addr,size */
	st64(reg + 16, 0x1140000); st64(reg + 24, 0x4000);	/* reg[1] */
	for (i = 0; i < 52; i++)
		dapf[i] = (uint8_t)i;

	nopen();				/* device-tree */
	prop_str("name", "device-tree");
		nopen();			/* arm-io */
		prop_str("name", "arm-io");
			nopen();		/* ane0 */
			prop_str("name", "ane0");
			prop_str("compatible", "iop,ascwrap-v6");
			prop_u32("ane-type", 176);
			prop("reg", reg, 32);
			prop_u32v("power-gates", gates, 2);
			prop_u32v("clock-gates", gates, 2);
			prop_u32v("interrupts", irq, 5);
			nclose();
			nopen();		/* dart-ane0 */
			prop_str("name", "dart-ane0");
			prop("dapf-instance-1", dapf, 52);
			nclose();
			nopen();		/* ane1 */
			prop_str("name", "ane1");
			prop_u32("ane-type", 176);
			nclose();
		nclose();
	nclose();
	return blen;
}

static int has(const char *s)
{
	return strstr(out, s) != NULL;
}

int main(void)
{
	static uint8_t dapf[512];
	static unsigned int dapf_n;
	uint32_t n = build_tree();
	int ret, bad = 0;

	ret = adt_dump_nodes(blob, n, dapf, &dapf_n);
	bad |= !has("rung0: adt @0x") && (printf("missing adt line\n"), 1);
	bad |= !has("rung0: ane node: ane0\n") && (printf("missing ane0\n"), 1);
	bad |= !has("rung0: ane node: ane1\n") && (printf("missing ane1\n"), 1);
	bad |= !has("rung0: dart node: dart-ane0\n") && (printf("missing dart\n"), 1);
	bad |= !has("  ane-type       0x00000000000000b0\n") &&
	       (printf("missing ane-type\n"), 1);
	bad |= !has("  reg entries    0x0000000000000002\n") &&
	       (printf("missing reg count\n"), 1);
	bad |= !has("    base         0x0000000001616000\n") &&
	       (printf("missing reg base\n"), 1);
	bad |= !has("  dapf prop dapf-instance-1 len 0x0000000000000034\n") &&
	       (printf("missing dapf line\n"), 1);
	if (ret != 2) {
		printf("want 2 ane nodes, got %d\n", ret);
		bad = 1;
	}
	if (dapf_n != 1 || dapf[0] != 0 || dapf[51] != 51) {
		printf("dapf fill wrong: n=%d\n", dapf_n);
		bad = 1;
	}

	/* truncated blob is malformed, not a partial walk */
	outlen = 0;
	if (adt_dump_nodes(blob, n - 5, dapf, &dapf_n) != -1) {
		printf("truncated blob not refused\n");
		bad = 1;
	}

	/* a tree with no ane node parses and says so */
	blen = 0; ns = 0; outlen = 0; dapf_n = 0;
	nopen();
	prop_str("name", "device-tree");
		nopen();
		prop_str("name", "arm-io");
		nclose();
	nclose();
	if (adt_dump_nodes(blob, blen, dapf, &dapf_n) != 0) {
		printf("empty tree not clean\n");
		bad = 1;
	}
	if (!has("rung0: no ane node in the handed-over ADT\n")) {
		printf("missing no-ane line\n");
		bad = 1;
	}

	if (bad) {
		printf("FAIL\n");
		return 1;
	}
	printf("PASS test_adt_walk (%u bytes of ADT)\n", n);
	return 0;
}
