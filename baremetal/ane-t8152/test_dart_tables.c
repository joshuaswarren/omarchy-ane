/* Host harness for the DART page-table builders (dart_tables.h,
 * shared verbatim with payload.c). Asserts the gen3 PTE encodings,
 * the level-chain shape for both table depths, the unmap-first
 * refusal, the single level-2 window bound on the program-surface
 * set, and that every table array is 16 KiB aligned (the TTBR/PADDR
 * fields truncate low bits — a table below that alignment programs
 * the firmware to walk the wrong memory).
 *
 * Build: cc -O0 -Wall -Wextra -o test_dart_tables test_dart_tables.c */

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

#include "regs.h"
#include "dart_tables.h"

#define IDX(iova, lvl)	(((uint64_t)(iova) >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1))
#define INTER(tbl)	(DART_PTE_PADDR((uint64_t)(tbl)) | DART_PTE_VALID)
#define LEAF(pa)	(DART_PTE_PADDR(pa) | DART_PTE_SUBPAGE_END | DART_PTE_VALID)

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

static int tbl_zero(const uint64_t *t)
{
	unsigned int i;
	for (i = 0; i < DART_PTES; i++)
		if (t[i])
			return 0;
	return 1;
}

static void reset(void)
{
	memset(dart_l3, 0, sizeof(dart_l3));
	memset(dart_l2, 0, sizeof(dart_l2));
	memset(dart_l1, 0, sizeof(dart_l1));
	memset(dart_l2_pg, 0, sizeof(dart_l2_pg));
	memset(dart_l1_pg, 0, sizeof(dart_l1_pg));
	dart_l2_pg_idx = -1;
	dart_ntab = 0;
	dart_sids = 0;
	outlen = 0;
	out[0] = 0;
}

int main(void)
{
	unsigned int i3, i2, i1;

	/* Every table array must satisfy the 16 KiB alignment the
	 * hardware assumes; the PTE/TTBR fields silently truncate low
	 * bits, so a weaker-aligned table walks corrupt memory. */
	chk(!((uintptr_t)dart_l3 & 16383), "dart_l3 16 KiB aligned");
	chk(!((uintptr_t)dart_l2 & 16383), "dart_l2 16 KiB aligned");
	chk(!((uintptr_t)dart_l1 & 16383), "dart_l1 16 KiB aligned");
	chk(!((uintptr_t)dart_l2_pg & 16383), "dart_l2_pg 16 KiB aligned");
	chk(!((uintptr_t)dart_l1_pg & 16383), "dart_l1_pg 16 KiB aligned");

	/* 3-level handshake map: l3 -> l2 -> l1, translate leaf. */
	reset();
	chk(!dart_map_one(0x30000000, 0x940000000ULL, 3), "map3 rc");
	i3 = IDX(0x30000000, 3); i2 = IDX(0x30000000, 2); i1 = IDX(0x30000000, 1);
	chk(dart_l3[i3] == INTER(dart_l2), "map3 l3 -> dart_l2");
	chk(dart_l2[i2] == INTER(dart_l1), "map3 l2 -> dart_l1");
	chk(dart_l1[i1] == LEAF(0x940000000ULL), "map3 leaf encoding");
	chk(dart_walk(0x30000000, 3) == LEAF(0x940000000ULL), "map3 walk");

	/* Second map of the same iova refuses (unmap-first), leaf
	 * untouched. */
	chk(dart_map_one(0x30000000, 0x950000000ULL, 3) == -1, "remap3 refuses");
	chk(strstr(out, "unmap-first violation") != NULL, "remap3 message");
	chk(dart_l1[i1] == LEAF(0x940000000ULL), "remap3 leaf kept");

	/* Unmap clears the leaf; the same iova then maps cleanly to a
	 * different pa. */
	dart_unmap_one(0x30000000, 3);
	chk(!dart_walk(0x30000000, 3), "unmap3 walk empty");
	chk(dart_l1[i1] == 0, "unmap3 leaf cleared");
	chk(!dart_map_one(0x30000000, 0x950000000ULL, 3), "remap3 after unmap");
	chk(dart_walk(0x30000000, 3) == LEAF(0x950000000ULL), "remap3 new leaf");

	/* 2-level handshake map: top is dart_l2, l3 stays empty. */
	reset();
	chk(!dart_map_one(0x00080000, 0x941000000ULL, 2), "map2 rc");
	i2 = IDX(0x00080000, 2); i1 = IDX(0x00080000, 1);
	chk(dart_l2[i2] == INTER(dart_l1), "map2 l2 -> dart_l1");
	chk(dart_l1[i1] == LEAF(0x941000000ULL), "map2 leaf encoding");
	chk(dart_walk(0x00080000, 2) == LEAF(0x941000000ULL), "map2 walk");
	chk(tbl_zero(dart_l3), "map2 l3 untouched");
	chk(!dart_walk(0x00080000, 3), "walk wrong depth empty");

	/* Program set, ntab=3: grafts dart_l3[i3] -> dart_l2_pg at the
	 * pack's own index; handshake tables stay empty. */
	reset();
	dart_ntab = 3;
	chk(!dart_map_pg(0x30080000, 0x960000000ULL, 0x8000), "pg3 rc");
	i3 = IDX(0x30080000, 3); i2 = IDX(0x30080000, 2); i1 = IDX(0x30080000, 1);
	chk(dart_l3[i3] == INTER(dart_l2_pg), "pg3 l3 -> dart_l2_pg");
	chk(dart_l2_pg[i2] == INTER(dart_l1_pg), "pg3 l2_pg -> dart_l1_pg");
	chk(dart_l1_pg[i1] == LEAF(0x960000000ULL), "pg3 leaf 0");
	chk(dart_l1_pg[i1 + 1] == LEAF(0x960004000ULL), "pg3 leaf 1");
	chk(dart_l2_pg_idx == (int)i2, "pg3 window pinned");
	chk(tbl_zero(dart_l1), "pg3 handshake leaves untouched");

	/* A pack crossing the 32 MiB level-2 boundary refuses, not
	 * silently splits. */
	chk(dart_map_pg_one(0x32080000, 0x970000000ULL) == -1, "pg3 second window refuses");

	/* Same iova in the program set refuses unmap-first. */
	chk(dart_map_pg_one(0x30080000, 0x970000000ULL) == -1, "pg3 remap refuses");
	chk(strstr(out, "unmap-first violation") != NULL, "pg3 remap message");

	/* A handshake map on the same i3 index and a program map refuse
	 * each other's graft — the shared root never gets two children. */
	reset();
	dart_ntab = 3;
	chk(!dart_map_one(0x30080000, 0x940000000ULL, 3), "hs at pg i3");
	chk(dart_map_pg_one(0x30080000, 0x960000000ULL) == -1, "pg3 graft conflict refuses");
	reset();
	dart_ntab = 3;
	chk(!dart_map_pg_one(0x30080000, 0x960000000ULL), "pg first");
	chk(dart_map_one(0x30080000, 0x940000000ULL, 3) == 0, "hs same iova still maps");
	chk(dart_l1_pg[IDX(0x30080000, 1)] == LEAF(0x960000000ULL), "pg leaf kept");
	chk(dart_l1[IDX(0x30080000, 1)] == LEAF(0x940000000ULL), "hs leaf kept");

	/* Program set, ntab=2: grafts at dart_l2[i2] -> dart_l1_pg;
	 * dart_l3 and dart_l2_pg stay empty. */
	reset();
	dart_ntab = 2;
	chk(!dart_map_pg_one(0x30080000, 0x960000000ULL), "pg2 rc");
	i2 = IDX(0x30080000, 2); i1 = IDX(0x30080000, 1);
	chk(dart_l2[i2] == INTER(dart_l1_pg), "pg2 l2 -> dart_l1_pg");
	chk(dart_l1_pg[i1] == LEAF(0x960000000ULL), "pg2 leaf");
	chk(tbl_zero(dart_l3), "pg2 l3 untouched");
	chk(tbl_zero(dart_l2_pg), "pg2 l2_pg untouched");

	/* dart_map_pg covers every 16 KiB page of the range. */
	reset();
	dart_ntab = 3;
	chk(!dart_map_pg(0x30080000, 0x960000000ULL, 3 * 0x4000), "pg3 three pages");
	i1 = IDX(0x30080000, 1);
	chk(dart_l1_pg[i1] == LEAF(0x960000000ULL), "pg3 p0");
	chk(dart_l1_pg[i1 + 1] == LEAF(0x960004000ULL), "pg3 p1");
	chk(dart_l1_pg[i1 + 2] == LEAF(0x960008000ULL), "pg3 p2");

	if (fails) {
		printf("%d FAIL\n", fails);
		return 1;
	}
	printf("PASS test_dart_tables\n");
	return 0;
}
