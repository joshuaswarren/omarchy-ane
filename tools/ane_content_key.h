/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */

/* XXH64 (seed 0) over a byte buffer: the content key of a program file.
 *
 * Written from the published XXH64 specification and checked against its
 * reference vectors (test_ane_content_key.c). It takes 32 bytes per round in
 * four independent lanes. The byte-serial FNV-1a it replaces takes one byte per
 * dependent multiply, about 0.7 GB/s on an M1 Max.
 *
 * The key only has to separate the files of one session. It never leaves the
 * process and is no defence against a file built to collide; neither was
 * FNV-1a. */
#ifndef __ANE_CONTENT_KEY_H__
#define __ANE_CONTENT_KEY_H__

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define ANE_XXH_P1 0x9E3779B185EBCA87ull
#define ANE_XXH_P2 0xC2B2AE3D27D4EB4Full
#define ANE_XXH_P3 0x165667B19E3779F9ull
#define ANE_XXH_P4 0x85EBCA77C2B2AE63ull
#define ANE_XXH_P5 0x27D4EB2F165667C5ull

static inline uint64_t ane_xxh_rotl(uint64_t v, int r)
{
	return (v << r) | (v >> (64 - r));
}

/* Little-endian hosts only, like every other reader of these files. */
static inline uint64_t ane_xxh_rd64(const uint8_t *p)
{
	uint64_t v;

	memcpy(&v, p, sizeof(v));
	return v;
}

static inline uint32_t ane_xxh_rd32(const uint8_t *p)
{
	uint32_t v;

	memcpy(&v, p, sizeof(v));
	return v;
}

static inline uint64_t ane_xxh_round(uint64_t acc, uint64_t in)
{
	return ane_xxh_rotl(acc + in * ANE_XXH_P2, 31) * ANE_XXH_P1;
}

static inline uint64_t ane_xxh_merge(uint64_t h, uint64_t lane)
{
	return (h ^ ane_xxh_round(0, lane)) * ANE_XXH_P1 + ANE_XXH_P4;
}

struct ane_xxh64 {
	uint64_t a, b, c, d;
	uint64_t len;
};

static inline void ane_xxh64_init(struct ane_xxh64 *s)
{
	s->a = ANE_XXH_P1 + ANE_XXH_P2;
	s->b = ANE_XXH_P2;
	s->c = 0;
	s->d = 0 - ANE_XXH_P1;
	s->len = 0;
}

/* Take the whole 32-byte blocks of data and return the bytes taken. Only the
 * last piece of an input may leave a rest, and that rest goes to
 * ane_xxh64_end. */
static inline size_t ane_xxh64_blocks(struct ane_xxh64 *s, const void *data,
				      size_t len)
{
	const uint8_t *p = (const uint8_t *)data;
	uint64_t a = s->a, b = s->b, c = s->c, d = s->d;
	size_t taken = len & ~(size_t)31;
	size_t left;

	for (left = taken; left; p += 32, left -= 32) {
		a = ane_xxh_round(a, ane_xxh_rd64(p));
		b = ane_xxh_round(b, ane_xxh_rd64(p + 8));
		c = ane_xxh_round(c, ane_xxh_rd64(p + 16));
		d = ane_xxh_round(d, ane_xxh_rd64(p + 24));
	}
	s->a = a;
	s->b = b;
	s->c = c;
	s->d = d;
	s->len += taken;
	return taken;
}

/* Finish with the last 0 to 31 bytes. */
static inline uint64_t ane_xxh64_end(const struct ane_xxh64 *s,
				     const void *rest, size_t left)
{
	const uint8_t *p = (const uint8_t *)rest;
	uint64_t h = ANE_XXH_P5;

	if (s->len) {
		h = ane_xxh_rotl(s->a, 1) + ane_xxh_rotl(s->b, 7) +
		    ane_xxh_rotl(s->c, 12) + ane_xxh_rotl(s->d, 18);
		h = ane_xxh_merge(h, s->a);
		h = ane_xxh_merge(h, s->b);
		h = ane_xxh_merge(h, s->c);
		h = ane_xxh_merge(h, s->d);
	}
	h += s->len + left;

	for (; left >= 8; p += 8, left -= 8) {
		h ^= ane_xxh_round(0, ane_xxh_rd64(p));
		h = ane_xxh_rotl(h, 27) * ANE_XXH_P1 + ANE_XXH_P4;
	}
	if (left >= 4) {
		h ^= (uint64_t)ane_xxh_rd32(p) * ANE_XXH_P1;
		h = ane_xxh_rotl(h, 23) * ANE_XXH_P2 + ANE_XXH_P3;
		p += 4;
		left -= 4;
	}
	for (; left; p++, left--) {
		h ^= *p * ANE_XXH_P5;
		h = ane_xxh_rotl(h, 11) * ANE_XXH_P1;
	}

	h ^= h >> 33;
	h *= ANE_XXH_P2;
	h ^= h >> 29;
	h *= ANE_XXH_P3;
	h ^= h >> 32;
	return h;
}

static inline uint64_t ane_xxh64(const void *data, size_t len)
{
	struct ane_xxh64 s;
	size_t taken;

	ane_xxh64_init(&s);
	taken = ane_xxh64_blocks(&s, data, len);
	return ane_xxh64_end(&s, (const uint8_t *)data + taken, len - taken);
}

#endif /* __ANE_CONTENT_KEY_H__ */
