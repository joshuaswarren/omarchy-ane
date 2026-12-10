/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/*
 * Input magic validation for ane-run --anec / --hwx.
 *
 * ane-run loads exactly two file kinds: a compiled model .anec
 * (magic 0x4200 LE) and, under --hwx, a raw HWX program (magic
 * ce fa ef be). Handing it an ANEP program container (ASCII "ANEP",
 * the manifest/program-N.anep layout ane-session and --ports read)
 * used to walk the parser into a segfault; these checks reject the
 * mismatched containers with a clear message before any device is
 * opened. Header-only so the host test needs no device or libane.
 */
#ifndef ANE_INPUT_MAGIC_H
#define ANE_INPUT_MAGIC_H

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define ANE_INPUT_MAGIC_MSG_MAX 256

static inline int ane_input_reject(const char *path, const uint8_t head[8],
				   size_t got, int is_hwx, char *msg,
				   size_t msgsz)
{
	uint64_t size = 0;
	int i;

	if (got < 4)
		return 0;
	if (!memcmp(head, "ANEP", 4)) {
		snprintf(msg, msgsz,
			 "%s is an ANEP program container: --anec/--hwx take "
			 "a compiled model .anec or raw HWX; run the "
			 "manifest's program-N through ane-session or "
			 "--ports instead",
			 path);
		return 1;
	}
	/* struct anec (libane/ane.h) starts with a uint64_t size field;
	 * the .anec sizes seen in practice are multiples of 0x10000 plus
	 * 0x4200, so test the size modulo 0x10000 instead of raw bytes. */
	if (!is_hwx || got < 8)
		return 0;
	for (i = 0; i < 8; i++)
		size |= (uint64_t)head[i] << (8 * i);
	if (size % 0x10000 == 0x4200) {
		snprintf(msg, msgsz,
			 "%s is a compiled model .anec; --hwx takes a raw "
			 "HWX program (ce fa ef be magic) - pass it to "
			 "--anec instead",
			 path);
		return 1;
	}
	return 0;
}

#endif /* ANE_INPUT_MAGIC_H */
