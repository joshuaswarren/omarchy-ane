/* Host harness for the firmware-surface lookups (surf_tables.h,
 * shared verbatim with payload.c). Asserts the prog_cpu boundary
 * contract: a span resolves only when it lies wholly inside one
 * surface, the SHAREDMALLOC carve answers map through
 * mal_buf_iova/mal_buf_size, and pg_alloc hands out arena slices
 * until PG_ARENA is full. A lookup that accepted a straddling span
 * would hand the firmware a pointer into the wrong carve.
 *
 * Build: cc -O0 -Wall -Wextra -o test_surf_tables test_surf_tables.c */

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
#include "surf_tables.h"

static void chk(int ok, const char *name)
{
	if (!ok) {
		fails++;
		printf("FAIL %s\n", name);
	}
}

int main(void)
{
	hs_ipc_size = 0x40000;
	hs_heap_size = 0x1000;
	(void)mal_off;
	puts_("");

	/* surf_of: whole-span containment per surface */
	chk(surf_of(HS_POOL_IOVA, 0x100) == 0, "pool span classifies");
	chk(surf_of(HS_POOL_IOVA + HS_POOL_SIZE - 0x10, 0x10) == 0, "pool tail span classifies");
	chk(surf_of(HS_IPC_IOVA, 0x100) == 1, "ipc span classifies");
	chk(surf_of(HS_IPC_IOVA + hs_ipc_size - 0x10, 0x10) == 1, "ipc tail span classifies");
	chk(surf_of(HS_HEAP_IOVA, 0x100) == 2, "heap span classifies");
	chk(surf_of(HS_HEAP_IOVA + hs_heap_size - 0x10, 0x10) == 2, "heap tail span classifies");

	/* refusals: straddles and misses */
	chk(surf_of(HS_POOL_IOVA + HS_POOL_SIZE - 0x10, 0x20) == -1, "span over pool end refused");
	chk(surf_of(HS_POOL_IOVA - 0x10, 0x20) == -1, "span starting before pool refused");
	chk(surf_of(HS_POOL_IOVA + HS_POOL_SIZE, 0x10) == 1, "pool end abuts ipc base");
	chk(surf_of(HS_IPC_IOVA + hs_ipc_size - 0x10, 0x20) == -1, "span over ipc end refused");
	chk(surf_of(HS_IPC_IOVA + hs_ipc_size, 0x10) == -1,
	    "span past ipc live size refused (IPC_MAX reserve does not count)");
	chk(surf_of(HS_IPC_IOVA - 0x10, 0x10) == 0, "ipc base - 0x10 is inside pool");
	chk(surf_of(~0ULL - 0x10, 0x20) == -1, "iova+len wrap must not satisfy a surface bound");
	chk(surf_of(~0ULL - HS_POOL_SIZE, HS_POOL_SIZE + 0x10) == -1, "len over the surface size refuses");
	chk(surf_of(HS_IPC_IOVA + hs_ipc_size + 0x100, 0x10) == -1,
	    "ipc-end to mal-base gap refused");
	chk(surf_of(HS_HEAP_IOVA + hs_heap_size, 0x10) == -1, "span past heap live size refused");
	chk(surf_of(0, 0x10) == -1, "iova 0 refused");
	chk(surf_of(HS_POOL_IOVA, 0) == 0, "zero-length span at base classifies");
	chk(surf_of(HS_POOL_IOVA + HS_POOL_SIZE, 0) == 0, "zero-length span at exact end classifies");

	/* surf_ptr: classified iova -> cpu pointer */
	chk(surf_ptr(0, HS_POOL_IOVA) == hs_pool_mem, "pool base pointer");
	chk(surf_ptr(0, HS_POOL_IOVA + 0x80) == hs_pool_mem + 0x80, "pool offset pointer");
	chk(surf_ptr(1, HS_IPC_IOVA + 0x80) == hs_ipc_mem + 0x80, "ipc offset pointer");
	chk(surf_ptr(2, HS_HEAP_IOVA + 0x80) == hs_heap_mem + 0x80, "heap offset pointer");

	/* fw_ptr: surfaces first, then SHAREDMALLOC carve answers */
	chk(fw_ptr(HS_POOL_IOVA + 0x40, 0x40) == hs_pool_mem + 0x40, "fw_ptr inside pool");
	chk(fw_ptr(~0ULL - 0x10, 0x20) == 0, "fw_ptr wrap must not answer from any region");
	chk(fw_ptr(HS_MAL_IOVA, 0x100) == 0, "no malloc answers yet: carve misses");
	mal_buf_iova[0] = HS_MAL_IOVA;
	mal_buf_size[0] = 0x2000;
	mal_buf_n = 1;
	chk(fw_ptr(HS_MAL_IOVA, 0x100) == hs_mal_mem, "fw_ptr inside malloc answer 0");
	chk(fw_ptr(HS_MAL_IOVA + 0x1000, 0x800) == hs_mal_mem + 0x1000, "fw_ptr mid-answer");
	chk(fw_ptr(HS_MAL_IOVA + 0x1ff0, 0x20) == 0, "span over answer end refused");
	chk(fw_ptr(HS_MAL_IOVA + 0x2000, 0x10) == 0, "span past answer refused");
	chk(fw_ptr(HS_MAL_IOVA + 0x40000, 0x10) == 0, "carve space never malloc'd refuses");
	mal_buf_iova[1] = HS_MAL_IOVA + 0x4000;
	mal_buf_size[1] = 0x1000;
	mal_buf_n = 2;
	chk(fw_ptr(HS_MAL_IOVA + 0x4100, 0x100) == hs_mal_mem + 0x4100, "fw_ptr inside answer 1");
	chk(fw_ptr(HS_MAL_IOVA + 0x1f00, 0x2200) == 0, "span straddling answers 0 and 1 refused");
	/* a cleared answer (FREE) no longer resolves */
	mal_buf_iova[0] = 0;
	chk(fw_ptr(HS_MAL_IOVA, 0x100) == 0, "freed answer no longer resolves");

	/* pg_alloc: bump allocation until the arena is full */
	pg_arena_off = 0;
	chk(pg_alloc(0x100) == pg_arena, "first slice at arena base");
	chk(pg_alloc(0x100) == pg_arena + 0x100, "second slice bumps");
	pg_arena_off = PG_ARENA - 0x100;
	chk(pg_alloc(0x100) == pg_arena + PG_ARENA - 0x100, "last full slice");
	chk(pg_alloc(0x100) == 0, "over-full arena refuses");
	chk(pg_alloc(~0ULL) == 0, "size wrap must not satisfy the arena bound");
	chk(pg_alloc(1) == 0, "even one byte refuses when full");

	printf("test_surf_tables: %d failure(s)\n", fails);
	return fails ? 1 : 0;
}
