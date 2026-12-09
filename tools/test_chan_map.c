// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * Bit-parity smoke for ane_chan_map(): the zero-copy mapped DMA surface
 * must carry exactly what the memcpy path carries, both directions.
 *
 * Runs against a live ABI-1 nn (the w73-kit fixtures): fills the input
 * channel through __ane_send, reads it back through ane_chan_map and
 * compares byte-for-byte; then writes a fresh pattern through the mapped
 * pointer, reads through __ane_read and compares again. Exec parity:
 * run one exec after a mapped write and one after a memcpy write of the
 * same input; outputs must be bitwise identical.
 *
 * usage: test_chan_map <model.anec> [port-hint]
 * exit 0 = all parity checks pass; 1 = any mismatch or setup failure.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ane.h"

static int failures = 0;

#define CHECK(cond, what)                                                  \
	do {                                                               \
		if (!(cond)) {                                             \
			printf("FAIL: %s\n", what);                        \
			failures++;                                        \
		}                                                          \
	} while (0)

static uint64_t fnv1a(const unsigned char *p, size_t n)
{
	uint64_t h = 1469598103934665603ULL;
	for (size_t i = 0; i < n; i++) {
		h ^= p[i];
		h *= 1099511628211ULL;
	}
	return h;
}

int main(int argc, char **argv)
{
	struct ane_nn *nn;
	void *in_map, *out_map;
	uint64_t in_bytes, out_bytes;
	unsigned char *golden_in, *golden_out, *fill;
	uint64_t dig_a, dig_b;
	int dir_in = 0, dir_out = 1;

	if (argc < 2) {
		fprintf(stderr, "usage: test_chan_map <model.anec>\n");
		return 2;
	}

	nn = ane_init(argv[1]);
	if (!nn) {
		fprintf(stderr, "ane_init failed for %s\n", argv[1]);
		return 2;
	}

	/* Map the first input and first output channels. */
	if (ane_chan_map(nn, dir_in, 0, &in_map, &in_bytes) != 0 ||
	    in_bytes == 0) {
		printf("FAIL: ane_chan_map(input) returned no surface\n");
		failures++;
		goto out_nn;
	}
	if (ane_chan_map(nn, dir_out, 0, &out_map, &out_bytes) != 0 ||
	    out_bytes == 0) {
		printf("FAIL: ane_chan_map(output) returned no surface\n");
		failures++;
		goto out_nn;
	}
	printf("mapped: in %llu B, out %llu B\n",
	       (unsigned long long)in_bytes, (unsigned long long)out_bytes);

	fill = malloc(in_bytes);
	golden_in = malloc(in_bytes);
	golden_out = malloc(out_bytes);
	if (!fill || !golden_in || !golden_out) {
		fprintf(stderr, "oom\n");
		return 2;
	}
	for (uint64_t i = 0; i < in_bytes; i++)
		fill[i] = (unsigned char)((i * 31 + 7) & 0xff);

	/* Direction 1: __ane_send writes, ane_chan_map reads. */
	ane_send(nn, fill, 0);
	memcpy(golden_in, in_map, in_bytes);
	CHECK(memcmp(golden_in, fill, in_bytes) == 0,
	      "mapped input view matches __ane_send bytes");

	/* Direction 2: mapped output pointer writes, __ane_read reads.
	 * The dst surface is its own memory: write through out_map and
	 * read back the same dst index. */
	for (uint64_t i = 0; i < out_bytes; i++)
		((unsigned char *)out_map)[i] = (unsigned char)((i * 17 + 3) & 0xff);
	memset(golden_out, 0, out_bytes);
	__ane_read(nn, golden_out, 0);
	CHECK(memcmp(golden_out, out_map, out_bytes) == 0,
	      "__ane_read returns the mapped-pointer writes");

	/* Exec parity: mapped input write, exec, mapped output -> digest A. */
	ane_send(nn, fill, 0);
	((unsigned char *)in_map)[0] ^= 0xa5;
	ane_exec(nn);
	memcpy(golden_out, out_map, out_bytes);
	dig_a = fnv1a(golden_out, out_bytes);

	/* memcpy write of the same input, exec, __ane_read -> digest B. */
	((unsigned char *)in_map)[0] ^= 0xa5; /* restore through the map */
	ane_send(nn, in_map, 0);
	ane_exec(nn);
	__ane_read(nn, golden_out, 0);
	dig_b = fnv1a(golden_out, out_bytes);
	CHECK(dig_a == dig_b, "exec outputs bit-identical: mapped vs memcpy write path");

	free(fill);
	free(golden_in);
	free(golden_out);
out_nn:
	ane_free(nn);
	if (failures) {
		printf("test_chan_map: %d failure%s\n", failures,
		       failures == 1 ? "" : "s");
		return 1;
	}
	printf("test_chan_map: all parity checks passed\n");
	return 0;
}
