/* wG2: how does libane's resident group (ane_resident_group) scale with the number of programs on one fd?
 * Derived from ane-alt.c (receipts/2026-12-17-jwm1-ane-resident-peers). Differences: a group that runs out of
 * free tile slots (-ENOSPC) is reported and the loop still runs, and the line also prints group_rc, each
 * program's linked-handle count (nres) and the first program's own tile count.
 *
 * Original header:
 * what does a program switch cost on the M1 (ABI 1) in-tree driver, and is it the DART remap?
 *
 * usage: ane-alt N mode prog1.anec [prog2.anec ...]
 *   r  repeat prog1 N times (every job names the same buffers)
 *   a  round-robin all programs, each on its own fd (the job's buffer set changes every call)
 *   s  round-robin all programs on ONE fd, nothing extra named (control for the shared fd)
 *   g  round-robin all programs on ONE fd after ane_resident_group() (libane's own linking; needs a libane with it)
 *   k  round-robin all programs on ONE fd; every job also names, in its unused tile slots, every
 *      buffer of the other programs, so the driver's per-job DART set never changes (intervention)
 * Prints wall us/call, the driver's busy_ns/jobs us/job over the same loop, tax = wall - busy, and an
 * FNV-1a digest of every program's output channels after the loop (identical inputs, so any digest
 * difference between modes is a parity failure). */
#define _GNU_SOURCE
#include <errno.h>
#include <glob.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <xf86drm.h>
#include "ane_accel.h"
#include "ane.h"

#define MAXP 16

static int read_stats(unsigned long long *busy, unsigned long long *jobs)
{
	glob_t g;
	FILE *f;
	char k[32];
	unsigned long long v;

	if (glob("/sys/devices/platform/soc/*.ane/ane_stats", 0, NULL, &g))
		return -1;
	f = fopen(g.gl_pathv[0], "r");
	globfree(&g);
	if (!f)
		return -1;
	while (fscanf(f, "%31s %llu", k, &v) == 2) {
		if (!strcmp(k, "busy_ns"))
			*busy = v;
		else if (!strcmp(k, "jobs"))
			*jobs = v;
	}
	fclose(f);
	return 0;
}

static double now_us(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e6 + t.tv_nsec / 1e3;
}

/* The submit libane builds, plus `extra` handles placed in tile slots this program does not use. */
static int submit_keep(struct ane_nn *nn, const uint32_t *extra, int nextra)
{
	struct drm_ane_submit args;
	int bdx, e = 0;

	memset(&args, 0, sizeof(args));
	args.tsk_size = nn->anec.tsk_size;
	args.td_count = nn->anec.td_count;
	args.td_size = nn->anec.td_size;
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
		if (nn->anec.tiles[bdx])
			args.handles[bdx] = nn->chans[bdx].handle;
	for (bdx = 2; bdx < ANE_TILE_COUNT && e < nextra; bdx++)
		if (!args.handles[bdx])
			args.handles[bdx] = extra[e++];
	if (e < nextra)
		return -ENOSPC;
	args.btsp_handle = nn->btsp_chan.handle;
	return ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT, &args) ? -errno : 0;
}

static uint64_t fnv(uint64_t h, const unsigned char *p, uint64_t n)
{
	while (n--)
		h = (h ^ *p++) * 1099511628211ULL;
	return h;
}

int main(int argc, char **argv)
{
	struct ane_nn *nn[MAXP];
	uint32_t extra[MAXP][ANE_TILE_COUNT + 1];
	int nextra[MAXP];
	int n, k, i, bdx, j, mode;
	unsigned long long b0 = 0, b1 = 0, j0 = 0, j1 = 0;
	double t0, t1, wall, busy;
	int grc = 0, own = 0;
	char nres[160] = "";
	uint64_t h = 1469598103934665603ULL, lcg = 12345;

	if (argc < 4)
		return 2;
	n = atoi(argv[1]);
	mode = argv[2][0];
	k = argc - 3;
	if (k > MAXP || (mode != 'r' && mode != 'a' && mode != 'k' && mode != 's' && mode != 'g'))
		return 2;
	for (i = 0; i < k; i++) {
		nn[i] = (mode == 'k' || mode == 's' || mode == 'g') && i ? __ane_init_on(argv[3 + i], nn[0]->fd) : ane_init(argv[3 + i]);
		if (!nn[i]) {
			fprintf(stderr, "init %s failed\n", argv[3 + i]);
			return 3;
		}
		/* identical deterministic inputs in every mode */
		for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
			int is_src = 0;

			for (j = 0; j < (int)nn[i]->anec.src_count; j++)
				is_src |= nn[i]->bind.src[j] == bdx;
			if (is_src && nn[i]->chans[bdx].map)
				for (uint64_t o = 0; o < nn[i]->chans[bdx].size; o++) {
					lcg = lcg * 6364136223846793005ULL + 1442695040888963407ULL;
					((unsigned char *)nn[i]->chans[bdx].map)[o] = (unsigned char)(lcg >> 56);
				}
		}
	}
	if (mode == 'g') {
		grc = ane_resident_group(nn, k);
		if (grc && grc != -ENOSPC) {
			fprintf(stderr, "ane_resident_group failed %d\n", grc);
			return 5;
		}
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
		own += nn[0]->anec.tiles[bdx] != 0;
	for (i = 0; i < k; i++) {
		size_t at = strlen(nres);

		snprintf(nres + at, sizeof(nres) - at, "%s%u", i ? "," : "", (unsigned)nn[i]->nresident);
	}
	if (mode == 'k') {
		for (i = 0; i < k; i++) {
			nextra[i] = 0;
			for (j = 0; j < k; j++) {
				if (j == i)
					continue;
				for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
					if (nn[j]->anec.tiles[bdx])
						extra[i][nextra[i]++] = nn[j]->chans[bdx].handle;
				extra[i][nextra[i]++] = nn[j]->btsp_chan.handle;
			}
		}
	}
#define STEP(i)                                                                                             \
	(mode == 'k' ? submit_keep(nn[i], extra[i], nextra[i]) : ane_exec(nn[i]))
	for (i = 0; i < 20; i++)
		if (STEP(mode == 'r' ? 0 : i % k) < 0) {
			fprintf(stderr, "warmup exec failed\n");
			return 4;
		}
	read_stats(&b0, &j0);
	t0 = now_us();
	for (i = 0; i < n; i++)
		if (STEP(mode == 'r' ? 0 : i % k) < 0) {
			fprintf(stderr, "exec %d failed\n", i);
			return 4;
		}
	t1 = now_us();
	read_stats(&b1, &j1);
	wall = (t1 - t0) / n;
	busy = (double)(b1 - b0) / (double)(j1 - j0) / 1000.0;
	for (i = 0; i < (mode == 'r' ? 1 : k); i++)
		for (j = 0; j < (int)nn[i]->anec.dst_count; j++) {
			bdx = nn[i]->bind.dst[j];
			h = fnv(h, nn[i]->chans[bdx].map, nn[i]->chans[bdx].size);
		}
	printf("%s programs=%d wall_us=%.2f busy_us=%.2f tax_us=%.2f jobs=%llu extra_handles=%d digest=%016llx group_rc=%d own_tiles=%d nres=%s\n",
	       mode == 'r' ? "repeat" : mode == 'a' ? "alternate" : mode == 's' ? "alternate-1fd" : mode == 'g' ? "libane-resident" : "keep-resident", k, wall, busy, wall - busy,
	       j1 - j0, mode == 'k' ? nextra[0] : 0, (unsigned long long)h, grc, own, nres);
	return 0;
}
