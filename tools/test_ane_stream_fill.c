// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ane_stream_fill.h"

static int cmp_fill(uint64_t nbytes, uint32_t req, uint64_t seed)
{
	unsigned char *a = malloc(nbytes);
	unsigned char *b = malloc(nbytes);
	if (!a || !b)
		return 1;
	ane_stream_fill_scalar(a, nbytes, req, seed);
	ane_stream_fill_fast(b, nbytes, req, seed);
	if (memcmp(a, b, nbytes)) {
		free(a);
		free(b);
		return 1;
	}
	free(a);
	free(b);
	return 0;
}

int main(void)
{
	const uint64_t sizes[] = { 1, 7, 15, 16, 17, 1023, 1024, 4096, 2310144 };
	const uint32_t reqs[] = { 0, 1, 42, 199 };
	const uint64_t seeds[] = { 1, 42, 0xdeadbeef };
	for (size_t si = 0; si < sizeof(sizes) / sizeof(sizes[0]); si++)
		for (size_t ri = 0; ri < sizeof(reqs) / sizeof(reqs[0]); ri++)
			for (size_t gi = 0; gi < sizeof(seeds) / sizeof(seeds[0]); gi++)
				if (cmp_fill(sizes[si], reqs[ri], seeds[gi])) {
					fprintf(stderr, "mismatch size=%llu req=%u seed=%llu\n",
						(unsigned long long)sizes[si], reqs[ri],
						(unsigned long long)seeds[gi]);
					return 1;
				}
	puts("ok");
	return 0;
}
