// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#ifndef ANE_STREAM_FILL_H
#define ANE_STREAM_FILL_H

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define ANE_STREAM_LCG_MULT 6364136223846793005ULL
#define ANE_STREAM_LCG_ADD 1442695040888963407ULL

static inline void ane_stream_fill_scalar(unsigned char *p, uint64_t n,
					  uint32_t req, uint64_t seed)
{
	uint64_t s = seed * ANE_STREAM_LCG_MULT + req;
	uint64_t *w = (uint64_t *)p;
	uint64_t nw = n / sizeof(uint64_t);

	for (uint64_t i = 0; i < nw; i++) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i] = s;
	}
	for (uint64_t i = nw * sizeof(uint64_t); i < n; i++) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		p[i] = (unsigned char)(s >> 33);
	}
}

static inline void ane_stream_fill_fast(unsigned char *p, uint64_t n,
					uint32_t req, uint64_t seed)
{
	uint64_t s = seed * ANE_STREAM_LCG_MULT + req;
	uint64_t *w = (uint64_t *)p;
	uint64_t nw = n / sizeof(uint64_t);
	uint64_t i = 0;

	for (; i + 7 < nw; i += 8) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 1] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 2] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 3] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 4] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 5] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 6] = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i + 7] = s;
	}
	for (; i < nw; i++) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[i] = s;
	}
	for (uint64_t j = nw * sizeof(uint64_t); j < n; j++) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		p[j] = (unsigned char)(s >> 33);
	}
}

#if defined(__aarch64__) && defined(ANE_STNP_FILL)
/* Non-temporal stores for pipeline fill threads (opt-in: -DANE_STNP_FILL). */
static inline void ane_stream_fill_stnp(unsigned char *p, uint64_t n,
					uint32_t req, uint64_t seed)
{
	uint64_t s = seed * ANE_STREAM_LCG_MULT + req;
	uint64_t *w = (uint64_t *)p;
	uint64_t nw = n / sizeof(uint64_t);

	for (uint64_t i = 0; i + 1 < nw; i += 2) {
		uint64_t a, b;

		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		a = s;
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		b = s;
		__asm__ volatile("stnp %0, %1, [%2]"
				 :: "r"(a), "r"(b), "r"(w + i)
				 : "memory");
	}
	if (nw & 1) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		w[nw - 1] = s;
	}
	__asm__ volatile("dsb st" ::: "memory");
	for (uint64_t i = nw * sizeof(uint64_t); i < n; i++) {
		s = s * ANE_STREAM_LCG_MULT + ANE_STREAM_LCG_ADD;
		p[i] = (unsigned char)(s >> 33);
	}
}
#endif

static inline void ane_stream_fill(unsigned char *p, uint64_t n, uint32_t req,
				   uint64_t seed)
{
	if (getenv("ANE_STREAM_FILL_SCALAR"))
		ane_stream_fill_scalar(p, n, req, seed);
#if defined(__aarch64__) && defined(ANE_STNP_FILL)
	else
		ane_stream_fill_stnp(p, n, req, seed);
#else
	else
		ane_stream_fill_fast(p, n, req, seed);
#endif
}

#endif
