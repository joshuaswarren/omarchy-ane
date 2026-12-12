/* SHAREDMALLOC answer step — the ring is plain memory, the only
 * hardware touch is the doorbell write. Shared by payload.c (rung
 * 5/6's keep-alive answers the firmware's memory requests the way
 * the kernel's keep_alive session does — the kernel notes the
 * firmware waits for its answer with no timeout, so a wrong answer
 * is a forever wait) and test_mal_step.c (host proof of the
 * classification, carve accounting, answer encoding and cursor).
 * The mal_buf bookkeeping lives in surf_tables.h. */

static unsigned int mal_cursor, mal_slots, mal_bit;
static uint64_t *mal_ring;

/* One SHAREDMALLOC answer step, ane_h18_mal_step: read the cursor
 * slot, classify the entry, answer MALLOC from the carve and FREE
 * with a bare ack, ring the ring's doorbell bit, advance the cursor.
 * A refused or malformed entry fails the rung (the kernel stops
 * answering; a blocked firmware shows up as the settle never
 * clearing — both are visible). */
static int mal_poll(void)
{
	uint64_t *slot, hdr, size, mode;
	unsigned int i;

	if (!mal_ring)
		return 0;
	slot = mal_ring + mal_cursor * 8;
	dc_inval(slot, HS_CH_SLOT);
	hdr = slot[0];
	if (hdr & 1)
		return 0;
	size = slot[1];
	mode = slot[2];
	if (!hdr && !size)
		return 0;
	if (!hdr && mode <= 0xffffffffULL) {	/* MALLOC */
		if (size % DART_PGSZ || size > HS_MAL_MAX_SIZE || mal_off + size > HS_MAL_CARVE) {
			put_hex("rung5: fw MALLOC refused, size ", size);
			return -1;
		}
		for (i = 0; i < mal_buf_n; i++)
			if (!mal_buf_iova[i])
				break;
		if (i >= HS_MAL_MAX_BUFS) {
			put_hex("rung5: fw MALLOC refused, bufs ", mal_buf_n);
			return -1;
		}
		mal_buf_iova[i] = HS_MAL_IOVA + mal_off;
		mal_buf_size[i] = size;
		mal_off += size;
		if (i == mal_buf_n)
			mal_buf_n++;
		put_hex("rung5: fw MALLOC size ", size);
		put_hex("rung5:   -> iova ", mal_buf_iova[i]);
		slot[1] = 0;
		slot[2] = i + 1;
		dc_clean(slot, HS_CH_SLOT);
		slot[0] = mal_buf_iova[i] | 1;
		dc_clean(slot, HS_CH_SLOT);
	} else if (!size && !mode) {		/* FREE: hdr is the iova */
		put_hex("rung5: fw FREE ", hdr);
		slot[1] = 0;
		slot[2] = 0;
		dc_clean(slot, HS_CH_SLOT);
		slot[0] = 1;
		dc_clean(slot, HS_CH_SLOT);
		for (i = 0; i < mal_buf_n; i++)
			if (mal_buf_iova[i] == hdr) {
				mal_buf_iova[i] = 0;
				mal_buf_size[i] = 0;
				break;
			}
	} else {
		put_hex("rung5: mal bad entry ", hdr);
		put_hex("rung5: mal bad size ", size);
		put_hex("rung5: mal bad mode ", mode);
		return -1;
	}
	mmio_w32(MBI_DOORBELL, 1U << mal_bit);
	mal_cursor = (mal_cursor + 1) % mal_slots;
	return 1;
}
