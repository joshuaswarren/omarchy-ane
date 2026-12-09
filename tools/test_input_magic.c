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

static void expect_reject(const uint8_t head[4], int is_hwx)
{
	char msg[ANE_INPUT_MAGIC_MSG_MAX];

	if (!ane_input_reject("x.bin", head, is_hwx, msg, sizeof(msg))) {
		printf("FAIL: expected reject, got pass\n");
		fails++;
		return;
	}
	if (!strstr(msg, "x.bin")) {
		printf("FAIL: message missing the file name\n");
		fails++;
	}
}

static void expect_pass(const uint8_t head[4], int is_hwx)
{
	char msg[ANE_INPUT_MAGIC_MSG_MAX];

	if (ane_input_reject("x.bin", head, is_hwx, msg, sizeof(msg))) {
		printf("FAIL: expected pass, rejected: %s\n", msg);
		fails++;
	}
}

int main(void)
{
	/* ANEP container: never a valid --anec/--hwx input. */
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P'}, 0);
	expect_reject((const uint8_t[]){'A', 'N', 'E', 'P'}, 1);

	/* Compiled .anec model: valid under --anec, rejected under --hwx. */
	expect_pass((const uint8_t[]){0x00, 0x42, 0x00, 0x00}, 0);
	expect_reject((const uint8_t[]){0x00, 0x42, 0x00, 0x00}, 1);

	/* Raw HWX program: valid under --hwx. */
	expect_pass((const uint8_t[]){0xce, 0xfa, 0xef, 0xbe}, 1);
	expect_pass((const uint8_t[]){0xce, 0xfa, 0xef, 0xbe}, 0);

	/* Anything else passes; the parser owns it. */
	expect_pass((const uint8_t[]){0x12, 0x34, 0x56, 0x78}, 0);
	expect_pass((const uint8_t[]){0x12, 0x34, 0x56, 0x78}, 1);

	if (fails) {
		printf("%d FAIL\n", fails);
		return 1;
	}
	printf("input magic checks pass\n");
	return 0;
}
