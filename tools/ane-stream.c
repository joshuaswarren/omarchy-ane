// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * Persistent-worker stream benchmark: one resident nn whose ane_chan_map
 * DMA surfaces stay mapped across the whole request stream, versus the
 * classic per-request copy path (__ane_send/__ane_read through an
 * intermediate buffer), versus a double-buffered pipeline: a second set
 * of per-channel BOs (created with BO_INIT and host-mapped through the
 * returned offset) borrowed into each submit through ane_exec_map, so a
 * fill thread writes the next request's surfaces while the exec thread
 * waits inside the synchronous ABI-1 submit of the current one. All
 * arms run the identical seeded request stream through the same
 * program; per-request wall ms and a per-request output digest come
 * out of the same process, so the A/B shares contention and the parity
 * check is direct.
 *
 * usage: ane-stream <model.anec> [requests] [seed]
 * exit 0 = parity held; 1 = any digest mismatch, exec failure, or
 * all-identical digests (a stuck output surface); 2 = usage/setup.
 */

#define _GNU_SOURCE
#include <asm/types.h>
#include <sys/ioctl.h>
#define DRM_IOCTL_BASE 'd'
#define DRM_COMMAND_BASE 0x40
#define DRM_IOWR(nr, type) _IOWR(DRM_IOCTL_BASE, nr, type)
#include <ane_accel.h>
#include <errno.h>
#include <pthread.h>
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

/* ANE_STNP_FILL: stream the fill with non-temporal stores so the
 * fill thread stops competing for the cache lines the ANE exec's
 * DMA reads; measured in the pipeline-vs-zc contention analysis
 * (scratch/main/cards/w73-ane-pipeline-contention.md). */
#if defined(__aarch64__) && defined(ANE_STNP_FILL)
	for (uint64_t i = 0; i + 1 < nw; i += 2) {
		uint64_t a, b;

		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		a = s;
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		b = s;
		__asm__ volatile("stnp %0, %1, [%2]"
				 :: "r"(a), "r"(b), "r"(w + i)
				 : "memory");
	}
	if (nw & 1) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		w[nw - 1] = s;
	}
	__asm__ volatile("dsb st" ::: "memory");
#else
	for (uint64_t i = 0; i < nw; i++) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		w[i] = s;
	}
#endif
	for (uint64_t i = nw * sizeof(uint64_t); i < n; i++) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		p[i] = (unsigned char)(s >> 33);
	}
}

/* One digest over every dst surface, in order. */
static uint64_t digest_dsts(unsigned char **maps, const uint64_t *n,
			    uint32_t ndst)
{
	uint64_t h = 1469598103934665603ULL;
	for (uint32_t j = 0; j < ndst; j++)
		h = fnv1a(h, maps[j], n[j]);
	return h;
}

struct phases {
	double fill, send, exec, read; /* ms/request */
};

/* Returns -1, or the request index of the first failed ane_exec. */
static int run_classic(struct ane_nn *nn, unsigned char **staging,
		       unsigned char *sink, const uint64_t *src_n,
		       const uint64_t *dst_n, uint32_t nsrc, uint32_t ndst,
		       uint32_t requests, uint64_t seed, uint64_t *digests,
		       double *ms_req, double *ms_fill, struct phases *ph)
{
	struct timespec t0, t1;
	double fill = 0, send = 0, exec = 0, rd = 0;

	for (uint32_t r = 0; r < requests; r++) {
		ms_now(&t0);
		for (uint32_t i = 0; i < nsrc; i++)
			fill_req(staging[i], src_n[i], r, seed + i);
		ms_now(&t1);
		fill += ms_since(&t0, &t1);
		ms_now(&t0);
		for (uint32_t i = 0; i < nsrc; i++)
			__ane_send(nn, staging[i], i);
		ms_now(&t1);
		send += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(nn) < 0)
			return (int)r;
		ms_now(&t1);
		exec += ms_since(&t0, &t1);
		ms_now(&t0);
		{
			uint64_t h = 1469598103934665603ULL;
			for (uint32_t j = 0; j < ndst; j++) {
				__ane_read(nn, sink, j);
				h = fnv1a(h, sink, dst_n[j]);
			}
			digests[r] = h;
		}
		ms_now(&t1);
		rd += ms_since(&t0, &t1);
	}
	/* Fill + send + exec + read, matching the zero-copy and pipeline
	 * arms' walls so the delta compares the same work. */
	*ms_req = (fill + send + exec + rd) / requests;
	*ms_fill = fill / requests;
	ph->fill = fill / requests;
	ph->send = send / requests;
	ph->exec = exec / requests;
	ph->read = rd / requests;
	return -1;
}

static int run_zero_copy(struct ane_nn *nn, unsigned char **src_maps,
			 unsigned char **dst_maps, const uint64_t *src_n,
			 const uint64_t *dst_n, uint32_t nsrc, uint32_t ndst,
			 uint32_t requests, uint64_t seed, uint64_t *digests,
			 double *ms_req, double *ms_fill, struct phases *ph)
{
	struct timespec t0, t1;
	double fill = 0, exec = 0, rd = 0;

	for (uint32_t r = 0; r < requests; r++) {
		ms_now(&t0);
		for (uint32_t i = 0; i < nsrc; i++)
			fill_req(src_maps[i], src_n[i], r, seed + i);
		ms_now(&t1);
		fill += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(nn) < 0)
			return (int)r;
		ms_now(&t1);
		exec += ms_since(&t0, &t1);
		ms_now(&t0);
		digests[r] = digest_dsts(dst_maps, dst_n, ndst);
		ms_now(&t1);
		rd += ms_since(&t0, &t1);
	}
	/* The wall covers fill + exec + digest, the same work the pipeline
	 * arm's wall covers (its fill is overlapped). Earlier builds
	 * excluded fill here and made the pipeline arm look like a
	 * regression when it was hiding the fill inside its wall. */
	*ms_req = (fill + exec + rd) / requests;
	*ms_fill = fill / requests;
	ph->fill = fill / requests;
	ph->send = 0;
	ph->exec = exec / requests;
	ph->read = rd / requests;
	return -1;
}

/* A spare per-channel BO, host-mapped via the BO_INIT offset, borrowed
 * into a submit through ane_exec_map. */
struct extra_bo {
	uint32_t handle;
	unsigned char *map;
};

static int extra_bo_make(struct ane_nn *nn, uint64_t size, struct extra_bo *b)
{
	struct drm_ane_bo_init args = { .size = size };

	if (ioctl(nn->fd, DRM_IOCTL_ANE_BO_INIT, &args) < 0)
		return -1;
	b->handle = args.handle;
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

static void extra_bo_drop(struct ane_nn *nn, struct extra_bo *b,
			  uint64_t size)
{
	if (b->map)
		munmap(b->map, size);
	if (b->handle) {
		struct drm_ane_bo_free fr = { .handle = b->handle };
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &fr);
	}
	b->map = NULL;
	b->handle = 0;
}

/* One pipeline buffer set: every src/dst channel backed by an extra_bo
 * and borrowed into the set's exec_map submit. state: 0 = free (fill
 * may write), 1 = ready (exec+digest may run). */
struct pipe_set {
	struct extra_bo srcs[MAX_CH], dsts[MAX_CH];
	struct ane_borrow borrows[2 * MAX_CH];
	uint32_t nborrow;
	int state;
	pthread_mutex_t mu;
	pthread_cond_t cv;
};

#define PIPE_NSETS 3
struct pipe_ctx {
	struct ane_nn *nn;
	struct pipe_set sets[PIPE_NSETS];
	uint32_t nsrc, ndst;
	const uint64_t *src_n, *dst_n;
	uint64_t seed, requests;
	double fill_ms, exec_ms, read_ms;
	int stop; /* __atomic-accessed: written by the exec side, read by the
			   * fill side; volatile is not inter-thread sync. */
};

static int pipe_stopped(const struct pipe_ctx *c)
{
	return __atomic_load_n(&c->stop, __ATOMIC_ACQUIRE);
}

static void pipe_stop(struct pipe_ctx *c)
{
	__atomic_store_n(&c->stop, 1, __ATOMIC_RELEASE);
}

static void *pipe_fill(void *arg)
{
	struct pipe_ctx *c = arg;
	struct timespec t0, t1;

	for (uint32_t r = 0; r < c->requests; r++) {
		struct pipe_set *s = &c->sets[r % PIPE_NSETS];
		pthread_mutex_lock(&s->mu);
		while (s->state != 0 && !pipe_stopped(c))
			pthread_cond_wait(&s->cv, &s->mu);
		pthread_mutex_unlock(&s->mu);
		if (pipe_stopped(c))
			break;
		ms_now(&t0);
		for (uint32_t i = 0; i < c->nsrc; i++)
			fill_req(s->srcs[i].map, c->src_n[i], r, c->seed + i);
		ms_now(&t1);
		c->fill_ms += ms_since(&t0, &t1);
		pthread_mutex_lock(&s->mu);
		s->state = 1;
		pthread_cond_broadcast(&s->cv);
		pthread_mutex_unlock(&s->mu);
	}
	return NULL;
}

/* -1 = clean, >=0 = request index of the failed exec, -2 = arm unavailable. */
static int run_pipeline(struct pipe_ctx *c, uint64_t *digests,
			double *ms_req, double *ms_fill)
{
	struct timespec t0, t1;
	pthread_t th;
	double wall0, wall1;

	if (pthread_create(&th, NULL, pipe_fill, c) != 0)
		return -2;
	ms_now(&t0);
	wall0 = t0.tv_sec * 1e3 + t0.tv_nsec / 1e6;
	for (uint32_t r = 0; r < c->requests; r++) {
		struct pipe_set *s = &c->sets[r % PIPE_NSETS];
		pthread_mutex_lock(&s->mu);
		while (s->state != 1 && !pipe_stopped(c))
			pthread_cond_wait(&s->cv, &s->mu);
		pthread_mutex_unlock(&s->mu);
		if (pipe_stopped(c))
			break;
		ms_now(&t0);
		if (ane_exec_map(c->nn, s->borrows, s->nborrow) < 0) {
			pipe_stop(c);
			for (int k = 0; k < PIPE_NSETS; k++) {
				pthread_mutex_lock(&c->sets[k].mu);
				c->sets[k].state = 0;
				pthread_cond_broadcast(&c->sets[k].cv);
				pthread_mutex_unlock(&c->sets[k].mu);
			}
			pthread_join(th, NULL);
			return (int)r;
		}
		ms_now(&t1);
		c->exec_ms += ms_since(&t0, &t1);
		ms_now(&t0);
		{
			unsigned char *dm[MAX_CH];
			for (uint32_t j = 0; j < c->ndst; j++)
				dm[j] = s->dsts[j].map;
			digests[r] = digest_dsts(dm, c->dst_n, c->ndst);
		}
		ms_now(&t1);
		c->read_ms += ms_since(&t0, &t1);
		pthread_mutex_lock(&s->mu);
		s->state = 0;
		pthread_cond_broadcast(&s->cv);
		pthread_mutex_unlock(&s->mu);
	}
	pthread_join(th, NULL);
	ms_now(&t1);
	wall1 = t1.tv_sec * 1e3 + t1.tv_nsec / 1e6;
	*ms_req = (wall1 - wall0) / c->requests;
	*ms_fill = c->fill_ms / c->requests;
	return -1;
}

/* Three-stage pipeline: a dedicated exec thread submits each filled set
 * while a third thread digests the previous output - read(N-1) hides
 * behind exec(N). Each set cycles free -> filled -> exec'd -> free. */
static void *pipe_exec(void *arg)
{
	struct pipe_ctx *c = arg;
	struct timespec t0, t1;

	for (uint32_t r = 0; r < c->requests; r++) {
		struct pipe_set *s = &c->sets[r % PIPE_NSETS];
		pthread_mutex_lock(&s->mu);
		while (s->state != 1 && !pipe_stopped(c))
			pthread_cond_wait(&s->cv, &s->mu);
		pthread_mutex_unlock(&s->mu);
		if (pipe_stopped(c))
			return (void *)(intptr_t)r;
		ms_now(&t0);
		if (ane_exec_map(c->nn, s->borrows, s->nborrow) < 0) {
			pipe_stop(c);
			for (int k = 0; k < PIPE_NSETS; k++) {
				pthread_mutex_lock(&c->sets[k].mu);
				pthread_cond_broadcast(&c->sets[k].cv);
				pthread_mutex_unlock(&c->sets[k].mu);
			}
			return (void *)(intptr_t)r;
		}
		ms_now(&t1);
		c->exec_ms += ms_since(&t0, &t1);
		pthread_mutex_lock(&s->mu);
		s->state = 2;
		pthread_cond_broadcast(&s->cv);
		pthread_mutex_unlock(&s->mu);
	}
	return NULL;
}

/* -1 = clean, >=0 = request index of the failed exec, -2 = arm unavailable. */
static int run_deep(struct pipe_ctx *c, uint64_t *digests,
		    double *ms_req, double *ms_fill)
{
	struct timespec t0, t1;
	pthread_t tf, te;
	void *erc = NULL;
	double wall0, wall1;

	if (pthread_create(&tf, NULL, pipe_fill, c) != 0)
		return -2;
	if (pthread_create(&te, NULL, pipe_exec, c) != 0) {
		pipe_stop(c);
		pthread_join(tf, NULL);
		return -2;
	}
	ms_now(&t0);
	wall0 = t0.tv_sec * 1e3 + t0.tv_nsec / 1e6;
	for (uint32_t r = 0; r < c->requests; r++) {
		struct pipe_set *s = &c->sets[r % PIPE_NSETS];
		pthread_mutex_lock(&s->mu);
		while (s->state != 2 && !pipe_stopped(c))
			pthread_cond_wait(&s->cv, &s->mu);
		pthread_mutex_unlock(&s->mu);
		if (pipe_stopped(c))
			break;
		ms_now(&t0);
		{
			unsigned char *dm[MAX_CH];
			for (uint32_t j = 0; j < c->ndst; j++)
				dm[j] = s->dsts[j].map;
			digests[r] = digest_dsts(dm, c->dst_n, c->ndst);
		}
		ms_now(&t1);
		c->read_ms += ms_since(&t0, &t1);
		pthread_mutex_lock(&s->mu);
		s->state = 0;
		pthread_cond_broadcast(&s->cv);
		pthread_mutex_unlock(&s->mu);
	}
	pthread_join(tf, NULL);
	pthread_join(te, &erc);
	if (erc) {
		pipe_stop(c);
		for (int k = 0; k < PIPE_NSETS; k++) {
			pthread_mutex_lock(&c->sets[k].mu);
			c->sets[k].state = 0;
			pthread_cond_broadcast(&c->sets[k].cv);
			pthread_mutex_unlock(&c->sets[k].mu);
		}
		return (int)(intptr_t)erc;
	}
	ms_now(&t1);
	wall1 = t1.tv_sec * 1e3 + t1.tv_nsec / 1e6;
	*ms_req = (wall1 - wall0) / c->requests;
	*ms_fill = c->fill_ms / c->requests;
	return -1;
}

/* Allocate both pipeline buffer sets and build each set's borrow list.
 * Returns 0 when every channel got a double buffer. */
static int pipe_setup(struct ane_nn *nn, struct pipe_ctx *c)
{
	for (int s = 0; s < PIPE_NSETS; s++) {
		struct pipe_set *set = &c->sets[s];
		pthread_mutex_init(&set->mu, NULL);
		pthread_cond_init(&set->cv, NULL);
		set->nborrow = 0;
		for (uint32_t i = 0; i < c->nsrc; i++) {
			if (extra_bo_make(nn, c->src_n[i], &set->srcs[i]))
				return -1;
			set->borrows[set->nborrow].dir = 0;
			set->borrows[set->nborrow].pos = i;
			set->borrows[set->nborrow].bo_handle =
				set->srcs[i].handle;
			set->nborrow++;
		}
		for (uint32_t j = 0; j < c->ndst; j++) {
			if (extra_bo_make(nn, c->dst_n[j], &set->dsts[j]))
				return -1;
			set->borrows[set->nborrow].dir = 1;
			set->borrows[set->nborrow].pos = j;
			set->borrows[set->nborrow].bo_handle =
				set->dsts[j].handle;
			set->nborrow++;
		}
	}
	return 0;
}

static void pipe_teardown(struct ane_nn *nn, struct pipe_ctx *c)
{
	for (int s = 0; s < PIPE_NSETS; s++) {
		struct pipe_set *set = &c->sets[s];
		for (uint32_t i = 0; i < c->nsrc; i++)
			extra_bo_drop(nn, &set->srcs[i], c->src_n[i]);
		for (uint32_t j = 0; j < c->ndst; j++)
			extra_bo_drop(nn, &set->dsts[j], c->dst_n[j]);
	}
}

/* A stuck output surface digests identically on every request; parity on
 * that is vacuous. Distinct seeded inputs must produce varying digests. */
static int digests_stuck(const uint64_t *digests, uint32_t requests)
{
	if (requests < 2)
		return 0;
	for (uint32_t r = 1; r < requests; r++)
		if (digests[r] != digests[0])
			return 0;
	return 1;
}

/* Map every src/dst channel of nn into maps[]/sizes[]; returns 0. */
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
	struct ane_nn *nn;
	unsigned char *src_maps[MAX_CH] = { 0 }, *dst_maps[MAX_CH] = { 0 };
	uint64_t src_n[MAX_CH] = { 0 }, dst_n[MAX_CH] = { 0 };
	uint32_t nsrc = 0, ndst = 0, requests = 200;
	uint64_t seed = 1, max_dst = 0;
	unsigned char *staging[MAX_CH] = { 0 }, *sink = NULL;
	uint64_t *dig_c = NULL, *dig_z = NULL, *dig_p = NULL, *dig_d = NULL;
	double ms_c = 0, ms_z = 0, ms_p = 0, ms_d = 0;
	double fill_c = 0, fill_z = 0, fill_p = 0, fill_d = 0;
	double dexec = 0, dread = 0, pexec = 0, pread = 0;
	struct phases ph_c = { 0 }, ph_z = { 0 };
	uint32_t mismatch_c = 0, mismatch_p = 0, mismatch_d = 0;
	struct pipe_ctx pc;
	const char *order;
	int pipe_up = 0, fail_c = -2, fail_z = -2, fail_p = -2, fail_d = -2;
	int ret = 0;

	if (argc < 2) {
		fprintf(stderr, "usage: ane-stream <model.anec> [requests] [seed] [order=czp]\n");
		return 2;
	}
	if (argc > 2)
		requests = (uint32_t)strtoul(argv[2], NULL, 10);
	if (argc > 3)
		seed = strtoull(argv[3], NULL, 10);
	if (!requests) {
		fprintf(stderr, "requests must be nonzero\n");
		return 2;
	}
	/* Optional arm order (permutation of c/z/p) for interleaved ABBA:
	 * run czp then pzc so thermal drift hits both orders equally. */
		order = (argc > 4) ? argv[4] : "czp";
	if (strlen(order) != 3 || strchr("czpd", order[0]) == NULL ||
	    strchr("czpd", order[1]) == NULL ||
	    strchr("czpd", order[2]) == NULL || order[0] == order[1] ||
	    order[0] == order[2] || order[1] == order[2]) {
		fprintf(stderr, "order must be 3 distinct letters from czpd\n");
		return 2;
	}

	nn = ane_init(argv[1]);
	if (!nn) {
		fprintf(stderr, "ane_init failed for %s\n", argv[1]);
		return 2;
	}
	nsrc = ane_src_count(nn);
	ndst = ane_dst_count(nn);
	if (!nsrc || !ndst || nsrc > MAX_CH || ndst > MAX_CH) {
		fprintf(stderr, "channel count %u/%u out of range\n", nsrc, ndst);
		ane_free(nn);
		return 2;
	}
	if (map_all(nn, src_maps, dst_maps, src_n, dst_n, nsrc, ndst)) {
		fprintf(stderr, "ane_chan_map failed\n");
		ane_free(nn);
		return 2;
	}
	for (uint32_t j = 0; j < ndst; j++)
		if (dst_n[j] > max_dst)
			max_dst = dst_n[j];

	sink = malloc(max_dst);
	dig_c = calloc(requests, sizeof(*dig_c));
	dig_z = calloc(requests, sizeof(*dig_z));
	dig_p = calloc(requests, sizeof(*dig_p));
	dig_d = calloc(requests, sizeof(*dig_d));
	if (!sink || !dig_c || !dig_z || !dig_p || !dig_d) {
		fprintf(stderr, "oom\n");
		ret = 2;
		goto out;
	}
	for (uint32_t i = 0; i < nsrc; i++) {
		staging[i] = malloc(src_n[i]);
		if (!staging[i]) {
			fprintf(stderr, "oom\n");
			ret = 2;
			goto out;
		}
	}

	printf("stream: %u requests, %u srcs, %u dsts, seed %llu, order %s\n",
	       requests, nsrc, ndst, (unsigned long long)seed, order);
	for (uint32_t i = 0; i < nsrc; i++)
		printf("  src[%u] %llu B\n", i, (unsigned long long)src_n[i]);
	for (uint32_t j = 0; j < ndst; j++)
		printf("  dst[%u] %llu B\n", j, (unsigned long long)dst_n[j]);

	/* Double-buffered foreign BOs for the pipeline arm. A fixture too
	 * big for the remaining ANE space just skips the arm. */
	memset(&pc, 0, sizeof(pc));
	pc.nsrc = nsrc;
	pc.ndst = ndst;
	pc.src_n = src_n;
	pc.dst_n = dst_n;
	pc.seed = seed;
	pc.requests = requests;
	pc.nn = nn;
	if (pipe_setup(nn, &pc) == 0) {
		pipe_up = 1;
	} else {
		pipe_teardown(nn, &pc);
		fprintf(stderr, "pipeline: spare BOs unavailable, arm skipped\n");
	}

	/* Warm the program once so every arm sees the same state. */
	for (uint32_t i = 0; i < nsrc; i++) {
		memset(staging[i], 0xa5, src_n[i]);
		__ane_send(nn, staging[i], i);
	}
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "ane_exec failed in warmup\n");
		ret = 1;
		goto out;
	}

	for (int i = 0; i < 3; i++) {
		switch (order[i]) {
		case 'c':
			fail_c = run_classic(nn, staging, sink, src_n, dst_n,
					     nsrc, ndst, requests, seed, dig_c,
					     &ms_c, &fill_c, &ph_c);
			break;
		case 'z':
			fail_z = run_zero_copy(nn, src_maps, dst_maps, src_n,
					       dst_n, nsrc, ndst, requests, seed,
					       dig_z, &ms_z, &fill_z, &ph_z);
			break;
		case 'p':
			pc.exec_ms = pc.read_ms = pc.fill_ms = 0;
			if (pipe_up) {
				fail_p = run_pipeline(&pc, dig_p, &ms_p,
						      &fill_p);
				pexec = pc.exec_ms / requests;
				pread = pc.read_ms / requests;
			}
			break;
		case 'd':
			pc.exec_ms = pc.read_ms = pc.fill_ms = 0;
			if (pipe_up) {
				fail_d = run_deep(&pc, dig_d, &ms_d,
						  &fill_d);
				dexec = pc.exec_ms / requests;
				dread = pc.read_ms / requests;
			}
			break;
		}
		}
		if (fail_c >= 0 || fail_z >= 0 || fail_p >= 0 || fail_d >= 0) {
		if (fail_c >= 0)
			fprintf(stderr, "classic: ane_exec failed at request %d\n",
				fail_c);
		if (fail_z >= 0)
			fprintf(stderr, "zero-copy: ane_exec failed at request %d\n",
				fail_z);
		if (fail_p >= 0)
			fprintf(stderr, "pipeline: ane_exec_map failed at request %d\n",
				fail_p);
		if (fail_d >= 0)
			fprintf(stderr, "pipe3: ane_exec_map failed at request %d\n",
				fail_d);
		ret = 1;
		goto out;
	}

	for (uint32_t r = 0; r < requests; r++) {
		if (fail_c == -1 && fail_z == -1 && dig_c[r] != dig_z[r])
			mismatch_c++;
		if (fail_p == -1 && dig_z[r] != dig_p[r])
			mismatch_p++;
		if (fail_d == -1 && dig_z[r] != dig_d[r])
			mismatch_d++;
	}

	if (fail_c == -1 && fail_z == -1)
		printf("classic:   %.3f ms/request (fill %.3f + send %.3f + "
		       "exec %.3f + read %.3f)\n",
		       ms_c, ph_c.fill, ph_c.send, ph_c.exec, ph_c.read);
	if (fail_z == -1)
		printf("zero-copy: %.3f ms/request (fill %.3f + exec %.3f + "
		       "digest %.3f)\n",
		       ms_z, ph_z.fill, ph_z.exec, ph_z.read);
	if (fail_p == -1)
		printf("pipeline:  %.3f ms/request wall (exec %.3f + read %.3f, "
		       "fill overlapped)\n", ms_p, pexec, pread);
	else if (!pipe_up)
		printf("pipeline:  unavailable\n");
	if (fail_d == -1)
		printf("pipe3:     %.3f ms/request wall (exec %.3f, read %.3f "
		       "overlapped, fill overlapped)\n", ms_d, dexec, dread);
	printf("fill:      %.3f ms/request classic, %.3f zero-copy, %.3f "
	       "pipeline (input generation; classic and zero-copy include "
	       "it in the wall, the pipeline overlaps it)\n", fill_c,
	       fill_z, fill_p);
	if (fail_c == -1 && fail_z == -1)
		printf("delta: %.3f ms/request classic-vs-zc (%.1f%%)",
		       ms_c - ms_z,
		       ms_c > 0 ? (ms_c - ms_z) * 100.0 / ms_c : 0.0);
	if (fail_p == -1)
		printf("; pipeline-vs-zc %.3f (%.1f%%)", ms_z - ms_p,
		       ms_z > 0 ? (ms_z - ms_p) * 100.0 / ms_z : 0.0);
	if (fail_d == -1)
		printf("; pipe3-vs-zc %.3f (%.1f%%)", ms_z - ms_d,
		       ms_z > 0 ? (ms_z - ms_d) * 100.0 / ms_z : 0.0);
	printf("\n");
	printf("parity: %u/%u zc, %u/%u pipeline, %u/%u pipe3 digests equal\n",
	       requests - mismatch_c, requests,
	       fail_p == -1 ? requests - mismatch_p : 0,
	       fail_p == -1 ? requests : 0,
	       fail_d == -1 ? requests - mismatch_d : 0,
	       fail_d == -1 ? requests : 0);

	if ((fail_c == -1 && digests_stuck(dig_c, requests)) ||
	    (fail_z == -1 && digests_stuck(dig_z, requests)) ||
	    (fail_p == -1 && digests_stuck(dig_p, requests)) ||
	    (fail_d == -1 && digests_stuck(dig_d, requests))) {
		printf("STUCK: digests identical across %u distinct inputs "
		       "(classic %s, zero-copy %s, pipeline %s, pipe3 %s) — surface not updating\n",
		       requests,
		       fail_c == -1
			   ? (digests_stuck(dig_c, requests) ? "stuck" : "varies")
			   : "n/a",
		       fail_z == -1
			   ? (digests_stuck(dig_z, requests) ? "stuck" : "varies")
			   : "n/a",
		       fail_p == -1
			   ? (digests_stuck(dig_p, requests) ? "stuck" : "varies")
			   : "n/a",
		       fail_d == -1
			   ? (digests_stuck(dig_d, requests) ? "stuck" : "varies")
			   : "n/a");
		ret = 1;
		goto out;
	}

out:
	for (uint32_t i = 0; i < nsrc; i++)
		free(staging[i]);
	free(sink);
	free(dig_c);
	free(dig_z);
	free(dig_p);
	free(dig_d);
	if (pipe_up)
		pipe_teardown(nn, &pc);
	ane_free(nn);
	if (ret)
		return ret;
	return (mismatch_c || mismatch_p || mismatch_d) ? 1 : 0;
}
