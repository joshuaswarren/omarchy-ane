// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/* Use the exact native builder and capture its synchronous ioctl arguments.
 * No ANE hardware, device open, or driver timing is involved. */
#ifndef ANE_M2_SOURCE
#define ANE_M2_SOURCE "ane_m2.c"
#endif
#include ANE_M2_SOURCE
#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <time.h>

#define NMAX ANE_M2_EXEC_LIST_MAX
#define PMAX ANE_M2_MAX_BINDS
#define FD 37

static struct ane_m2_ctx ctxs[NMAX];
static struct ane_nn nns[NMAX], *batch[NMAX];
static struct ane_borrow redirects[NMAX][3];
static const struct ane_borrow *borrows[NMAX];
static uint32_t nborrows[NMAX];
static struct drm_ane_exec_io expected[NMAX][PMAX];
static unsigned nprograms, ndescs, calls;
static unsigned allocations;
static int check_args, count_allocs, mock_errno;
static uint64_t checksum;

static void expect(int ok, const char *what)
{
	if (!ok) {
		fprintf(stderr, "FAIL EXEC_LIST: %s\n", what);
		exit(1);
	}
}

void *__real_malloc(size_t size);
void *__real_calloc(size_t n, size_t size);

void *__wrap_malloc(size_t size)
{
	if (count_allocs)
		allocations++;
	return __real_malloc(size);
}

void *__wrap_calloc(size_t n, size_t size)
{
	if (count_allocs)
		allocations++;
	return __real_calloc(n, size);
}

int __wrap_ioctl(int fd, unsigned long request, ...)
{
	va_list ap;
	const struct drm_ane_exec_list *list;
	const struct drm_ane_exec *execs;
	const struct drm_ane_exec_io *io;
	unsigned k, j;

	va_start(ap, request);
	list = va_arg(ap, struct drm_ane_exec_list *);
	va_end(ap);
	execs = (const void *)(uintptr_t)list->execs_ptr;
	calls++;
	if (check_args) {
		expect(fd == FD && request == DRM_IOCTL_ANE_EXEC_LIST, "request/fd");
		expect(list->count == nprograms && list->pad == 0, "list header");
		for (k = 0; k < nprograms; k++) {
			expect(execs[k].prog_id == 11 + k && execs[k].proc_id == 41 + k,
			       "program / process order");
			expect(execs[k].priority == ANE_M2_PRIORITY_DEFAULT &&
			       execs[k].timeout_ms == ANE_M2_EXEC_TIMEOUT_MS &&
			       execs[k].count == ctxs[k].model.io_count && execs[k].pad == 0,
			       "exec header");
			io = (const void *)(uintptr_t)execs[k].io_ptr;
			for (j = 0; j < execs[k].count; j++) {
				expect(!memcmp(&io[j], &expected[k][j], sizeof(io[j])),
				       "exact IO record (including borrows and reserved fields)");
			}
		}
	}
	/* Keep a cheap, matched fake transport in the timed section. */
	io = (const void *)(uintptr_t)execs[0].io_ptr;
	checksum += io[0].bo_handle;
	k = list->count - 1;
	io = (const void *)(uintptr_t)execs[k].io_ptr;
	checksum += io[execs[k].count - 1].bo_handle + execs[k].proc_id;
	if (mock_errno) {
		errno = mock_errno;
		return -1;
	}
	return 0;
}

static void prepare(unsigned n, unsigned ports, int mixed, int borrowed)
{
	static const uint32_t directions[] = {0, 1, 2, 0, 1};
	unsigned k, j, count, dir;

	nprograms = n;
	ndescs = 0;
	for (k = 0; k < n; k++) {
		count = ports + (mixed ? k % 3 : 0);
		ndescs += count;
		batch[k] = &nns[k];
		nns[k].fd = FD;
		nns[k].m2 = &ctxs[k];
		ctxs[k].prog_id = k + 11;
		ctxs[k].proc_id = k + 41;
		ctxs[k].model.io_count = count;
		borrows[k] = k % 3 != 2 ? redirects[k] : NULL;
		nborrows[k] = borrowed && borrows[k] ? 3 : 0;
		redirects[k][0] = (struct ane_borrow){ .dir = 0, .pos = 0, .bo_handle = 7001 + k };
		redirects[k][1] = (struct ane_borrow){ .dir = 0, .pos = 0, .bo_handle = 8001 + k };
		redirects[k][2] = (struct ane_borrow){ .dir = 1, .pos = 0, .bo_handle = 9001 + k };
		for (j = 0; j < count; j++) {
			dir = directions[j % 5];
			ctxs[k].model.io[j].dir = dir;
			ctxs[k].model.io[j].buffer_id = 2 * j + 7;
			ctxs[k].model.io[j].size = 16384ull * (j + 1);
			ctxs[k].io_bo[j].handle = 100 + PMAX * k + j;
			expected[k][j] = (struct drm_ane_exec_io){
				.buffer_id = 2 * j + 7,
				.bo_handle = nborrows[k] && j < 2 ? (j ? 9001 : 7001) + k
							    : 100 + PMAX * k + j,
				.type = dir == 2 ? 0 : dir,
				.size = 16384ull * (j + 1),
			};
		}
	}
}

static void verify(int borrowed)
{
	int rc;

	calls = allocations = 0;
	check_args = count_allocs = 1;
	rc = ane_m2_exec_list(batch, borrowed ? borrows : NULL,
			     borrowed ? nborrows : NULL, nprograms);
	check_args = count_allocs = 0;
	expect(rc == 0 && calls == 1, "successful single ioctl");
#ifdef ANE_M2_EXEC_LIST_INLINE_IOS
	expect(allocations == (ndescs > ANE_M2_EXEC_LIST_INLINE_IOS ? 1u : 0u),
	       "inline/heap allocation count");
#else
	expect(allocations == 2, "baseline allocates two arrays");
#endif
}

static void test_errors(void)
{
	prepare(2, 3, 1, 0);
	calls = 0;
	expect(ane_m2_exec_list(NULL, NULL, NULL, 1) == -EINVAL, "null list");
	expect(ane_m2_exec_list(batch, NULL, NULL, 0) == -EINVAL, "empty list");
	expect(ane_m2_exec_list(batch, NULL, NULL, NMAX + 1) == -EINVAL, "list limit");
	nns[1].fd = FD + 1;
	expect(ane_m2_exec_list(batch, NULL, NULL, 2) == -EINVAL, "mixed fds");
	nns[1].fd = FD;
	nns[1].m2 = NULL;
	expect(ane_m2_exec_list(batch, NULL, NULL, 2) == -EINVAL, "missing context");
	nns[1].m2 = &ctxs[1];
	expect(calls == 0, "invalid lists do not call ioctl");
	mock_errno = ENOTTY;
	expect(ane_m2_exec_list(batch, NULL, NULL, 2) == -ENOTTY, "ioctl fallback errno");
	mock_errno = EINVAL;
	expect(ane_m2_exec_list(batch, NULL, NULL, 2) == -EINVAL, "old driver errno");
	mock_errno = 0;
	expect(calls == 2, "one ioctl per failing submission");
}

static uint64_t now_ns(void)
{
	struct timespec ts;

	expect(!clock_gettime(CLOCK_MONOTONIC, &ts), "clock");
	return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void measure(unsigned n, unsigned ports, int mixed, int borrowed)
{
	const unsigned rounds = 200000;
	unsigned r, allocs;
	uint64_t start, elapsed;

	prepare(n, ports, mixed, borrowed);
	verify(borrowed);
	allocs = allocations;
	checksum = calls = 0;
	start = now_ns();
	for (r = 0; r < rounds; r++) {
		if (ane_m2_exec_list(batch, borrowed ? borrows : NULL,
				    borrowed ? nborrows : NULL, n))
			expect(0, "timed submission failed");
	}
	elapsed = now_ns() - start;
	expect(calls == rounds, "timed ioctl count");
	printf("%u %u %u %" PRIu64 " %.4f\n", n, ndescs, allocs, checksum,
	       (double)elapsed / rounds);
}

int main(int argc, char **argv)
{
	(void)argv;
	if (argc == 1) {
		prepare(4, 3, 1, 1);
		verify(1);
		prepare(16, 4, 0, 0);
		verify(0);
		prepare(2, PMAX, 0, 1);
		verify(1);
		prepare(NMAX, PMAX, 0, 1);
		verify(1);
		test_errors();
		puts("PASS: exact ABI records, borrowed handles, inline/heap and ioctl errors");
		return 0;
	}
	measure(1, 2, 0, 0);
	measure(4, 3, 1, 1);
	measure(8, 3, 1, 1);
	measure(16, 4, 0, 1);
	measure(16, 8, 0, 1);
	return 0;
}
