// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * Chained-exec benchmark: a producer's output tile feeds the next
 * submit's input with zero host copies, versus the classic read-out /
 * send-back staging edge. Two shapes:
 *
 *   ane-chain <prog.anec> [hops] [seed]
 *       self-chain: one nn, dst[0] of hop N borrowed as src[0] of hop
 *       N+1. The dst is double-buffered through BO_INIT'd foreign BOs
 *       (host-mapped at the returned offset) so a submit never reads
 *       the BO it writes.
 *
 *   ane-chain <producer.anec> <consumer.anec> [hops] [seed]
 *       cross-program: a second nn on the same fd (shared GEM
 *       namespace, the LINK precondition); each hop execs the producer
 *       then execs the consumer with src[0] borrowed to the producer's
 *       dst[0] channel handle. dst[0] size must equal src[0] size.
 *
 * Both arms run the identical seeded aux inputs; the chained bytes are
 * identical by construction (same program, deterministic exec), so
 * per-hop dst digests must agree across arms.
 *
 * exit 0 = parity held; 1 = digest mismatch, exec failure, or
 * all-identical digests; 2 = usage/setup.
 */

#define _GNU_SOURCE
#include <asm/types.h>
#include <sys/ioctl.h>
#define DRM_IOCTL_BASE 'd'
#define DRM_COMMAND_BASE 0x40
#define DRM_IOWR(nr, type) _IOWR(DRM_IOCTL_BASE, nr, type)
#include <ane_accel.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#include "ane.h"

#define MAX_CH 8

static uint64_t fnv1a(uint64_t h, const unsigned char *p, size_t n)
{
	const uint64_t *w = (const uint64_t *)p;
	size_t nw = n / sizeof(uint64_t);

	for (size_t i = 0; i < nw; i++) {
		h ^= w[i];
		h *= 1099511628211ULL;
	}
	for (size_t i = nw * sizeof(uint64_t); i < n; i++) {
		h ^= p[i];
		h *= 1099511628211ULL;
	}
	return h;
}

static void ms_now(struct timespec *t)
{
	clock_gettime(CLOCK_MONOTONIC, t);
}

static double ms_since(const struct timespec *t0, const struct timespec *t1)
{
	return (t1->tv_sec - t0->tv_sec) * 1e3 +
	       (t1->tv_nsec - t0->tv_nsec) / 1e6;
}

static void fill_req(unsigned char *p, uint64_t n, uint32_t req, uint64_t seed)
{
	uint64_t s = seed * 6364136223846793005ULL + req;
	uint64_t *w = (uint64_t *)p;
	uint64_t nw = n / sizeof(uint64_t);

	for (uint64_t i = 0; i < nw; i++) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		w[i] = s;
	}
	for (uint64_t i = nw * sizeof(uint64_t); i < n; i++) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		p[i] = (unsigned char)(s >> 33);
	}
}

static int digests_stuck(const uint64_t *digests, uint32_t n)
{
	if (n < 2)
		return 0;
	for (uint32_t r = 1; r < n; r++)
		if (digests[r] != digests[0])
			return 0;
	return 1;
}

/* A spare dst BO for the self-chain double buffer: host-mapped so the
 * digest can read it, borrowed into exec_map as the submit's output. */
struct dbuf {
	uint32_t handle;
	unsigned char *map;
	uint64_t size;
};

static int dbuf_make(struct ane_nn *nn, uint64_t size, struct dbuf *b)
{
	struct drm_ane_bo_init args = { .size = size };

	if (ioctl(nn->fd, DRM_IOCTL_ANE_BO_INIT, &args) < 0)
		return -1;
	b->handle = args.handle;
	b->size = size;
	b->map = mmap(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, nn->fd,
		      args.offset);
	if (b->map == MAP_FAILED) {
		struct drm_ane_bo_free fr = { .handle = b->handle };
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &fr);
		b->handle = 0;
		b->map = NULL;
		return -1;
	}
	return 0;
}

static void dbuf_drop(struct ane_nn *nn, struct dbuf *b)
{
	if (b->map)
		munmap(b->map, b->size);
	if (b->handle) {
		struct drm_ane_bo_free fr = { .handle = b->handle };
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &fr);
	}
	b->handle = 0;
	b->map = NULL;
}

/* ---------------------------------------------------------------- self
 * chain: hop r writes dst into dbuf[r&1] and reads src[0] from
 * dbuf[(r-1)&1]. Hop 0 fills the real src[0] channel instead. */

static int chain_self_staged(struct ane_nn *nn, unsigned char *staging,
			     unsigned char **aux, const uint64_t *src_n,
			     const uint64_t *dst_n, uint32_t nsrc,
			     uint32_t ndst, uint32_t hops, uint64_t seed,
			     uint64_t *digests, double *ms_edge,
			     double *ms_rest)
{
	struct timespec t0, t1;
	double edge = 0, rest = 0;

	for (uint32_t r = 0; r < hops; r++) {
		uint64_t h = 1469598103934665603ULL;

		ms_now(&t0);
		if (r) {
			/* previous output becomes src[0] through the copy edge */
			__ane_send(nn, staging, 0);
		} else {
			fill_req(staging, src_n[0], r, seed);
			__ane_send(nn, staging, 0);
		}
		for (uint32_t i = 1; i < nsrc; i++) {
			fill_req(aux[i], src_n[i], r, seed + i);
			__ane_send(nn, aux[i], i);
		}
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(nn) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		for (uint32_t j = 0; j < ndst; j++) {
			__ane_read(nn, staging, j);
			h = fnv1a(h, staging, dst_n[j]);
		}
		digests[r] = h;
		ms_now(&t1);
		edge += ms_since(&t0, &t1);
	}
	*ms_edge = edge / hops;
	*ms_rest = rest / hops;
	return -1;
}

static int chain_self_zc(struct ane_nn *nn, struct dbuf db[2],
			 unsigned char **src_maps, unsigned char **dst_maps,
			 const uint64_t *src_n, const uint64_t *dst_n,
			 uint32_t nsrc, uint32_t ndst, uint32_t hops,
			 uint64_t seed, uint64_t *digests, double *ms_edge,
			 double *ms_rest)
{
	struct timespec t0, t1;
	double edge = 0, rest = 0;

	for (uint32_t r = 0; r < hops; r++) {
		struct ane_borrow borrows[2];
		uint32_t nborrow = 0;

		ms_now(&t0);
		if (r) {
			/* src[0] <- previous hop's output BO, no copy */
			borrows[nborrow].dir = 0;
			borrows[nborrow].pos = 0;
			borrows[nborrow].bo_handle = db[(r - 1) & 1].handle;
			nborrow++;
		} else {
			fill_req(src_maps[0], src_n[0], r, seed);
		}
		borrows[nborrow].dir = 1;
		borrows[nborrow].pos = 0;
		borrows[nborrow].bo_handle = db[r & 1].handle;
		nborrow++;
		for (uint32_t i = 1; i < nsrc; i++)
			fill_req(src_maps[i], src_n[i], r, seed + i);
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec_map(nn, borrows, nborrow) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		digests[r] = fnv1a(1469598103934665603ULL, db[r & 1].map,
				   dst_n[0]);
		for (uint32_t j = 1; j < ndst; j++)
			digests[r] = fnv1a(digests[r], dst_maps[j], dst_n[j]);
		ms_now(&t1);
		edge += ms_since(&t0, &t1);
	}
	*ms_edge = edge / hops;
	*ms_rest = rest / hops;
	return -1;
}

/* ---------------------------------------------------------------- cross
 * program: hop = exec producer, then exec consumer with src[0] wired to
 * the producer dst[0]. Staged arm copies through a staging buffer. */

static int chain_pair_staged(struct ane_nn *na, struct ane_nn *nb,
			     unsigned char *staging, unsigned char **aux_a,
			     unsigned char **aux_b, const uint64_t *src_na,
			     const uint64_t *src_nb, const uint64_t *dst_nb,
			     uint32_t nsrc_a, uint32_t nsrc_b, uint32_t ndst_b,
			     uint32_t hops, uint64_t seed, uint64_t *digests,
			     double *ms_edge, double *ms_rest)
{
	struct timespec t0, t1;
	double edge = 0, rest = 0;

	for (uint32_t r = 0; r < hops; r++) {
		ms_now(&t0);
		for (uint32_t i = 0; i < nsrc_a; i++) {
			fill_req(aux_a[i], src_na[i], r, seed + i);
			__ane_send(na, aux_a[i], i);
		}
		for (uint32_t i = 1; i < nsrc_b; i++) {
			fill_req(aux_b[i], src_nb[i], r, seed + 64 + i);
			__ane_send(nb, aux_b[i], i);
		}
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(na) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		__ane_read(na, staging, 0);
		__ane_send(nb, staging, 0);
		ms_now(&t1);
		edge += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(nb) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		{
			uint64_t h = 1469598103934665603ULL;
			for (uint32_t j = 0; j < ndst_b; j++) {
				__ane_read(nb, staging, j);
				h = fnv1a(h, staging, dst_nb[j]);
			}
			digests[r] = h;
		}
		ms_now(&t1);
		edge += ms_since(&t0, &t1);
	}
	*ms_edge = edge / hops;
	*ms_rest = rest / hops;
	return -1;
}

static int chain_pair_zc(struct ane_nn *na, struct ane_nn *nb,
			 unsigned char **src_maps_a,
			 unsigned char **src_maps_b, unsigned char **dst_maps_b,
			 const uint64_t *src_na, const uint64_t *src_nb,
			 const uint64_t *dst_nb, uint32_t nsrc_a,
			 uint32_t nsrc_b, uint32_t ndst_b, uint32_t hops,
			 uint64_t seed, uint64_t *digests, double *ms_edge,
			 double *ms_rest)
{
	struct timespec t0, t1;
	double edge = 0, rest = 0;
	uint32_t a_dst_h;

	if (ane_io_handle(na, 1, 0, &a_dst_h) != 0)
		return -2;

	for (uint32_t r = 0; r < hops; r++) {
		struct ane_borrow borrows[1];

		ms_now(&t0);
		for (uint32_t i = 0; i < nsrc_a; i++)
			fill_req(src_maps_a[i], src_na[i], r, seed + i);
		for (uint32_t i = 1; i < nsrc_b; i++)
			fill_req(src_maps_b[i], src_nb[i], r, seed + 64 + i);
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(na) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		borrows[0].dir = 0;
		borrows[0].pos = 0;
		borrows[0].bo_handle = a_dst_h;
		ms_now(&t1);
		edge += ms_since(&t0, &t1); /* the edge itself is free */
		ms_now(&t0);
		if (ane_exec_map(nb, borrows, 1) < 0)
			return (int)r;
		ms_now(&t1);
		rest += ms_since(&t0, &t1);
		ms_now(&t0);
		{
			uint64_t h = 1469598103934665603ULL;
			for (uint32_t j = 0; j < ndst_b; j++)
				h = fnv1a(h, dst_maps_b[j], dst_nb[j]);
			digests[r] = h;
		}
		ms_now(&t1);
		edge += ms_since(&t0, &t1);
	}
	*ms_edge = edge / hops;
	*ms_rest = rest / hops;
	return -1;
}

static int map_all(struct ane_nn *nn, unsigned char **src_maps,
		   unsigned char **dst_maps, uint64_t *src_n, uint64_t *dst_n,
		   uint32_t nsrc, uint32_t ndst)
{
	for (uint32_t i = 0; i < nsrc; i++)
		if (ane_chan_map(nn, 0, i, (void **)&src_maps[i], &src_n[i]))
			return -1;
	for (uint32_t j = 0; j < ndst; j++)
		if (ane_chan_map(nn, 1, j, (void **)&dst_maps[j], &dst_n[j]))
			return -1;
	return 0;
}

int main(int argc, char **argv)
{
	struct ane_nn *na, *nb = NULL;
	unsigned char *sm_a[MAX_CH] = { 0 }, *dm_a[MAX_CH] = { 0 };
	unsigned char *sm_b[MAX_CH] = { 0 }, *dm_b[MAX_CH] = { 0 };
	uint64_t src_na[MAX_CH] = { 0 }, dst_na[MAX_CH] = { 0 };
	uint64_t src_nb[MAX_CH] = { 0 }, dst_nb[MAX_CH] = { 0 };
	uint32_t nsrc_a = 0, ndst_a = 0, nsrc_b = 0, ndst_b = 0, hops = 100;
	uint64_t seed = 1, max_n = 0;
	unsigned char *staging = NULL, *aux_a[MAX_CH] = { 0 },
		      *aux_b[MAX_CH] = { 0 };
	uint64_t *dig_s = NULL, *dig_z = NULL;
	struct dbuf db[2] = { 0 };
	int pair, fail_s = -2, fail_z = -2, ret = 0;
	uint32_t mismatch = 0;
	double edge_s = 0, edge_z = 0, rest_s = 0, rest_z = 0;
	/* ANE_CHAIN_ORDER=zs runs the zero-copy arm first, so a caller can
	 * counterbalance the fixed staged-first order across runs (ABBA). */
	const char *order = getenv("ANE_CHAIN_ORDER");
	int zc_first = order && !strcmp(order, "zs");

	if (argc < 2) {
		fprintf(stderr, "usage: ane-chain <producer.anec> "
				"[consumer.anec] [hops] [seed]\n");
		return 2;
	}
	pair = argc > 2 && strstr(argv[2], ".anec");
	/* ane-chain prog.anec [hops] [seed]
	 * ane-chain prod.anec cons.anec [hops] [seed] */
	{
		int ai = pair ? 3 : 2;
		if (argc > ai)
			hops = (uint32_t)strtoul(argv[ai], NULL, 10);
		if (argc > ai + 1)
			seed = strtoull(argv[ai + 1], NULL, 10);
	}
	if (!hops) {
		fprintf(stderr, "hops must be nonzero\n");
		return 2;
	}

	na = ane_init(argv[1]);
	if (!na) {
		fprintf(stderr, "ane_init failed for %s\n", argv[1]);
		return 2;
	}
	nsrc_a = ane_src_count(na);
	ndst_a = ane_dst_count(na);
	if (!nsrc_a || !ndst_a || nsrc_a > MAX_CH || ndst_a > MAX_CH) {
		fprintf(stderr, "producer channel count out of range\n");
		ret = 2;
		goto out;
	}
	if (pair) {
		nb = __ane_init_on(argv[2], na->fd);
		if (!nb) {
			fprintf(stderr, "consumer init failed (shared fd)\n");
			ret = 2;
			goto out;
		}
		nsrc_b = ane_src_count(nb);
		ndst_b = ane_dst_count(nb);
		if (dst_na[0] == 0) { /* sizes not read yet; check below */
		}
		if (!nsrc_b || !ndst_b || nsrc_b > MAX_CH || ndst_b > MAX_CH) {
			fprintf(stderr, "consumer channel count out of range\n");
			ret = 2;
			goto out;
		}
	} else {
		nb = na;
		nsrc_b = nsrc_a;
		ndst_b = ndst_a;
	}

	if (map_all(na, sm_a, dm_a, src_na, dst_na, nsrc_a, ndst_a)) {
		fprintf(stderr, "producer ane_chan_map failed\n");
		ret = 2;
		goto out;
	}
	if (pair && map_all(nb, sm_b, dm_b, src_nb, dst_nb, nsrc_b, ndst_b)) {
		fprintf(stderr, "consumer ane_chan_map failed\n");
		ret = 2;
		goto out;
	}
	if (!pair)
		for (uint32_t i = 0; i < nsrc_a; i++) {
			src_nb[i] = src_na[i];
			sm_b[i] = sm_a[i];
		}
	if (!pair)
		for (uint32_t j = 0; j < ndst_a; j++) {
			dst_nb[j] = dst_na[j];
			dm_b[j] = dm_a[j];
		}

	/* chained edge: producer dst[0] -> consumer src[0], sizes must match */
	if (dst_na[0] != src_nb[0]) {
		fprintf(stderr, "edge size mismatch: dst[0] %llu vs src[0] "
				"%llu\n", (unsigned long long)dst_na[0],
			(unsigned long long)src_nb[0]);
		ret = 2;
		goto out;
	}
	for (uint32_t i = 0; i < nsrc_a; i++)
		if (src_na[i] > max_n)
			max_n = src_na[i];
	for (uint32_t i = 0; i < nsrc_b; i++)
		if (src_nb[i] > max_n)
			max_n = src_nb[i];
	for (uint32_t j = 0; j < ndst_b; j++)
		if (dst_nb[j] > max_n)
			max_n = dst_nb[j];

	staging = malloc(max_n);
	dig_s = calloc(hops, sizeof(*dig_s));
	dig_z = calloc(hops, sizeof(*dig_z));
	if (!staging || !dig_s || !dig_z) {
		fprintf(stderr, "oom\n");
		ret = 2;
		goto out;
	}
	for (uint32_t i = 0; i < nsrc_a; i++) {
		aux_a[i] = malloc(src_na[i]);
		if (!aux_a[i]) {
			ret = 2;
			goto out;
		}
	}
	if (pair)
		for (uint32_t i = 0; i < nsrc_b; i++) {
			aux_b[i] = malloc(src_nb[i]);
			if (!aux_b[i]) {
				ret = 2;
				goto out;
			}
		}

	printf("chain: %s, %u hops, seed %llu, edge %llu B, order %s\n",
	       pair ? "cross-program" : "self", hops,
	       (unsigned long long)seed, (unsigned long long)dst_na[0],
	       zc_first ? "zc-first" : "staged-first");

	/* warm both programs */
	for (uint32_t i = 0; i < nsrc_a; i++) {
		memset(aux_a[i], 0xa5, src_na[i]);
		__ane_send(na, aux_a[i], i);
	}
	if (pair)
		for (uint32_t i = 0; i < nsrc_b; i++) {
			memset(aux_b[i], 0xa5, src_nb[i]);
			__ane_send(nb, aux_b[i], i);
		}
	if (ane_exec(na) < 0 || (pair && ane_exec(nb) < 0)) {
		fprintf(stderr, "warmup exec failed\n");
		ret = 1;
		goto out;
	}

	if (!pair) {
		if (dbuf_make(na, dst_na[0], &db[0]) ||
		    dbuf_make(na, dst_na[0], &db[1])) {
			fprintf(stderr, "dst double buffers unavailable\n");
			ret = 2;
			goto out;
		}
		if (zc_first) {
			fail_z = chain_self_zc(na, db, sm_a, dm_a, src_na,
					       dst_na, nsrc_a, ndst_a, hops,
					       seed, dig_z, &edge_z, &rest_z);
			fail_s = chain_self_staged(na, staging, aux_a, src_na,
						   dst_na, nsrc_a, ndst_a, hops,
						   seed, dig_s, &edge_s,
						   &rest_s);
		} else {
			fail_s = chain_self_staged(na, staging, aux_a, src_na,
						   dst_na, nsrc_a, ndst_a, hops,
						   seed, dig_s, &edge_s,
						   &rest_s);
			fail_z = chain_self_zc(na, db, sm_a, dm_a, src_na,
					       dst_na, nsrc_a, ndst_a, hops,
					       seed, dig_z, &edge_z, &rest_z);
		}
	} else {
		if (zc_first) {
			fail_z = chain_pair_zc(na, nb, sm_a, sm_b, dm_b,
					       src_na, src_nb, dst_nb, nsrc_a,
					       nsrc_b, ndst_b, hops, seed, dig_z,
					       &edge_z, &rest_z);
			fail_s = chain_pair_staged(na, nb, staging, aux_a, aux_b,
						   src_na, src_nb, dst_nb,
						   nsrc_a, nsrc_b, ndst_b, hops,
						   seed, dig_s, &edge_s,
						   &rest_s);
		} else {
			fail_s = chain_pair_staged(na, nb, staging, aux_a, aux_b,
						   src_na, src_nb, dst_nb,
						   nsrc_a, nsrc_b, ndst_b, hops,
						   seed, dig_s, &edge_s,
						   &rest_s);
			fail_z = chain_pair_zc(na, nb, sm_a, sm_b, dm_b,
					       src_na, src_nb, dst_nb, nsrc_a,
					       nsrc_b, ndst_b, hops, seed, dig_z,
					       &edge_z, &rest_z);
		}
	}
	if (fail_s >= 0 || fail_z >= 0) {
		if (fail_s >= 0)
			fprintf(stderr, "staged: exec failed at hop %d\n",
				fail_s);
		if (fail_z >= 0)
			fprintf(stderr, "zc: exec failed at hop %d\n", fail_z);
		ret = 1;
		goto out;
	}
	if (fail_s != -1 || fail_z != -1) {
		fprintf(stderr, "arm unavailable (staged %d, zc %d)\n", fail_s,
			fail_z);
		ret = 2;
		goto out;
	}

	for (uint32_t r = 0; r < hops; r++)
		if (dig_s[r] != dig_z[r])
			mismatch++;

	printf("staged:   %.3f ms/hop (edge %.3f + rest %.3f)\n",
	       edge_s + rest_s, edge_s, rest_s);
	printf("zero-copy:%.3f ms/hop (edge %.3f + rest %.3f)\n",
	       edge_z + rest_z, edge_z, rest_z);
	printf("delta: %.3f ms/hop (%.1f%%)\n",
	       edge_s + rest_s - edge_z - rest_z,
	       (edge_s + rest_s) > 0
		   ? (edge_s + rest_s - edge_z - rest_z) * 100.0 /
			 (edge_s + rest_s)
		   : 0.0);
	printf("parity: %u/%u digests equal\n", hops - mismatch, hops);

	if (digests_stuck(dig_s, hops) || digests_stuck(dig_z, hops)) {
		printf("STUCK: digests identical across %u hops\n", hops);
		ret = 1;
		goto out;
	}

out:
	for (uint32_t i = 0; i < nsrc_a && i < MAX_CH; i++)
		free(aux_a[i]);
	for (uint32_t i = 0; i < nsrc_b && i < MAX_CH && pair; i++)
		free(aux_b[i]);
	free(staging);
	free(dig_s);
	free(dig_z);
	dbuf_drop(na, &db[0]);
	dbuf_drop(na, &db[1]);
	if (nb && nb != na)
		ane_free(nb);
	ane_free(na);
	if (ret)
		return ret;
	return mismatch ? 1 : 0;
}
