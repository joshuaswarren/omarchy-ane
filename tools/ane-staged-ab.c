// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */
/* Match serial and overlapped host staging on one loaded H17/H18 program.
 * Run under the target boot's ANE lock:
 *   flock -w 60 /var/tmp/ane-run.lock ./tools/ane-staged-ab FILE [REQUESTS]
 * FILE is an ABI-3 HWX or staged H18 ANEP with ordinary inputs/outputs.
 * Both arms use copy-mode IOCTLs, not H17 mmap/in-place. The next input
 * memcpy can overlap the previous ioctl; the kernel's own copies and
 * device DMA are unchanged. Independent requests only, not feedback.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "ane.h"
#include "ane_staged_pipeline.h"

#define VARIANTS 8
#define PORTS 8 /* H18 resident IO cap; ABI 3 has at most 4 total. */

struct stamps {
	uint64_t stage_start, stage_end, exec_start, exec_end, digest;
};

struct buffer_slot {
	void *inputs[PORTS], *outputs[PORTS];
};

struct bench {
	struct ane_nn *nn;
	struct buffer_slot slot[ANE_STAGE_SLOTS];
	void *src[VARIANTS][PORTS];
	size_t in_size[PORTS], out_size[PORTS];
	uint32_t nsrc, ndst;
	struct stamps *sample;
};

static uint64_t now_ns(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static int setup(struct bench *b)
{
	b->nsrc = ane_src_count(b->nn);
	b->ndst = ane_dst_count(b->nn);
	if (!b->nsrc || b->nsrc > PORTS || !b->ndst || b->ndst > PORTS)
		return -EOPNOTSUPP;
	for (uint32_t i = 0; i < b->nsrc; i++) {
		b->in_size[i] = __ane_src_size(b->nn, i);
		for (unsigned int v = 0; v < VARIANTS; v++) {
			uint8_t *p = malloc(b->in_size[i]);

			if (!p)
				return -ENOMEM;
			b->src[v][i] = p;
			/* Small finite fp16 values, with distinct requests and ports. */
			for (size_t j = 0; j < b->in_size[i]; j++)
				p[j] = j % 2 ? 0x30 : (uint8_t)(37 * v + 13 * i + j / 2);
		}
		for (unsigned int s = 0; s < ANE_STAGE_SLOTS; s++) {
			b->slot[s].inputs[i] = calloc(1, b->in_size[i]);
			if (!b->slot[s].inputs[i])
				return -ENOMEM;
		}
	}
	for (uint32_t i = 0; i < b->ndst; i++) {
		b->out_size[i] = __ane_dst_size(b->nn, i);
		for (unsigned int s = 0; s < ANE_STAGE_SLOTS; s++) {
			b->slot[s].outputs[i] = calloc(1, b->out_size[i]);
			if (!b->slot[s].outputs[i])
				return -ENOMEM;
		}
	}
	return 0;
}

static void cleanup(struct bench *b)
{
	for (unsigned int i = 0; i < PORTS; i++) {
		for (unsigned int v = 0; v < VARIANTS; v++)
			free(b->src[v][i]);
		for (unsigned int s = 0; s < ANE_STAGE_SLOTS; s++) {
			free(b->slot[s].inputs[i]);
			free(b->slot[s].outputs[i]);
		}
	}
	free(b->sample);
	ane_free(b->nn);
}

static int stage(void *opaque, size_t slot, size_t request)
{
	struct bench *b = opaque;
	struct stamps *t = &b->sample[request];

	t->stage_start = now_ns();
	for (uint32_t i = 0; i < b->nsrc; i++)
		memcpy(b->slot[slot].inputs[i], b->src[request % VARIANTS][i], b->in_size[i]);
	t->stage_end = now_ns();
	return 0;
}

static int evaluate(void *opaque, size_t slot, size_t request)
{
	struct bench *b = opaque;
	struct stamps *t = &b->sample[request];
	uint64_t digest = UINT64_C(14695981039346656037);
	int ret;

	t->exec_start = now_ns();
	ret = ane_exec_staged(b->nn, b->slot[slot].inputs, b->slot[slot].outputs);
	t->exec_end = now_ns();
	if (ret)
		return ret;
	for (uint32_t i = 0; i < b->ndst; i++) {
		const uint8_t *p = b->slot[slot].outputs[i];
		size_t j = 0;

		for (; j + sizeof(uint64_t) <= b->out_size[i]; j += sizeof(uint64_t)) {
			uint64_t word;

			memcpy(&word, p + j, sizeof(word));
			digest = (digest ^ word) * UINT64_C(1099511628211);
		}
		for (; j < b->out_size[i]; j++)
			digest = (digest ^ p[j]) * UINT64_C(1099511628211);
	}
	t->digest = digest;
	return 0;
}

static int run_serial(struct bench *b, size_t count)
{
	for (size_t i = 0; i < count; i++) {
		int ret;

		stage(b, i % ANE_STAGE_SLOTS, i);
		ret = evaluate(b, i % ANE_STAGE_SLOTS, i);
		if (ret)
			return ret;
	}
	return 0;
}

static int cmp_ns(const void *a, const void *b)
{
	uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;

	return (x > y) - (x < y);
}

static void report_leg(const struct stamps *s, size_t n, int async,
		       uint64_t wall, uint64_t *latency)
{
	uint64_t staging = 0, ioctl = 0, overlap = 0;

	for (size_t i = 0; i < n; i++) {
		staging += s[i].stage_end - s[i].stage_start;
		ioctl += s[i].exec_end - s[i].exec_start;
		latency[i] = s[i].exec_end - s[i].stage_start;
		if (i) {
			uint64_t from = s[i].stage_start > s[i - 1].exec_start ?
				s[i].stage_start : s[i - 1].exec_start;
			uint64_t to = s[i].stage_end < s[i - 1].exec_end ?
				s[i].stage_end : s[i - 1].exec_end;

			if (to > from)
				overlap += to - from;
		}
	}
	qsort(latency, n, sizeof(*latency), cmp_ns);
	printf("%s n=%zu wall_us/job=%.3f stage_us/job=%.3f ioctl_us/job=%.3f "
	       "stage_within_prior_ioctl_us/job=%.3f latency_p50_us=%.3f latency_p95_us=%.3f\n",
	       async ? "overlap" : "serial", n, wall / (1000.0 * n), staging / (1000.0 * n),
	       ioctl / (1000.0 * n), overlap / (1000.0 * n), latency[(n - 1) / 2] / 1000.0,
	       latency[(95 * n + 99) / 100 - 1] / 1000.0);
}

int main(int argc, char **argv)
{
	const int order[] = { 0, 1, 1, 0 };
	struct bench b = { 0 };
	uint64_t *control = NULL, *latency = NULL;
	size_t requests;
	int ret;

	if (argc < 2 || argc > 3) {
		fprintf(stderr, "usage: ane-staged-ab FILE [REQUESTS]\n");
		return 2;
	}
	requests = argc == 3 ? strtoul(argv[2], NULL, 10) : 256;
	if (requests < VARIANTS || requests > 1000000) {
		fprintf(stderr, "REQUESTS must be between %d and 1000000\n", VARIANTS);
		return 2;
	}
	b.nn = ane_init(argv[1]);
	if (!b.nn)
		return 1;
	ret = setup(&b);
	if (ret)
		goto out;
	b.sample = calloc(requests, sizeof(*b.sample));
	control = calloc(requests, sizeof(*control));
	latency = calloc(requests, sizeof(*latency));
	if (!b.sample || !control || !latency) {
		ret = -ENOMEM;
		goto out;
	}
	ret = run_serial(&b, VARIANTS);
	if (ret)
		goto out;
	for (size_t leg = 0; leg < sizeof(order) / sizeof(order[0]); leg++) {
		uint64_t start = now_ns(), wall;

		ret = order[leg] ? ane_stage_run(requests, &b, stage, evaluate)
				 : run_serial(&b, requests);
		wall = now_ns() - start;
		if (ret)
			goto out;
		for (size_t i = 0; i < requests; i++) {
			if (!leg) {
				control[i] = b.sample[i].digest;
			} else if (control[i] != b.sample[i].digest) {
				fprintf(stderr, "leg %zu request %zu output mismatch\n", leg, i);
				ret = -EIO;
				goto out;
			}
		}
		report_leg(b.sample, requests, order[leg], wall, latency);
	}
	for (size_t i = 1; i < VARIANTS; i++)
		if (control[i] != control[0]) {
			puts("output digest parity: pass");
			goto out;
		}
	fprintf(stderr, "all request digests identical; use an input-sensitive pack\n");
	ret = -EIO;
out:
	if (ret)
		fprintf(stderr, "staged benchmark failed: %s\n", strerror(-ret));
	free(latency);
	free(control);
	cleanup(&b);
	return ret ? 1 : 0;
}
