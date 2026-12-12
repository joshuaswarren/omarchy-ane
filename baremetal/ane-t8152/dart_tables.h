/* DART page-table builders — pure RAM manipulation, no MMIO. Shared
 * by payload.c (which cleans the tables to the point of coherency and
 * programs TTBR in dart_program) and test_dart_tables.c (host proof
 * of the encodings). PTE layout per docs/baremetal-ane-node-register-
 * map.md: VALID at bit 0, PADDR = (pa >> 4) & 0x3ffffffc00, a
 * translate leaf adds SUBPAGE_END (0xfff << 40); each level's index
 * is iova >> (level*11+3) & 0x7ff (io-pgtable-dart dart_get_index).
 * Every table must be 16-byte aligned for the PADDR field and 16 KiB
 * aligned for the TTBR field; all four arrays carry 16 KiB alignment
 * so either requirement holds for whichever register consumes them. */

__attribute__((aligned(16384)))
static uint64_t dart_l3[DART_PTES], dart_l2[DART_PTES], dart_l1[DART_PTES];
static int dart_ntab, dart_sids;	/* rung 3's table depth and stream count, for rung 4's flush */

/* Table-walk builder: TTBR points at the top table; level indices are
 * iova >> (level*11+3) & 0x7ff (io-pgtable-dart dart_get_index). */
static int dart_map_one(uint64_t iova, uint64_t pa, int ntab)
{
	uint64_t *top, *next;
	int lvl;
	unsigned int idx;

	top = (ntab == 3) ? dart_l3 : dart_l2;
	for (lvl = ntab; lvl >= 2; lvl--) {
		next = (lvl == 3) ? dart_l2 : dart_l1;
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!top[idx])
			top[idx] = DART_PTE_PADDR((uint64_t)next) | DART_PTE_VALID;
		top = next;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	if (top[idx]) {
		put_hex("rung3: unmap-first violation leaf ", top[idx]);
		return -1;
	}
	top[idx] = DART_PTE_PADDR(pa) | DART_PTE_SUBPAGE_END | DART_PTE_VALID;
	return 0;
}

static uint64_t dart_walk(uint64_t iova, int ntab)
{
	uint64_t *t = (ntab == 3) ? dart_l3 : dart_l2;
	int lvl;
	unsigned int idx;

	for (lvl = ntab; lvl >= 2; lvl--) {
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!t[idx])
			return 0;
		t = (lvl == 3) ? dart_l2 : dart_l1;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	return t[idx];
}

static void dart_unmap_one(uint64_t iova, int ntab)
{
	uint64_t *t = (ntab == 3) ? dart_l3 : dart_l2;
	int lvl;
	unsigned int idx;

	for (lvl = ntab; lvl >= 2; lvl--) {
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!t[idx])
			return;
		t = (lvl == 3) ? dart_l2 : dart_l1;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	t[idx] = 0;
}

/* The program-surface set (rung 6): every section and IO buffer the
 * firmware is handed maps through one dedicated level-2 window —
 * dart_l2_pg/dart_l1_pg graft onto the handshake set's top table at
 * the pack's own index, so the two sets never share leaf storage and
 * a pack that crosses a 32 MiB i2 boundary refuses loudly. */
__attribute__((aligned(16384)))
static uint64_t dart_l2_pg[DART_PTES], dart_l1_pg[DART_PTES];
static int dart_l2_pg_idx = -1;

static int dart_map_pg_one(uint64_t iova, uint64_t pa)
{
	uint64_t pte;
	unsigned int i3, i2, i1;

	i3 = (iova >> DART_LEVEL_SHIFT(3)) & (DART_PTES - 1);
	i2 = (iova >> DART_LEVEL_SHIFT(2)) & (DART_PTES - 1);
	i1 = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	pte = DART_PTE_PADDR((uint64_t)dart_l2_pg) | DART_PTE_VALID;
	if (dart_ntab == 3) {
		if (!dart_l3[i3])
			dart_l3[i3] = pte;
		else if (dart_l3[i3] != pte)
			return -1;
		if (dart_l2_pg_idx < 0)
			dart_l2_pg_idx = i2;
		else if (dart_l2_pg_idx != (int)i2)
			return -1;
		if (!dart_l2_pg[i2])
			dart_l2_pg[i2] = DART_PTE_PADDR((uint64_t)dart_l1_pg) | DART_PTE_VALID;
	} else {
		pte = DART_PTE_PADDR((uint64_t)dart_l1_pg) | DART_PTE_VALID;
		if (!dart_l2[i2])
			dart_l2[i2] = pte;
		else if (dart_l2[i2] != pte)
			return -1;
	}
	if (dart_l1_pg[i1]) {
		put_hex("rung6: unmap-first violation leaf ", dart_l1_pg[i1]);
		return -1;
	}
	dart_l1_pg[i1] = DART_PTE_PADDR(pa) | DART_PTE_SUBPAGE_END | DART_PTE_VALID;
	return 0;
}

static int dart_map_pg(uint64_t iova, uint64_t pa, uint64_t size)
{
	uint64_t off;

	for (off = 0; off < size; off += DART_PGSZ)
		if (dart_map_pg_one(iova + off, pa + off))
			return -1;
	return 0;
}
