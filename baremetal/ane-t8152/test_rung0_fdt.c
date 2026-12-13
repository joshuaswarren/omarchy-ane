/* Host harness for rung0_adt's kernel-entry FDT walk (rung0_fdt.h,
 * shared verbatim with payload.c). The synthetic FDT carries ane0 +
 * dart-ane0 (dapf-instance-* slices), reg/ane-type/power props, NOP
 * tokens and a non-ane node; the chainload legs reuse a flattened-ADT
 * writer so adt_dump_nodes runs for real.
 *
 * Build: cc -O0 -Wall -Wextra -o test_rung0_fdt test_rung0_fdt.c */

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

static void put_hex(const char *tag, uint64_t v)
{
	puts_(tag);
	outlen += snprintf(out + outlen, sizeof(out) - outlen,
			   "0x%016llx\n", (unsigned long long)v);
}

#include "adt.h"

uint64_t fdt_ptr;
uint64_t entry_mode;
uint64_t fdt_size;

static uint8_t adt_dapf[DAPF_MAX_SLICES * DAPF_SLICE_BYTES];
static unsigned int adt_dapf_slices;

#include "rung0_fdt.h"

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static int logged(const char *needle)
{
	return strstr(out, needle) != NULL;
}

static void reset(void)
{
	outlen = 0;
	out[0] = 0;
	adt_dapf_slices = 0;
	memset(adt_dapf, 0, sizeof(adt_dapf));
	fdt_ptr = 0;
	fdt_size = 0;
}

/* ---------- synthetic FDT writer (big-endian) ---------- */

static uint8_t stb[4096], strb[1024], fdt[8192];
static uint32_t stl, stroff;

static void e32(uint8_t *p, uint32_t v)
{
	p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v;
}

static void tok32(uint32_t v)
{
	e32(stb + stl, v);
	stl += 4;
}

static uint32_t str_add(const char *s)
{
	uint32_t o = stroff;
	strcpy((char *)strb + o, s);
	stroff += strlen(s) + 1;
	return o;
}

static void node_open(const char *name)
{
	tok32(FDT_BEGIN_NODE);
	do { stb[stl++] = (uint8_t)*name; } while (*name++);
	while (stl & 3)
		stb[stl++] = 0;
}

static void node_close(void)
{
	tok32(FDT_END_NODE);
}

static void nop(void)
{
	tok32(FDT_NOP);
}

static void prop_fdt(const char *name, const void *d, uint32_t len)
{
	tok32(FDT_PROP);
	tok32(len);
	tok32(str_add(name));
	memcpy(stb + stl, d, len);
	stl += len;
	while (stl & 3)
		stb[stl++] = 0;
}

static void prop_be32(const char *name, uint32_t v)
{
	uint8_t d[4];
	e32(d, v);
	prop_fdt(name, d, 4);
}

static uint32_t fdt_done(void)
{
	uint32_t ts = 40 + stl + stroff;
	e32(fdt + 0, FDT_MAGIC);
	e32(fdt + 4, ts);
	e32(fdt + 8, 40);		/* off_dt_struct */
	e32(fdt + 12, 40 + stl);	/* off_dt_strings */
	e32(fdt + 20, 17);		/* version */
	e32(fdt + 32, stroff);		/* size_dt_strings */
	e32(fdt + 36, stl);		/* size_dt_struct */
	memcpy(fdt + 40, stb, stl);
	memcpy(fdt + 40 + stl, strb, stroff);
	return ts;
}

static void fdt_reset(void)
{
	stl = stroff = 0;
	memset(fdt, 0, sizeof(fdt));
}

/* ---------- flattened-ADT writer (chainload legs) ---------- */

static uint8_t ablob[8192];
static uint32_t alen, astk[16], apcnt[16], accnt[16];
static int ans;

static void aw32(uint32_t v)
{
	ablob[alen++] = v; ablob[alen++] = v >> 8;
	ablob[alen++] = v >> 16; ablob[alen++] = v >> 24;
}

static void aopen(void)
{
	astk[ans] = alen;
	apcnt[ans] = 0;
	accnt[ans] = 0;
	if (ans)
		accnt[ans - 1]++;
	ans++;
	aw32(0); aw32(0);
}

static void aclose(void)
{
	uint32_t p = astk[--ans];
	ablob[p] = apcnt[ans]; ablob[p + 1] = apcnt[ans] >> 8;
	ablob[p + 2] = apcnt[ans] >> 16; ablob[p + 3] = apcnt[ans] >> 24;
	ablob[p + 4] = accnt[ans]; ablob[p + 5] = accnt[ans] >> 8;
	ablob[p + 6] = accnt[ans] >> 16; ablob[p + 7] = accnt[ans] >> 24;
}

static void aprop(const char *name, const void *data, uint32_t len)
{
	char f[32] = {0};
	uint32_t i;

	for (i = 0; name[i] && i < 31; i++)
		f[i] = name[i];
	memcpy(ablob + alen, f, 32);
	alen += 32;
	aw32(len);
	memcpy(ablob + alen, data, len);
	alen += len;
	while (alen & 3)
		ablob[alen++] = 0;
	apcnt[ans - 1]++;
}

static void anode(const char *name)
{
	aopen();
	aprop("name", name, (uint32_t)strlen(name) + 1);
}

static void adt_reset(void)
{
	alen = 0;
	ans = 0;
}

int main(void)
{
	uint8_t reg[32], dapf[520];
	uint32_t i, ts;

	for (i = 0; i < 32; i++)
		reg[i] = 0;
	e32(reg + 0, 0); e32(reg + 4, 0x01616000);
	e32(reg + 8, 0); e32(reg + 12, 0x0006c000);
	e32(reg + 16, 0); e32(reg + 20, 0x01140000);
	e32(reg + 24, 0); e32(reg + 28, 0x00004000);
	for (i = 0; i < sizeof(dapf); i++)
		dapf[i] = (uint8_t)i;

	/* -- kernel entry, no FDT -- */
	reset();
	entry_mode = 1;
	chk(rung0_adt() == 1, "null fdt + kernel mode returns 1 (constants)");
	chk(logged("no FDT in x0"), "kernel no-FDT message");

	/* -- chainload, no hand-off at all -- */
	reset();
	entry_mode = 0;
	chk(rung0_adt() == 1, "null fdt + chainload returns 1 (constants)");
	chk(logged("constants fallback"), "chainload no-FDT fallback logged");

	/* -- chainload, hand-off is neither FDT nor ADT -- */
	reset();
	entry_mode = 0;
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	e32(fdt, 0xdeadbeef);	/* bad FDT magic; LE u32 huge -> ADT refuse */
	chk(rung0_adt() == 1, "bad magic + unparseable ADT returns 1");
	chk(logged("no ADT parse"), "unparseable-ADT fallback logged");

	/* -- chainload, valid ADT without an ane node: FAIL like FDT -- */
	reset();
	entry_mode = 0;
	adt_reset();
	aopen(); aprop("name", "device-tree", 12);
		anode("arm-io");
		anode("foo0");
		aclose(); aclose();
	aclose();
	fdt_ptr = (uint64_t)(uintptr_t)ablob;
	fdt_size = alen;
	chk(rung0_adt() == 0, "chainload ADT without ane returns 0");
	chk(logged("no ane node in the handed-over ADT"), "ADT no-ane logged");

	/* -- chainload, valid ADT with ane + dart -- */
	reset();
	entry_mode = 0;
	adt_reset();
	aopen(); aprop("name", "device-tree", 12);
		anode("arm-io");
			anode("ane0"); aprop("ane-type", "\xb0", 4); aclose();
			anode("dart-ane0"); aprop("dapf-instance-1", dapf, 52); aclose();
		aclose();
	aclose();
	fdt_ptr = (uint64_t)(uintptr_t)ablob;
	fdt_size = alen;
	chk(rung0_adt() == 1, "chainload ADT with ane returns 1");
	chk(adt_dapf_slices == 1, "chainload collected one dapf slice");
	chk(adt_dapf[0] == 0 && adt_dapf[51] == 51, "slice bytes verbatim");

	/* -- kernel entry, well-formed FDT -- */
	reset();
	entry_mode = 1;
	fdt_reset();
	node_open("");
		nop();
		node_open("arm-io");
			node_open("ane0");
			prop_be32("ane-type", 176);
			prop_fdt("reg", reg, 32);
			prop_fdt("power-gates", reg, 8);
			node_close();
			nop();
			node_open("dart-ane0");
			prop_fdt("dapf-instance-1", dapf, 52);
			prop_fdt("dapf-instance-2", dapf + 52, 52);
			node_close();
			node_open("display0");
			prop_fdt("reg", reg, 16);
			node_close();
		node_close();
	node_close();
	tok32(FDT_END);
	ts = fdt_done();
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	fdt_size = ts;
	chk(rung0_adt() == 1, "well-formed FDT returns 1");
	chk(logged("ane node: ane0"), "ane node logged");
	chk(logged("dart node: dart-ane0"), "dart node logged");
	chk(logged("ane-type       0x00000000000000b0"), "ane-type 176 logged");
	chk(logged("reg entries    0x0000000000000002"), "two reg entries logged");
	chk(logged("power-gates"), "power prop logged");
	chk(adt_dapf_slices == 2, "two dapf slices collected");
	chk(adt_dapf[52] == 52 && adt_dapf[103] == 103, "second slice verbatim");

	/* -- walked FDT without ane -- */
	reset();
	entry_mode = 1;
	fdt_reset();
	node_open("");
		node_open("arm-io");
			node_open("display0"); node_close();
			node_open("anemometer"); node_close();	/* ane* lookalike */
		node_close();
	node_close();
	tok32(FDT_END);
	fdt_done();
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	chk(rung0_adt() == 0, "FDT without ane returns 0");
	chk(logged("no ane node in the handed-over FDT"), "FDT no-ane logged");
	chk(adt_dapf_slices == 0, "no slices on the no-ane walk");

	/* -- dapf slice cap: one prop carrying 10 slices -- */
	reset();
	entry_mode = 1;
	fdt_reset();
	node_open("");
		node_open("ane0"); node_close();
		node_open("dart-ane0");
		prop_fdt("dapf-instance-1", dapf, 520);
		node_close();
	node_close();
	tok32(FDT_END);
	fdt_done();
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	chk(rung0_adt() == 1, "slice-cap FDT returns 1");
	chk(adt_dapf_slices == DAPF_MAX_SLICES, "collection stops at DAPF_MAX_SLICES");
	chk(adt_dapf[7 * 52 + 51] == (uint8_t)(7 * 52 + 51),
	    "eighth slice verbatim");

	/* -- dapf prop on a non-dart node is not collected -- */
	reset();
	entry_mode = 1;
	fdt_reset();
	node_open("");
		node_open("ane0");
		prop_fdt("dapf-instance-1", dapf, 52);
		node_close();
	node_close();
	tok32(FDT_END);
	fdt_done();
	fdt_ptr = (uint64_t)(uintptr_t)fdt;
	chk(rung0_adt() == 1, "ane-dapf FDT returns 1");
	chk(adt_dapf_slices == 0, "dapf prop outside dart-ane not collected");

	if (fails) {
		printf("%d FAILURES\n", fails);
		return 1;
	}
	printf("PASS test_rung0_fdt\n");
	return 0;
}
