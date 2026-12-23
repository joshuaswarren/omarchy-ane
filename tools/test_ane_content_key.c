/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */

/* ane_xxh64 against the reference implementation (xxHash 0.8.4). The expected
 * values below come from that library, not from this code. */
#include <stdio.h>
#include <stdlib.h>

#include "ane_content_key.h"

static int failures;

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

int main(void)
{
	static const char spam[] = "Nobody inspects the spammish repetition";
	uint8_t buf[300];
	uint8_t roll[257 * 8];
	uint8_t *exact;
	uint64_t base, h;
	size_t n, i;
	unsigned same = 0;

	for (i = 0; i < sizeof(buf); i++) {
		buf[i] = (uint8_t)(i * 131 + (i >> 8) * 17 + 7);
	}

	check(ane_xxh64("", 0) == 0xef46db3751d8e999ull, "empty input");
	check(ane_xxh64("a", 1) == 0xd24ec4f1a98c6e5bull, "\"a\"");
	check(ane_xxh64("abc", 3) == 0x44bc2cf5ad770999ull, "\"abc\"");
	check(ane_xxh64(spam, sizeof(spam) - 1) == 0xfbcea83c8a378bf1ull,
	      "39-byte string");
	check(ane_xxh64(buf + 3, 101) == 0x3e6ad4c23848fe98ull,
	      "unaligned start");

	/* Every length 0..256 in one value: all lane, 8-, 4- and 1-byte tail
	 * combinations. Each length is hashed from an exact-size heap buffer,
	 * so a read past the end is visible to ASan and valgrind. */
	for (n = 0; n <= 256; n++) {
		exact = malloc(n ? n : 1);
		if (!exact) {
			return 1;
		}
		memcpy(exact, buf, n);
		h = ane_xxh64(exact, n);
		free(exact);
		memcpy(roll + n * 8, &h, 8);
	}
	check(ane_xxh64(roll, sizeof(roll)) == 0xb6974a0639a6ab09ull,
	      "lengths 0 to 256");

	/* In pieces, as a file is read: any whole-block split gives the key of
	 * the whole. */
	for (n = 0; n <= sizeof(buf); n += 32) {
		struct ane_xxh64 s;
		size_t taken;

		ane_xxh64_init(&s);
		taken = ane_xxh64_blocks(&s, buf, n);
		check(taken == n, "whole blocks are all taken");
		taken += ane_xxh64_blocks(&s, buf + n, sizeof(buf) - n);
		check(ane_xxh64_end(&s, buf + taken, sizeof(buf) - taken) ==
			      ane_xxh64(buf, sizeof(buf)),
		      "a split input has the key of the whole");
	}

	/* Every byte counts, wherever it sits. */
	base = ane_xxh64(buf, sizeof(buf));
	for (i = 0; i < sizeof(buf); i++) {
		buf[i] ^= 1;
		same += ane_xxh64(buf, sizeof(buf)) == base;
		buf[i] ^= 1;
	}
	check(!same, "one flipped bit at any position changes the key");

	if (!failures) {
		printf("PASS content-key\n");
	}
	return failures ? 1 : 0;
}
