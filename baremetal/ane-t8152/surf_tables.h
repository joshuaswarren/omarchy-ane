/* Firmware-surface lookup tables — pure RAM translation, no MMIO.
 * Shared by payload.c (rungs 5 and 6 resolve every iova the
 * firmware is handed into a CPU pointer inside one of these
 * carves) and test_surf_tables.c (host proof of the boundary
 * contract). ane_h18's prog_cpu rule: a span resolves only when it
 * lies wholly inside one surface; anything straddling a boundary
 * or outside every surface returns NULL, so a command or ring can
 * never alias two carves or unmapped space. The SHAREDMALLOC carve
 * gains buffers one MALLOC answer at a time, so fw_ptr consults
 * mal_buf_iova/mal_buf_size as mal_poll fills them. */

__attribute__((aligned(16384)))
static uint8_t hs_pool_mem[HS_POOL_SIZE];
__attribute__((aligned(16384)))
static uint8_t hs_ipc_mem[HS_IPC_MAX];
__attribute__((aligned(16384)))
static uint8_t hs_mal_mem[HS_MAL_CARVE];
__attribute__((aligned(16384)))
static uint8_t hs_heap_mem[HS_HEAP_CARVE];

static uint64_t hs_ipc_size, hs_heap_size, mal_off;
static uint64_t mal_buf_iova[HS_MAL_MAX_BUFS];
static uint64_t mal_buf_size[HS_MAL_MAX_BUFS];	/* for the rung-6 event bounds check */
static unsigned int mal_buf_n;

/* iova -> cpu pointer when the whole span lies inside one surface;
 * which surface is recorded so a ring can be required to sit in the
 * table's own surface (the kernel's rule). */
static int surf_of(uint64_t iova, uint64_t len)
{
	if (iova >= HS_POOL_IOVA && len <= HS_POOL_SIZE &&
	    iova - HS_POOL_IOVA <= HS_POOL_SIZE - len)
		return 0;
	if (iova >= HS_IPC_IOVA && len <= hs_ipc_size &&
	    iova - HS_IPC_IOVA <= hs_ipc_size - len)
		return 1;
	if (iova >= HS_HEAP_IOVA && len <= hs_heap_size &&
	    iova - HS_HEAP_IOVA <= hs_heap_size - len)
		return 2;
	return -1;
}

static uint8_t *surf_ptr(unsigned int s, uint64_t iova)
{
	if (!s)
		return hs_pool_mem + (iova - HS_POOL_IOVA);
	if (s == 1)
		return hs_ipc_mem + (iova - HS_IPC_IOVA);
	return hs_heap_mem + (iova - HS_HEAP_IOVA);
}

/* A cpu pointer for len bytes at a firmware address in any buffer the
 * firmware was given: the handshake surfaces and the SHAREDMALLOC
 * carve (ane_h18_prog_cpu). NULL if the span is not fully inside one
 * surface. */
static uint8_t *fw_ptr(uint64_t iova, uint64_t len)
{
	unsigned int i;
	int s = surf_of(iova, len);

	if (s >= 0)
		return surf_ptr(s, iova);
	for (i = 0; i < mal_buf_n; i++)
		if (mal_buf_iova[i] && iova >= mal_buf_iova[i] &&
		    len <= mal_buf_size[i] &&
		    iova - mal_buf_iova[i] <= mal_buf_size[i] - len)
			return hs_mal_mem + (mal_buf_iova[i] - HS_MAL_IOVA) + (iova - mal_buf_iova[i]);
	return 0;
}

/* The program surfaces: every section and buffer the firmware is
 * handed is a 16 KiB aligned slice of this carve, so the payload
 * never takes a heap. */
__attribute__((aligned(16384)))
static uint8_t pg_arena[PG_ARENA];
static uint64_t pg_arena_off;

static uint8_t *pg_alloc(uint64_t size)
{
	uint8_t *p;

	if (size > PG_ARENA - pg_arena_off)
		return 0;
	p = pg_arena + pg_arena_off;
	pg_arena_off += size;
	return p;
}

/* The channel-table ring descriptor, shared with the channel table
 * (payload.c's ch[]) and the host harness's fake rings. */
struct hs_ring {
	uint64_t *base;		/* cpu pointer into a surface */
	uint64_t iova, slots;
	uint32_t bit, type;
	char name[HS_CH_NAME_LEN];
};
