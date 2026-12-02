// SPDX-License-Identifier: GPL-2.0-only OR MIT
/* BO sizes at and past 4 GiB with 16 KiB IOVA pages: the drm_mm node
 * size and every page offset must match the byte range the map paths
 * write PTEs for. */
#include <stdio.h>

#include "ane_iova.h"

static int failures;

static void expect(u64 got, u64 want, const char *what)
{
	if (got != want) {
		printf("FAIL %s: got %#llx want %#llx\n", what,
		       (unsigned long long)got, (unsigned long long)want);
		failures++;
	}
}

int main(void)
{
	const unsigned long shift = 14;

	expect(ane_pages_to_bytes(1, shift), 0x4000, "one page");
	expect(ane_pages_to_bytes(0x3ffff, shift), 0xffffc000ULL, "4 GiB - 16 KiB");
	expect(ane_pages_to_bytes(0x40000, shift), 0x100000000ULL, "4 GiB node");
	expect(ane_pages_to_bytes(0x40001, shift), 0x100004000ULL, "4 GiB + 16 KiB node");
	if (failures)
		return 1;
	printf("ok bo-size\n");
	return 0;
}
