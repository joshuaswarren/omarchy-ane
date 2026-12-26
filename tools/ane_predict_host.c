// SPDX-License-Identifier: MIT
/*
 * libane_python.so without a device, for tools/ane_predict_abba.py: the real
 * ane_tile and ane_untile on ordinary memory, and an exec that does nothing.
 *
 *   make -C libane libane.so
 *   cc -O2 -shared -fPIC -Ilibane -o predict_host.so tools/ane_predict_host.c \
 *      -Llibane -l:libane.so -Wl,-rpath,$PWD/libane
 */
#include <stdio.h>
#include <stdlib.h>

#include "ane.h"

struct host {
	struct anec *anec;
	uint8_t *surface[TILE_COUNT];
};

/* The outputs come first in the channel table. */
#define DST(h, i) (4 + (i))
#define SRC(h, i) (4 + (h)->anec->dst_count + (i))
#define GEOMETRY(g) (g)[0], (g)[1], (g)[2], (g)[3], (g)[4], (g)[5]

void *pyane_init(char *path, int dev_id)
{
	struct host *h = calloc(1, sizeof(*h));
	FILE *f = fopen(path, "rb");

	(void)dev_id;
	if (!h || !f || !(h->anec = malloc(sizeof(*h->anec))) ||
	    fread(h->anec, sizeof(*h->anec), 1, f) != 1)
		return NULL;
	fclose(f);
	for (uint32_t c = 4; c < SRC(h, h->anec->src_count); c++) {
		const uint64_t size = h->anec->nchw[c][0] * h->anec->nchw[c][1] *
				      h->anec->nchw[c][4];

		if (!(h->surface[c] = malloc(size)))
			return NULL;
		for (uint64_t i = 0; i < size; i++)
			h->surface[c][i] = (uint8_t)(i * 31 + i / 251 + 1);
	}
	return h;
}

void pyane_free(void *h)
{
	(void)h; /* the process ends here */
}

int pyane_exec(void *h)
{
	(void)h;
	return 0;
}

const void *host_input(struct host *h, uint32_t i)
{
	return h->surface[SRC(h, i)];
}

// clang-format off
#define ARGS void *x0, void *x1, void *x2, void *x3, void *x4, void *x5, void *x6, void *x7, void *x8, void *x9, void *x10, void *x11, void *x12, void *x13, void *x14, void *x15, void *x16, void *x17, void *x18, void *x19, void *x20, void *x21, void *x22, void *x23, void *x24, void *x25, void *x26, void *x27, void *x28, void *x29, void *x30, void *x31
#define LIST { x0, x1, x2, x3, x4, x5, x6, x7, x8, x9, x10, x11, x12, x13, x14, x15, x16, x17, x18, x19, x20, x21, x22, x23, x24, x25, x26, x27, x28, x29, x30, x31 }
// clang-format on

int pyane_send(struct host *h, ARGS)
{
	void *xs[TILE_COUNT] = LIST;

	for (uint32_t i = 0; i < h->anec->src_count; i++)
		ane_tile(xs[i], h->surface[SRC(h, i)],
			 GEOMETRY(h->anec->nchw[SRC(h, i)]));
	return 0;
}

int pyane_read(struct host *h, ARGS)
{
	void *xs[TILE_COUNT] = LIST;

	for (uint32_t i = 0; i < h->anec->dst_count; i++)
		ane_untile(xs[i], h->surface[DST(h, i)],
			   GEOMETRY(h->anec->nchw[DST(h, i)]));
	return 0;
}
