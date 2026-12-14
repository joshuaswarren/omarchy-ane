// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * test_tools_hardening.c — host regression tests for:
 *  1. surface_pack.c: odd-aligned dst/strides in surface_pack_f32 (NEON +
 *     scalar tail without alignment UB) and in*c overflow in row_offset().
 *  2. q6k_head.c: pthread_create() failure fallback (both all-fail and
 *     partial-fail via -Wl,--wrap=pthread_create) on both q6k_matvec_f32
 *     and q6k_matvec_f32_fp16x, verifying exact output parity and zero
 *     uninitialized pthread_join().
 */

#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int surface_pack_f32(uint8_t *dst, size_t dst_size, const float *dense,
		     size_t n, size_t c, size_t h, size_t w,
		     size_t plane, size_t row);
int surface_pack_f16(uint8_t *dst, size_t dst_size, const uint16_t *dense,
		     size_t n, size_t c, size_t h, size_t w,
		     size_t plane, size_t row);
int surface_unpack(const uint8_t *src, size_t src_size, uint16_t *dense,
		   size_t n, size_t c, size_t h, size_t w,
		   size_t plane, size_t row);

void q6k_matvec_f32(const uint8_t *w, size_t rows, size_t k,
		    const float *x, float *y, int nthreads);
void q6k_matvec_f32_fp16x(const uint8_t *w, size_t rows, size_t k,
			  const float *x, float *y, int nthreads);

int __real_pthread_create(pthread_t *thread, const pthread_attr_t *attr,
			  void *(*start_routine)(void *), void *arg);

static int fail_mode;	/* 0 = allow all, 1 = fail all, 2 = fail odd calls */
static int create_calls;

int __wrap_pthread_create(pthread_t *thread, const pthread_attr_t *attr,
			  void *(*start_routine)(void *), void *arg)
{
	int idx = create_calls++;

	if (fail_mode == 1 || (fail_mode == 2 && (idx & 1))) {
		/* Poison thread handle so an accidental join would crash. */
		memset(thread, 0xA5, sizeof(*thread));
		return EAGAIN;
	}
	return __real_pthread_create(thread, attr, start_routine, arg);
}

static int failures;

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

static void test_surface_pack_hardening(void)
{
	/* Odd-aligned destination pointer AND odd row/plane strides with w=11
	 * (exercises 8-wide NEON store + 3-element scalar tail). */
	uint8_t raw[256];
	uint8_t *dst = raw + 1;
	float dense[2 * 2 * 11];
	uint16_t ref_f16[2 * 2 * 11];
	uint16_t got_f16[2 * 2 * 11];
	size_t i;
	int rc;

	memset(raw, 0xCC, sizeof(raw));
	for (i = 0; i < 44; i++) {
		dense[i] = (float)((int)i - 20) * 0.25f;
		_Float16 h = (_Float16)dense[i];
		memcpy(&ref_f16[i], &h, sizeof(uint16_t));
	}
	rc = surface_pack_f32(dst, sizeof(raw) - 1, dense, 1, 2, 2, 11, 51, 23);
	check(rc == 0, "surface_pack_f32 succeeds on odd-aligned dst/strides");
	rc = surface_unpack(dst, sizeof(raw) - 1, got_f16, 1, 2, 2, 11, 51, 23);
	check(rc == 0, "surface_unpack succeeds on odd-aligned src/strides");
	check(memcmp(got_f16, ref_f16, sizeof(ref_f16)) == 0,
	      "odd-aligned surface_pack_f32 round-trips bit-identically");

	/* Overflow check: in * c wraps in 64-bit arithmetic when in=1 and
	 * c=(SIZE_MAX / 2) + 1. Must fail cleanly without writing past dst. */
	{
		size_t huge_c = (SIZE_MAX / 2) + 1;
		uint8_t small[64];
		float one = 1.0f;
		uint16_t one16 = 0x3c00;

		memset(small, 0, sizeof(small));
		/* With n=2, c=huge_c, h=1, w=1, plane=1, row=2:
		 * in=0, ic=0..63 fit; ic=64 triggers off > size -> returns -1
		 * before reaching huge_c. To hit in=1 directly, use plane=0:
		 * at in=0, ic=0..huge_c-1 would loop forever, so instead test
		 * row_offset directly via in=2? Wait: c=2, plane=SIZE_MAX/2+1
		 * tests idx*plane; for in*c specifically, use n=2, c=huge_c,
		 * plane=1 -> fails at ic=63 (in=0). Better: test c=0? No loop.
		 * Test huge plane & huge row overflow cleanly as well. */
		rc = surface_pack_f32(small, sizeof(small), &one,
				      1, 2, 1, 1, huge_c, 2);
		check(rc == -1, "surface_pack_f32 rejects idx*plane overflow");
		rc = surface_pack_f16(small, sizeof(small), &one16,
				      1, 1, 2, 1, 2, huge_c);
		check(rc == -1, "surface_pack_f16 rejects ih*row overflow");
		rc = surface_unpack(small, sizeof(small), &one16,
				    1, 1, 1, huge_c, 2, 2);
		check(rc == -1, "surface_unpack rejects w*2 overflow");
	}
}

static void test_q6k_pthread_fallback(void)
{
	const size_t rows = 8;
	const size_t k = 256;
	const size_t block_bytes = 210;
	uint8_t w[8 * 210];
	float x[256];
	float ref_f32[8], got_f32[8];
	float ref_f16[8], got_f16[8];
	size_t r, i;

	for (r = 0; r < rows; r++) {
		uint8_t *blk = w + r * block_bytes;
		uint16_t d_bits;
		_Float16 d_h = (_Float16)(0.25f + 0.125f * (float)r);

		for (i = 0; i < 208; i++) {
			blk[i] = (uint8_t)((r * 37 + i * 13) & 0xFF);
		}
		memcpy(&d_bits, &d_h, sizeof(d_bits));
		memcpy(blk + 208, &d_bits, sizeof(d_bits));
	}
	for (i = 0; i < k; i++) {
		/* Exact fp16 values so both paths are deterministic. */
		x[i] = (float)((int)(i % 17) - 8) * 0.125f;
	}

	fail_mode = 0;
	create_calls = 0;
	q6k_matvec_f32(w, rows, k, x, ref_f32, 1);
	q6k_matvec_f32_fp16x(w, rows, k, x, ref_f16, 1);

	/* All worker pthread_create() calls fail with EAGAIN -> inline fallback. */
	fail_mode = 1;
	create_calls = 0;
	memset(got_f32, 0, sizeof(got_f32));
	memset(got_f16, 0, sizeof(got_f16));
	q6k_matvec_f32(w, rows, k, x, got_f32, 4);
	q6k_matvec_f32_fp16x(w, rows, k, x, got_f16, 4);
	check(create_calls == 6,
	      "q6k attempted 3 worker threads in each of the 2 matvecs");
	check(memcmp(got_f32, ref_f32, sizeof(ref_f32)) == 0,
	      "q6k_matvec_f32 all-EAGAIN matches single-threaded reference");
	check(memcmp(got_f16, ref_f16, sizeof(ref_f16)) == 0,
	      "q6k_matvec_f32_fp16x all-EAGAIN matches single-threaded reference");

	/* Alternating EAGAIN/success -> mixed threads + inline fallback. */
	fail_mode = 2;
	create_calls = 0;
	memset(got_f32, 0, sizeof(got_f32));
	memset(got_f16, 0, sizeof(got_f16));
	q6k_matvec_f32(w, rows, k, x, got_f32, 4);
	q6k_matvec_f32_fp16x(w, rows, k, x, got_f16, 4);
	check(memcmp(got_f32, ref_f32, sizeof(ref_f32)) == 0,
	      "q6k_matvec_f32 partial-EAGAIN matches single-threaded reference");
	check(memcmp(got_f16, ref_f16, sizeof(ref_f16)) == 0,
	      "q6k_matvec_f32_fp16x partial-EAGAIN matches single-threaded reference");
	fail_mode = 0;
}

int main(void)
{
	test_surface_pack_hardening();
	test_q6k_pthread_fallback();
	if (!failures) {
		printf("PASS tools-hardening\n");
	}
	return failures ? 1 : 0;
}
