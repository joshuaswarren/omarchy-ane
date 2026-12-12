/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/*
 * ane-mixbatch: control harness for DRM_ANE_SUBMIT_BATCH pipelining on
 * the M1 (ABI-1) surface.
 *
 * Loads TWO anec programs on ONE shared device fd, then:
 *   1) runs each serially and snapshots its output (reference),
 *   2) poisons the output surfaces and submits a 4-job mixed batch
 *      [A,B,A,B] -- four distinguishable jobs wrapping both TQ
 *      descriptor slots -- and compares every job's output surface to
 *      its serial reference,
 *   3) submits [A, INVALID(btsp=0xDEAD), B]: expects -EINVAL from the
 *      mid-batch prep failure while job 0 still completed (A output
 *      must again equal the reference after surfaces are poisoned),
 *   4) runs a serial ane_exec afterwards to prove the engine is still
 *      healthy after the failed batch.
 *
 * Exit 0 iff every check passes.
 */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <drm.h>
#include <ane_accel.h>

#include "ane.h"
#include "ane_f16_add.h"

static int populate_inputs(struct ane_nn *nn, unsigned seed)
{
	uint32_t nsrc = ane_src_count(nn);

	for (uint32_t idx = 0; idx < nsrc; idx++) {
		uint64_t size = __ane_src_size(nn, idx);
		uint8_t *buf = calloc(1, size ? size : 1);
		if (!buf)
			return -1;
		/* one fp16 at the start of every 64-byte plane, a
		 * deterministic per-(nn,idx,lane) pattern */
		for (uint64_t p = 0; p + 64 <= size; p += 64) {
			uint16_t v = ane_f16_round_half_away(
				(double)(((p / 64) + seed + idx) % 8) + 1.0);
			buf[p] = v & 0xff;
			buf[p + 1] = v >> 8;
		}
		__ane_send(nn, buf, idx);
		free(buf);
	}
	return 0;
}

static int poison_outputs(struct ane_nn *nn)
{
	uint32_t ndst = ane_dst_count(nn);

	for (uint32_t idx = 0; idx < ndst; idx++) {
		void *p;
		uint64_t n;
		if (ane_chan_map(nn, 1, idx, &p, &n) == 0 && p && n)
			memset(p, 0xAA, n);
	}
	return 0;
}

static int snapshot_out(struct ane_nn *nn, uint8_t **bufs, uint64_t *sizes,
			uint32_t *ndst)
{
	uint32_t n = ane_dst_count(nn);

	*ndst = n;
	for (uint32_t i = 0; i < n; i++) {
		sizes[i] = __ane_dst_size(nn, i);
		bufs[i] = malloc(sizes[i] ? sizes[i] : 1);
		if (!bufs[i])
			return -1;
		__ane_read(nn, bufs[i], i);
	}
	return 0;
}

static int compare_out(struct ane_nn *nn, uint8_t **refs, uint64_t *sizes,
		       uint32_t ndst, const char *tag)
{
	int bad = 0;

	for (uint32_t i = 0; i < ndst; i++) {
		uint64_t size = __ane_dst_size(nn, i);
		uint8_t *cur = malloc(size ? size : 1);

		__ane_read(nn, cur, i);
		if (size != sizes[i] || memcmp(cur, refs[i], size)) {
			fprintf(stderr, "FAIL: %s dst %u differs from serial "
					"reference\n", tag, i);
			bad = 1;
		}
		free(cur);
	}
	if (!bad)
		printf("OK: %s outputs bit-identical to serial reference\n",
		       tag);
	return bad;
}

static int submit_batch(int fd, struct drm_ane_submit *subs, uint32_t count)
{
	struct drm_ane_submit_batch args;

	memset(&args, 0, sizeof(args));
	args.submits_ptr = (uint64_t)(uintptr_t)subs;
	args.count = count;
	return ioctl(fd, DRM_IOCTL_ANE_SUBMIT_BATCH, &args);
}

int main(int argc, char **argv)
{
	struct ane_nn *na, *nb;
	struct drm_ane_submit subs[4];
	uint8_t *refa[8] = {0}, *refb[8] = {0};
	uint64_t sza[8] = {0}, szb[8] = {0};
	uint32_t nda = 0, ndb = 0;
	int fd, fails = 0;

	if (argc < 3) {
		fprintf(stderr, "usage: %s anecA anecB\n", argv[0]);
		return 2;
	}
	na = __ane_init(argv[1], 0);
	if (!na) {
		fprintf(stderr, "cannot init %s\n", argv[1]);
		return 2;
	}
	fd = na->fd;
	nb = __ane_init_on(argv[2], fd);
	if (!nb) {
		fprintf(stderr, "cannot init %s on shared fd\n", argv[2]);
		return 2;
	}

	populate_inputs(na, 0);
	populate_inputs(nb, 17);

	/* 1) serial references */
	if (ane_exec(na) < 0 || snapshot_out(na, refa, sza, &nda)) {
		fprintf(stderr, "serial exec A failed\n");
		return 3;
	}
	if (ane_exec(nb) < 0 || snapshot_out(nb, refb, szb, &ndb)) {
		fprintf(stderr, "serial exec B failed\n");
		return 3;
	}
	printf("serial references captured (A: %u dst, B: %u dst)\n", nda,
	       ndb);

	/* 2) four distinguishable jobs across the slot wrap */
	poison_outputs(na);
	poison_outputs(nb);
	__ane_fill_submit(na, &subs[0]);
	__ane_fill_submit(nb, &subs[1]);
	__ane_fill_submit(na, &subs[2]);
	__ane_fill_submit(nb, &subs[3]);
	if (submit_batch(fd, subs, 4) < 0) {
		fprintf(stderr, "FAIL: mixed SUBMIT_BATCH errno=%d\n", errno);
		return 4;
	}
	fails += compare_out(na, refa, sza, nda, "batch[A,B,A,B] job A");
	fails += compare_out(nb, refb, szb, ndb, "batch[A,B,A,B] job B");

	/* 3) mid-batch invalid submit: job 0 must still complete */
	poison_outputs(na);
	poison_outputs(nb);
	__ane_fill_submit(na, &subs[0]);
	__ane_fill_submit(nb, &subs[1]);
	subs[1].btsp_handle = 0xDEADBEEF;
	__ane_fill_submit(nb, &subs[2]);
	errno = 0;
	if (submit_batch(fd, subs, 3) == 0 || errno != EINVAL) {
		fprintf(stderr, "FAIL: corrupt batch ret/errno=%d\n", errno);
		fails++;
	} else {
		printf("OK: corrupt mid-batch submit rejected with EINVAL\n");
	}
	fails += compare_out(na, refa, sza, nda, "job0 after corrupt batch");

	/* 4) serial submit afterwards still works */
	if (ane_exec(na) < 0) {
		fprintf(stderr, "FAIL: serial exec after corrupt batch\n");
		fails++;
	} else {
		fails += compare_out(na, refa, sza, nda, "serial after batch");
	}

	if (fails)
		printf("MIXBATCH FAIL (%d)\n", fails);
	else
		printf("MIXBATCH PASS\n");
	return fails ? 1 : 0;
}
