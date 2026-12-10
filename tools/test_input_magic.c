/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/*
 * Host-only acceptance for ane_input_magic.h (no device, no libane):
 * ANEP containers reject under both flags, an .anec model rejects only
 * under --hwx, raw HWX and other heads pass.
 */
#include <stdio.h>
#include <string.h>

#include "ane_input_magic.h"

static int fails;

static void expect_reject(const uint8_t head[8], size_t got, int is_hwx)
{
	char msg[ANE_INPUT_MAGIC_MSG_MAX];

	if (!ane_input_reject("x.bin", head, got, is_hwx, msg,
			      sizeof(msg))) {
		printf("FAIL: expected reject, got pass\n");
		fails++;
		return;
	}
	if (!strstr(msg, "x.bin")) {
		printf("FAIL: message missing the file name\n");
		fails++;
	}
}

static void expect_pass(const uint8_t head[8], size_t got, int is_hwx)
{
	char msg[ANE_INPUT_MAGIC_MSG_MAX];

	if (ane_input_reject("x.bin", head, got, is_hwx, msg,
			     sizeof(msg))) {
		printf("FAIL: expected pass, rejected: %s\n", msg);
		fails++;
	}
}

int main(void)
{
	/* ANEP container: never a valid --anec/--hwx input, and the
	 * four-byte signature alone must refuse (w7H's truncated-header
	 * catch: fread asked for 8 and skipped the guard). */
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P', 0, 0, 0, 0}, 8, 0);
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P', 0, 0, 0, 0}, 8, 1);
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P', 0, 0, 0, 0}, 4, 0);
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P', 0, 0, 0, 0}, 4, 1);

	/* Compiled .anec model: the first u64 is the size field; the
	 * model sizes seen are 0x4200 mod 0x10000 (the fixture carries
	 * exactly 0x4200). Valid under --anec, rejected under --hwx. */
	expect_pass((const uint8_t[]){0x00, 0x42, 0, 0, 0, 0, 0, 0}, 8, 0);
	expect_reject((const uint8_t[]){0x00, 0x42, 0, 0, 0, 0, 0, 0}, 8, 1);
	/* High size bytes do not matter: the mod-0x10000 test decides. */
	expect_reject((const uint8_t[]){0x00, 0x42, 0x11, 0x22, 0, 0, 0, 0x33},
		      8, 1);
	/* A size that is not 0x4200 mod 0x10000 is not the .anec shape. */
	expect_pass((const uint8_t[]){0x01, 0x42, 0, 0, 0, 0, 0, 0}, 8, 1);
	/* A short read of a non-ANEP head stays on the loader path. */
	expect_pass((const uint8_t[]){0x00, 0x42, 0, 0, 0, 0, 0, 0}, 6, 1);
	expect_pass((const uint8_t[]){'x', 'y', 'z', 'q', 0, 0, 0, 0}, 4, 1);

	/* Raw HWX program: valid under --hwx. */
	expect_pass((const uint8_t[]){0xce, 0xfa, 0xef, 0xbe, 0x80, 0, 0, 0},
		    8, 1);
	expect_pass((const uint8_t[]){0xce, 0xfa, 0xef, 0xbe, 0x80, 0, 0, 0},
		    8, 0);

	/* Anything else passes; the parser owns it. */
	expect_pass((const uint8_t[]){0x12, 0x34, 0x56, 0x78, 0, 0, 0, 0}, 8, 0);
	expect_pass((const uint8_t[]){0x12, 0x34, 0x56, 0x78, 0, 0, 0, 0}, 8, 1);
	/* Fewer than four bytes: nothing is decidable, pass through. */
	expect_pass((const uint8_t[]){'A', 'N', 0, 0, 0, 0, 0, 0}, 2, 0);

	if (fails) {
		printf("%d FAIL\n", fails);
		return 1;
	}
	printf("input magic checks pass\n");
	return 0;
}
