// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * Persistent-worker stream benchmark: one resident nn whose ane_chan_map
 * DMA surfaces stay mapped across the whole request stream, versus the
 * classic per-request copy path (__ane_send/__ane_read through an
 * intermediate buffer). Both arms run the identical seeded request
 * stream through the same resident program; per-request wall ms and a
 * per-request output digest come out of the same process, so the A/B
 * shares contention and the parity check is direct.
 *
 * usage: ane-stream <model.anec> [requests] [seed]
 * exit 0 = parity held; 1 = any digest mismatch, exec failure, or
 * all-identical digests (a stuck output surface); 2 = usage/setup.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "ane.h"

static uint64_t fnv1a(const unsigned char *p, size_t n)
{
	uint64_t h = 1469598103934665603ULL;
	for (size_t i = 0; i < n; i++) {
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
	for (uint64_t i = 0; i < n; i++) {
		s = s * 6364136223846793005ULL + 1442695040888963407ULL;
		p[i] = (unsigned char)(s >> 33);
	}
}

/* Returns -1, or the request index of the first failed ane_exec. */
static int run_classic(struct ane_nn *nn, unsigned char *staging,
		       unsigned char *sink, uint64_t in_n, uint64_t out_n,
		       uint32_t requests, uint64_t seed, uint64_t *digests,
		       double *ms_req, double *ms_fill)
{
	struct timespec t0, t1;
	double total = 0, fill = 0;

	for (uint32_t r = 0; r < requests; r++) {
		ms_now(&t0);
		fill_req(staging, in_n, r, seed);
		ms_now(&t1);
		fill += ms_since(&t0, &t1);
		ms_now(&t0);
		ane_send(nn, staging, 0);
		if (ane_exec(nn) < 0)
			return (int)r;
		__ane_read(nn, sink, 0);
		ms_now(&t1);
		digests[r] = fnv1a(sink, out_n);
		total += ms_since(&t0, &t1);
	}
	*ms_req = total / requests;
	*ms_fill = fill / requests;
	return -1;
}

static int run_zero_copy(struct ane_nn *nn, unsigned char *in_map,
			 unsigned char *out_map, uint64_t in_n,
			 uint64_t out_n, uint32_t requests, uint64_t seed,
			 uint64_t *digests, double *ms_req, double *ms_fill)
{
	struct timespec t0, t1;
	double total = 0, fill = 0;

	for (uint32_t r = 0; r < requests; r++) {
		ms_now(&t0);
		fill_req(in_map, in_n, r, seed);
		ms_now(&t1);
		fill += ms_since(&t0, &t1);
		ms_now(&t0);
		if (ane_exec(nn) < 0)
			return (int)r;
		ms_now(&t1);
		digests[r] = fnv1a(out_map, out_n);
		total += ms_since(&t0, &t1);
	}
	*ms_req = total / requests;
	*ms_fill = fill / requests;
	return -1;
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

int main(int argc, char **argv)
{
	struct ane_nn *nn;
	void *in_map = NULL, *out_map = NULL;
	uint64_t in_n = 0, out_n = 0;
	uint32_t requests = 200;
	uint64_t seed = 1;
	unsigned char *staging = NULL, *sink = NULL;
	uint64_t *dig_c = NULL, *dig_z = NULL;
	double ms_c = 0, ms_z = 0, fill_c = 0, fill_z = 0;
	uint32_t mismatch = 0;
	int fail_c, fail_z;
	int ret = 0;

	if (argc < 2) {
		fprintf(stderr, "usage: ane-stream <model.anec> [requests] [seed]\n");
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

	nn = ane_init(argv[1]);
	if (!nn) {
		fprintf(stderr, "ane_init failed for %s\n", argv[1]);
		return 2;
	}
	if (ane_chan_map(nn, 0, 0, &in_map, &in_n) != 0 ||
	    ane_chan_map(nn, 1, 0, &out_map, &out_n) != 0) {
		fprintf(stderr, "ane_chan_map failed\n");
		ane_free(nn);
		return 2;
	}

	staging = malloc(in_n);
	sink = malloc(out_n);
	dig_c = calloc(requests, sizeof(*dig_c));
	dig_z = calloc(requests, sizeof(*dig_z));
	if (!staging || !sink || !dig_c || !dig_z) {
		fprintf(stderr, "oom\n");
		ret = 2;
		goto out;
	}

	/* Warm the program once so both arms see the same state. */
	memset(staging, 0xa5, in_n);
	ane_send(nn, staging, 0);
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "ane_exec failed in warmup\n");
		ret = 1;
		goto out;
	}

	fail_c = run_classic(nn, staging, sink, in_n, out_n, requests, seed,
			     dig_c, &ms_c, &fill_c);
	fail_z = run_zero_copy(nn, in_map, out_map, in_n, out_n, requests,
			       seed, dig_z, &ms_z, &fill_z);
	if (fail_c >= 0 || fail_z >= 0) {
		if (fail_c >= 0)
			fprintf(stderr, "classic: ane_exec failed at request %d\n",
				fail_c);
		if (fail_z >= 0)
			fprintf(stderr, "zero-copy: ane_exec failed at request %d\n",
				fail_z);
		ret = 1;
		goto out;
	}

	for (uint32_t r = 0; r < requests; r++) {
		if (dig_c[r] != dig_z[r]) {
			mismatch++;
			if (mismatch <= 3)
				printf("MISMATCH at request %u: classic %016llx zero %016llx\n",
				       r, (unsigned long long)dig_c[r],
				       (unsigned long long)dig_z[r]);
		}
	}
	if (digests_stuck(dig_c, requests) ||
	    digests_stuck(dig_z, requests)) {
		printf("STUCK: digests identical across %u distinct inputs "
		       "(classic %s, zero-copy %s) — surface not updating\n",
		       requests,
		       digests_stuck(dig_c, requests) ? "stuck" : "varies",
		       digests_stuck(dig_z, requests) ? "stuck" : "varies");
		ret = 1;
		goto out;
	}

	printf("stream: %u requests, in %llu B, out %llu B, seed %llu\n",
	       requests, (unsigned long long)in_n, (unsigned long long)out_n,
	       (unsigned long long)seed);
	printf("classic:   %.3f ms/request (staging copy + exec + read copy)\n",
	       ms_c);
	printf("zero-copy: %.3f ms/request (in-place fill + exec, digest from map)\n",
	       ms_z);
	printf("fill:      %.3f ms/request classic, %.3f zero-copy "
	       "(input generation, excluded above)\n", fill_c, fill_z);
	printf("delta: %.3f ms/request (%.1f%%)\n", ms_c - ms_z,
	       ms_c > 0 ? (ms_c - ms_z) * 100.0 / ms_c : 0.0);
	printf("parity: %u/%u digests equal\n", requests - mismatch, requests);

out:
	free(staging);
	free(sink);
	free(dig_c);
	free(dig_z);
	ane_free(nn);
	if (ret)
		return ret;
	return mismatch ? 1 : 0;
}
