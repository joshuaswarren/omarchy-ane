// SPDX-License-Identifier: MIT
/*
 * Matched ABBA timing of ane_tile and ane_untile in two builds of libane.
 * Host only: it opens no device. It needs about 10 MB and a quiet core.
 *
 *   make -C libane libane.so        # in the tree before, and in the one after
 *   cc -O2 -Ilibane -o ane_tile_abba tools/ane_tile_abba.c -ldl
 *   ./ane_tile_abba BEFORE.so AFTER.so fixtures/h13-anec/matvec/program-0.anec ...
 *
 * "send" tiles every input of a program and "read" untiles every output, with
 * the geometry of its header, as pyane_send and pyane_read do for one call. The
 * sweep sends 512 padded rows of each length. Both builds must write the same
 * bytes. The range is the middle 80% of the speedups of the single ABBA rounds.
 */
#include <dlfcn.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "ane.h"

#define ROUNDS 40
#define FIRST_SURFACE 4

typedef void (*copy_fn)(void *, void *, uint64_t, uint64_t, uint64_t, uint64_t,
			uint64_t, uint64_t);

struct build {
	copy_fn copy[2]; /* ane_tile, ane_untile */
};

struct transfer {
	const uint64_t *g;
	uint8_t *data, *tile;
};

static void die(const char *what, const char *detail)
{
	fprintf(stderr, "ane_tile_abba: %s: %s\n", what, detail);
	exit(1);
}

static uint8_t *filled(uint64_t size)
{
	uint8_t *p = malloc(size);

	if (!p)
		die("out of memory", "buffer");
	for (uint64_t i = 0; i < size; i++)
		p[i] = (uint8_t)(i * 31 + i / 251 + 1);
	return p;
}

static struct build load(const char *path)
{
	void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
	struct build b;

	if (!lib)
		die("cannot load", dlerror());
	b.copy[0] = (copy_fn)dlsym(lib, "ane_tile");
	b.copy[1] = (copy_fn)dlsym(lib, "ane_untile");
	if (!b.copy[0] || !b.copy[1])
		die("no ane_tile or ane_untile in", path);
	return b;
}

static double sample(copy_fn copy, const struct transfer *t, int n, long reps)
{
	struct timespec a, b;

	clock_gettime(CLOCK_MONOTONIC, &a);
	for (long r = 0; r < reps; r++)
		for (int i = 0; i < n; i++)
			copy(t[i].data, t[i].tile, t[i].g[0], t[i].g[1],
			     t[i].g[2], t[i].g[3], t[i].g[4], t[i].g[5]);
	clock_gettime(CLOCK_MONOTONIC, &b);
	return ((b.tv_sec - a.tv_sec) * 1e6 + (b.tv_nsec - a.tv_nsec) / 1e3) /
	       reps;
}

static int ascending(const void *a, const void *b)
{
	const double x = *(const double *)a, y = *(const double *)b;

	return (x > y) - (x < y);
}

static void must_match(const struct build *b, int read,
		       const struct transfer *t, const char *name)
{
	const uint64_t *g = t->g;
	const uint64_t size = g[0] * g[1] * (read ? g[2] * g[3] * 2 : g[4]);
	uint8_t *out[2];

	for (int i = 0; i < 2; i++) {
		out[i] = malloc(size);
		if (!out[i])
			die("out of memory", name);
		memset(out[i], 0xaa, size);
		b[i].copy[read](read ? out[i] : t->data,
				read ? t->tile : out[i], g[0], g[1], g[2], g[3],
				g[4], g[5]);
	}
	if (memcmp(out[0], out[1], size))
		die("the two builds write different bytes", name);
	free(out[0]);
	free(out[1]);
}

static void compare(const struct build *b, int read, const char *name,
		    const uint64_t (*g)[6], int n)
{
	double before[2 * ROUNDS], after[2 * ROUNDS], ratio[ROUNDS];
	struct transfer t[TILE_COUNT];
	long reps = 1;

	for (int i = 0; i < n; i++) {
		t[i].g = g[i];
		t[i].data = filled(g[i][0] * g[i][1] * g[i][2] * g[i][3] * 2);
		t[i].tile = filled(g[i][0] * g[i][1] * g[i][4]);
		must_match(b, read, &t[i], name);
	}
	while (sample(b[0].copy[read], t, n, reps) * reps < 1000)
		reps *= 2;
	for (int r = 0; r < ROUNDS; r++) {
		before[2 * r] = sample(b[0].copy[read], t, n, reps);
		after[2 * r] = sample(b[1].copy[read], t, n, reps);
		after[2 * r + 1] = sample(b[1].copy[read], t, n, reps);
		before[2 * r + 1] = sample(b[0].copy[read], t, n, reps);
		ratio[r] = (before[2 * r] + before[2 * r + 1]) /
			   (after[2 * r] + after[2 * r + 1]);
	}
	qsort(before, 2 * ROUNDS, sizeof(double), ascending);
	qsort(after, 2 * ROUNDS, sizeof(double), ascending);
	qsort(ratio, ROUNDS, sizeof(double), ascending);
	printf("| %s | %s | %.3f | %.3f | %.2fx | %.2f to %.2f |\n", name,
	       read ? "read" : "send", before[ROUNDS], after[ROUNDS],
	       before[ROUNDS] / after[ROUNDS], ratio[ROUNDS / 10],
	       ratio[ROUNDS - 1 - ROUNDS / 10]);
	for (int i = 0; i < n; i++) {
		free(t[i].data);
		free(t[i].tile);
	}
}

static void program(const struct build *b, const char *path)
{
	static unsigned char raw[sizeof(struct anec)];
	const struct anec *anec = (const struct anec *)raw;
	uint64_t g[TILE_COUNT][6];
	FILE *f = fopen(path, "rb");
	uint32_t n;

	if (!f || fread(raw, sizeof(raw), 1, f) != 1)
		die("cannot read an ANEC header from", path);
	fclose(f);
	if (!anec->src_count || !anec->dst_count ||
	    anec->src_count > TILE_COUNT || anec->dst_count > TILE_COUNT ||
	    FIRST_SURFACE + anec->src_count + anec->dst_count > TILE_COUNT)
		die("bad surface counts in", path);
	n = anec->src_count + anec->dst_count;
	memcpy(g, raw + offsetof(struct anec, nchw) +
			  FIRST_SURFACE * sizeof(g[0]), n * sizeof(g[0]));
	for (uint32_t i = 0; i < n; i++)
		if (!g[i][0] || !g[i][1] || !g[i][2] || !g[i][3] ||
		    g[i][5] < g[i][3] * 2 || g[i][4] < g[i][2] * g[i][5])
			die("a surface has no fp16 geometry in", path);
	/* The outputs come first in the channel table. */
	compare(b, 0, path, g + anec->dst_count, anec->src_count);
	compare(b, 1, path, g, anec->dst_count);
}

int main(int argc, char **argv)
{
	static const uint64_t widths[] = { 1,	4,   8,	  16,  24,  48,	 80,
					   112, 176, 240, 368, 496, 752, 1008 };
	struct build b[2];

	if (argc < 4)
		die("usage", "BEFORE.so AFTER.so PROGRAM.anec ...");
	b[0] = load(argv[1]);
	b[1] = load(argv[2]);
	printf("| program | transfer | before, us | after, us | speedup | range |\n"
	       "|---|---|---|---|---|---|\n");
	for (int i = 3; i < argc; i++)
		program(b, argv[i]);
	for (size_t i = 0; i < sizeof(widths) / sizeof(widths[0]); i++) {
		const uint64_t row = (widths[i] * 2 / 64 + 1) * 64;
		const uint64_t g[1][6] = { { 1, 64, 8, widths[i], 8 * row,
					     row } };
		char name[64];

		snprintf(name, sizeof(name), "sweep: %d of %d bytes per row",
			 (int)(widths[i] * 2), (int)row);
		compare(b, 0, name, g, 1);
	}
	return 0;
}
