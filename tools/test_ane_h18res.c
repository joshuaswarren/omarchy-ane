// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/* libane h18 resident backend: the ANEP parse, the retain-path choice,
 * and the send/exec/read index-path mapping, all through fake ioctls --
 * no device. The fake sees every request the backend issues and answers
 * RETAIN/RETAIN_MEM/CALL_ONE/CALL_IO/CALL_MULTI_IO/FREE like the module.
 *
 * Failing-first: every assert here fails on a libane without the h18
 * backend. */

#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <drm.h>

#include "../ane/h18/ane_h18_res_uapi.h"

static int fake_version = 0; /* abi_major reported on the node */
static uint64_t fake_handle = 0x1122334455667788ULL;
static uint64_t fake_latency = 424242, fake_digest = 0xdeadbeefcafeULL;
static uint8_t fake_out_byte = 0x5a;
static int call_io_seen, fake_io_error, fake_short;
static int retain_seen, retain_mem_seen, call_multi_seen, call_one_seen,
	   free_seen, unexpected_ioctl_seen;
static char retained_name[64];
static size_t retained_blob_size;
static int retained_embedded; /* dir==0 && dsize records in the blob seen */
static uint32_t multi_in_id[8], multi_out_id[8];
static uint32_t multi_in_count, multi_out_count;
static uint64_t freed_handle;
static uint64_t first_input_ptr, first_output_ptr;

static uint32_t blob_u32(const void *b, uint64_t off)
{
	uint32_t v;
	memcpy(&v, (const uint8_t *)b + off, 4);
	return v;
}

static uint64_t blob_u64(const void *b, uint64_t off)
{
	uint64_t v;
	memcpy(&v, (const uint8_t *)b + off, 8);
	return v;
}

static int fake_ioctl(int fd, unsigned long req, ...)
{
	va_list ap;
	void *arg;
	(void)fd;

	va_start(ap, req);
	arg = va_arg(ap, void *);
	va_end(ap);

	if (req == DRM_IOCTL_VERSION) {
		drm_version_t *v = arg;
		if (!v->name) {
			v->name_len = 7;
			return 0;
		}
		memcpy(v->name, "ane_h18", 7);
		v->name_len = 7;
		v->version_major = fake_version;
		v->version_minor = 0;
		v->version_patchlevel = 0;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_RETAIN) {
		struct ane_h18_res_retain_req *r = arg;
		retain_seen++;
		snprintf(retained_name, sizeof(retained_name), "%s", r->name);
		r->handle = fake_handle;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_RETAIN_MEM) {
		struct ane_h18_res_retain_mem_req *r = arg;
		const uint8_t *b = (const uint8_t *)(uintptr_t)r->prog_ptr;
		uint32_t nsec, nio, i;
		retain_mem_seen++;
		retained_blob_size = (size_t)r->prog_size;
		nsec = blob_u32(b, 8);
		nio = blob_u32(b, 12);
		retained_embedded = 0;
		for (i = 0; i < nio; i++) {
			uint64_t rec = 0x20 + ((uint64_t)nsec + i) * 0x20;
			if (blob_u32(b, rec + 4) == 0 && blob_u64(b, rec + 24))
				retained_embedded++;
		}
		r->handle = fake_handle;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_CALL_IO) {
		struct ane_h18_res_call_io *r = arg;

		call_io_seen++;
		assert(r->version == ANE_H18_RES_ABI_VERSION && r->handle == fake_handle);
		assert(!r->flags && !r->reserved);
		assert(r->in_surface_id == 5 && r->out_surface_id == 4);
		assert(r->in_len == 32768 && r->out_len == 32768);
		first_input_ptr = r->in_ptr;
		first_output_ptr = r->out_ptr;
		if (fake_io_error) {
			errno = fake_io_error;
			return -1;
		}
		memcpy((void *)(uintptr_t)r->out_ptr,
		       (const void *)(uintptr_t)r->in_ptr, r->out_len);
		r->output_bytes = r->out_len - fake_short;
		r->latency_ns = fake_latency;
		r->digest = fake_digest;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_CALL_MULTI_IO) {
		struct ane_h18_res_call_multi_io *r = arg;
		uint32_t i;
		call_multi_seen++;
		multi_in_count = r->in_count;
		multi_out_count = r->out_count;
		first_input_ptr = r->inputs[0].ptr;
		first_output_ptr = r->outputs[0].ptr;
		for (i = 0; i < r->in_count; i++)
			multi_in_id[i] = r->inputs[i].surface_id;
		for (i = 0; i < r->out_count; i++) {
			multi_out_id[i] = r->outputs[i].surface_id;
			memset((void *)(uintptr_t)r->outputs[i].ptr,
			       fake_out_byte, r->outputs[i].len);
		}
		r->latency_ns = fake_latency;
		r->digest = fake_digest;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_CALL_ONE) {
		struct ane_h18_res_one_req *r = arg;
		call_one_seen++;
		r->latency_ns = fake_latency;
		r->digest = fake_digest;
		return 0;
	}
	if (req == DRM_IOCTL_ANE_H18_ACCEL_FREE) {
		struct ane_h18_res_one_req *r = arg;
		free_seen++;
		freed_handle = r->handle;
		return 0;
	}
	unexpected_ioctl_seen++;
	errno = ENOTTY;
	return -1;
}

#define ioctl(fd, req, ...) fake_ioctl(fd, req, ##__VA_ARGS__)

#include "../libane/ane.c"
#include "../libane/ane_h18res.c"

#define FIXTURE "../tests/fixtures/h18-relu/pack-plain.anep"
#define FIXTURE_EMBED "../tests/fixtures/h18-relu/pack.anep"

static void reset_counts(void)
{
	retain_seen = retain_mem_seen = call_io_seen = call_multi_seen = call_one_seen = 0;
	free_seen = unexpected_ioctl_seen = 0;
	multi_in_count = multi_out_count = 0;
	freed_handle = 0;
	memset(retained_name, 0, sizeof(retained_name));
}

static int pack_layout(const uint8_t *pack, size_t size, struct res_layout *layout)
{
	struct ane_h18res_dev dev = {0};
	struct anep_section secs[ANE_H18RES_MAX_SEC] = {0};
	uint64_t ladder;
	int ret = anep_parse(pack, size, &dev, &ladder, secs);

	return ret ? ret : derive_layout(ladder, secs, layout);
}

static void test_large_text(void)
{
	/* Sections 2, 3, 7 and one input. The 0x4200-byte stream alone is
	 * already too large for the loader's separate constant copy. */
	uint8_t pack[0xc300] = {0};
	struct res_layout layout;

	memcpy(pack, "ANEP", 4);
	memcpy(pack + 4, (uint32_t[]){1, 3, 1}, 12);
	memcpy(pack + 16, &(uint64_t){sizeof(pack)}, 8);
	memcpy(pack + 0x20, (uint64_t[]){2, 0x4000, 0x100}, 24);
	memcpy(pack + 0x40, (uint64_t[]){3, 0x4200, 0x4100}, 24);
	memcpy(pack + 0x60, (uint64_t[]){7, 0x28, 0xa0}, 24);
	memcpy(pack + 0x80, (uint64_t[]){5, 0x4000}, 16);
	memcpy(pack + 0xc0, &(uint32_t){0x4200}, 4);
	memset(pack + 0x100, 0x11, 0x4000);
	assert(pack_layout(pack, sizeof(pack), &layout) == -EFBIG);

	memcpy(pack + 0x48, &(uint64_t){0x8200}, 8);
	memcpy(pack + 0x8300, pack + 0x100, 0x4000);
	assert(pack_layout(pack, sizeof(pack), &layout) == 0);
	assert(layout.text_const == 0);
	pack[sizeof(pack) - 1] ^= 1;
	assert(pack_layout(pack, sizeof(pack), &layout) == -EFBIG);
	pack[sizeof(pack) - 1] ^= 1;
	/* Identical bytes still count as commands if section 7 says so. */
	memcpy(pack + 0xc0, &(uint32_t){0x8200}, 4);
	assert(pack_layout(pack, sizeof(pack), &layout) == -EFBIG);
	memcpy(pack + 0x50, &(uint64_t){UINT64_MAX}, 8);
	assert(pack_layout(pack, sizeof(pack), &layout) == -EINVAL);
}

static void test_multi_io(void)
{
	struct ane_h18res_dev dev = {
		.handle = fake_handle, .nsrc = 2, .ndst = 1,
		.src = { { .id = 5, .size = 1 }, { .id = 6, .size = 1 } },
		.dst = { { .id = 4, .size = 1 }, { .id = 7, .size = 1 } },
	};
	struct ane_nn nn = { .h18 = &dev };
	uint8_t a = 1, b = 2, x = 0, y = 0;
	void *inputs[] = { &a, &b }, *outputs[] = { &x, &y };

	reset_counts();
	assert(ane_exec_staged(&nn, inputs, outputs) == 0);
	assert(multi_in_count == 2 && multi_in_id[0] == 5 && multi_in_id[1] == 6);
	assert(multi_out_count == 1 && multi_out_id[0] == 4 && x == fake_out_byte);
	dev.nsrc = 1;
	dev.ndst = 2;
	assert(ane_exec_staged(&nn, inputs, outputs) == 0);
	assert(multi_out_count == 2 && multi_out_id[1] == 7 && y == fake_out_byte);
	assert(call_multi_seen == 2 && !call_io_seen && !call_one_seen);
}

int main(void)
{
	struct ane_nn *nn;
	uint8_t in[32768], out[32768];
	void *inputs[] = { in };
	void *outputs[] = { out };
	uint32_t i;

	fake_version = 0; /* ane_h18 @ ABI 0 */
	test_large_text();

	/* --- open the plain pack: RETAIN_MEM (no firmware staging here) */
	nn = __ane_init_on(FIXTURE, 3);
	assert(nn != NULL);
	assert(nn->h18 != NULL);
	assert(ane_src_count(nn) == 1 && ane_dst_count(nn) == 1);
	assert(__ane_src_size(nn, 0) == 32768);
	assert(__ane_dst_size(nn, 0) == 32768);
	assert(__ane_src_size(nn, 1) == 0);
	assert(retain_mem_seen == 1 && retain_seen == 0);
	assert(retained_embedded == 0); /* pack-plain has no embeds */

	/* --- send/exec/read: compact CALL_IO names surfaces 5 in, 4 out */
	memset(in, 0xa5, sizeof(in));
	__ane_send(nn, in, 0);
	assert(ane_exec(nn) == 0);
	assert(call_io_seen == 1 && !call_multi_seen && !call_one_seen);
	memset(out, 0, sizeof(out));
	__ane_read(nn, out, 0);
	assert(!memcmp(out, in, sizeof(out)));
	assert(ane_h18res_last_latency_ns(nn) == fake_latency);
	assert(ane_h18res_last_digest(nn) == fake_digest);

	/* --- a second exec without send still ships the staged input */
	assert(ane_exec(nn) == 0);
	assert(call_io_seen == 2);

	/* Feed each completed layer into the next, wrapping both host slots. */
	for (i = 0; i < 5; i++) {
		inputs[0] = i % 2 ? out : in;
		outputs[0] = i % 2 ? in : out;
		((uint8_t *)inputs[0])[i] = i;
		memset(outputs[0], 0, sizeof(out));
		assert(ane_exec_staged(nn, inputs, outputs) == 0);
		assert(first_input_ptr == (uintptr_t)inputs[0]);
		assert(first_output_ptr == (uintptr_t)outputs[0]);
		assert(!memcmp(out, in, sizeof(out)));
	}
	assert(call_io_seen == 7 && !call_multi_seen && !call_one_seen);

	/* A failed call may have executed. Never retry or publish bad metadata. */
	fake_io_error = EIO;
	assert(ane_exec_staged(nn, inputs, outputs) == -EIO);
	fake_io_error = 0;
	fake_short = 1;
	fake_latency++;
	fake_digest++;
	assert(ane_exec(nn) == -EPROTO);
	assert(call_io_seen == 9 && !call_multi_seen && !call_one_seen);
	assert(ane_h18res_last_latency_ns(nn) == fake_latency - 1);
	assert(ane_h18res_last_digest(nn) == fake_digest - 1);
	fake_short = 0;

	__ane_free(nn);
	assert(free_seen == 1 && freed_handle == fake_handle);

	/* --- embedded pack: RETAIN_MEM with un-embedded io table */
	reset_counts();
	nn = __ane_init_on(FIXTURE_EMBED, 3);
	assert(nn != NULL);
	assert(retain_mem_seen == 1 && retain_seen == 0);
	/* the io table the fake saw had every doff/dsize zeroed: the
	 * backend un-embedded the embedded input before RETAIN_MEM, the
	 * only form this module will call. */
	assert(retained_embedded == 0);
	assert(__ane_src_size(nn, 0) == 32768);
	__ane_send(nn, in, 0); /* embedded flag cleared by un-embed */
	assert(ane_exec(nn) == 0);
	assert(call_io_seen == 1);
	__ane_free(nn);
	test_multi_io();

	/* --- a non-ANEP file refuses at open */
	reset_counts();
	{
		char tmp[] = "/tmp/w99-notanep-XXXXXX";
		int t = mkstemp(tmp);
		assert(t >= 0);
		assert(write(t, "not an anep", 11) == 11);
		close(t);
		nn = __ane_init_on(tmp, 3);
		assert(nn == NULL);
		assert(retain_seen == 0 && retain_mem_seen == 0);
		unlink(tmp);
	}

	/* --- wrapping record counts refuse, not segfault (w7C's 96-byte
	 * repro: nsec + nio wraps u32 to 2, the old bound check passed,
	 * and the record loop ran off the end of the blob) */
	reset_counts();
	{
		uint8_t evil[0x60];
		uint8_t *opaque;
		uint64_t ladder = 0;
		struct anep_section secs[ANE_H18RES_MAX_SEC] = {0};
		struct ane_h18res_dev d;
		char tmp[] = "/tmp/w99-evilanep-XXXXXX";
		int t;

		memset(evil, 0, sizeof(evil));
		memcpy(evil, "ANEP", 4);
		memcpy(evil + 8, &(uint32_t){0x80000001U}, 4);  /* nsec */
		memcpy(evil + 12, &(uint32_t){0x80000001U}, 4); /* nio */
		memcpy(evil + 16, &(uint64_t){sizeof(evil)}, 8);

		/* through the file path, w7C's repro */
		t = mkstemp(tmp);
		assert(t >= 0);
		assert(write(t, evil, sizeof(evil)) == (ssize_t)sizeof(evil));
		close(t);
		nn = __ane_init_on(tmp, 3);
		assert(nn == NULL);
		assert(retain_seen == 0 && retain_mem_seen == 0);

		/* and directly, on a copy the compiler cannot size */
		opaque = malloc(sizeof(evil));
		assert(opaque != NULL);
		t = open(tmp, O_RDONLY);
		assert(t >= 0);
		assert(read(t, opaque, sizeof(evil)) == (ssize_t)sizeof(evil));
		close(t);
		memset(&d, 0, sizeof(d));
		assert(anep_parse(opaque, sizeof(evil), &d, &ladder, secs)
		       == -EINVAL);
		anep_unembed_inputs(opaque, sizeof(evil)); /* must return */
		free(opaque);
		unlink(tmp);
	}

	/* --- h18 resident programs must never fall through to ABI-1 ioctls */
	reset_counts();
	{
		struct ane_nn *nn2;
		struct ane_nn *pair[2];
		uint32_t h = 0;
		void *ptr = NULL;
		uint64_t bytes = 0;

		nn = __ane_init_on(FIXTURE, 3);
		nn2 = __ane_init_on(FIXTURE, 3);
		assert(nn != NULL && nn2 != NULL);
		pair[0] = nn;
		pair[1] = nn2;

		/* batch == 1 runs CALL_IO; batch > 1 refuses -ENOSYS */
		assert(ane_exec_batch(nn, 1) == 0);
		assert(call_io_seen == 1 && unexpected_ioctl_seen == 0);
		assert(ane_exec_batch(nn, 2) == -ENOSYS);
		assert(unexpected_ioctl_seen == 0);

		/* ABI-1 / ABI-2 paths must refuse without touching ioctl */
		assert(ane_exec_list(pair, NULL, NULL, 2) == -EOPNOTSUPP);
		assert(ane_io_handle(nn, 0, 0, &h) == -EOPNOTSUPP);
		assert(ane_exec_map(nn, NULL, 0) == -EOPNOTSUPP);
		assert(ane_bo_create(nn, 4096, &h) == -EOPNOTSUPP);
		ane_bo_destroy(nn, 1);
		assert(ane_exec_loop(nn, 1, 0, 0) == -EOPNOTSUPP);
		assert(ane_exec_sync(nn, 0, -1, NULL) == -ENOTSUP);
		assert(ane_resident_link(nn, nn2) == -EOPNOTSUPP);
		assert(ane_resident_group(pair, 2) == -EOPNOTSUPP);
		assert(ane_chan_map(nn, 0, 0, &ptr, &bytes) == -EOPNOTSUPP);
		assert(ane_chan_export_fd(nn, 0) == -1);
		assert(__ane_tile_send(nn, in, 0) == -EOPNOTSUPP);
		assert(__ane_tile_read(nn, out, 0) == -EOPNOTSUPP);
		assert(ane_kernel_capacity(nn) == 0);
		assert(ane_bind_kernel(nn, in, 16) == -EINVAL);
		assert(unexpected_ioctl_seen == 0);

		__ane_free(nn2);
		__ane_free(nn);
	}

	/* --- derive_layout must not truncate the 64-bit text size to u32 or
	 * wrap io_ladder; anep_parse must reject zero/overflowing IO sizes
	 * and unknown IO directions */
	{
		struct ane_h18res_dev d;
		struct res_layout layout;
		struct anep_section secs[ANE_H18RES_MAX_SEC];
		uint8_t bad[0x80];
		uint64_t ladder = 0;

		memset(&d, 0, sizeof(d));
		memset(secs, 0, sizeof(secs));
		secs[3].size = 0x100000080ULL; /* u32 cast wraps to 0x80 */
		assert(derive_layout(0x8000, secs, &layout) == -EFBIG);
		secs[3].size = 0x100000000ULL; /* u32 cast wraps to 0 */
		assert(derive_layout(0x8000, secs, &layout) == -EFBIG);
		secs[3].size = UINT64_MAX - 0x10ULL; /* align_up wraps to 0 */
		assert(derive_layout(0x8000, secs, &layout) == -EFBIG);
		secs[2].size = ANEP_CONST_BYTES;
		secs[3].size = ANEP_CONST_BYTES;
		assert(derive_layout(0x8000, secs, &layout) == 0);
		assert(layout.text_const == ANEP_CONST_BYTES);
		secs[3].size = 0x24c;
		assert(derive_layout(0x8000, secs, &layout) == 0);
		assert(layout.text_const == 0x280);
		secs[3].size = 0x140ULL;
		assert(derive_layout(UINT64_MAX - 0x10000000ULL, secs,
				     &layout) == -EFBIG);

		/* helper header: 1 section + 2 IO records = 0x80 bytes */
		memset(bad, 0, sizeof(bad));
		memcpy(bad, "ANEP", 4);
		memcpy(bad + 8, &(uint32_t){1U}, 4);
		memcpy(bad + 12, &(uint32_t){2U}, 4);
		memcpy(bad + 16, &(uint64_t){sizeof(bad)}, 8);
		/* IO 0: size wraps align_up(size, 0x4000) to 0 */
		memcpy(bad + 0x40, &(uint32_t){5U}, 4);
		memcpy(bad + 0x44, &(uint32_t){0U}, 4);
		memcpy(bad + 0x48, &(uint64_t){UINT64_MAX - 0x100ULL}, 8);
		/* IO 1: valid output */
		memcpy(bad + 0x60, &(uint32_t){4U}, 4);
		memcpy(bad + 0x64, &(uint32_t){1U}, 4);
		memcpy(bad + 0x68, &(uint64_t){0x4000ULL}, 8);
		memset(&d, 0, sizeof(d));
		memset(secs, 0, sizeof(secs));
		assert(anep_parse(bad, sizeof(bad), &d, &ladder, secs)
		       == -EINVAL);

		/* IO 0 + IO 1 aligned sizes overflow uint64_t ladder */
		memcpy(bad + 0x48, &(uint64_t){0x8000000000000000ULL}, 8);
		memcpy(bad + 0x68, &(uint64_t){0x8000000000000000ULL}, 8);
		memset(&d, 0, sizeof(d));
		memset(secs, 0, sizeof(secs));
		assert(anep_parse(bad, sizeof(bad), &d, &ladder, secs)
		       == -EINVAL);

		/* zero-byte IO surface */
		memcpy(bad + 0x48, &(uint64_t){0ULL}, 8);
		memcpy(bad + 0x68, &(uint64_t){0x4000ULL}, 8);
		memset(&d, 0, sizeof(d));
		memset(secs, 0, sizeof(secs));
		assert(anep_parse(bad, sizeof(bad), &d, &ladder, secs)
		       == -EINVAL);

		/* invalid IO direction */
		memcpy(bad + 0x44, &(uint32_t){2U}, 4);
		memcpy(bad + 0x48, &(uint64_t){0x4000ULL}, 8);
		memset(&d, 0, sizeof(d));
		memset(secs, 0, sizeof(secs));
		assert(anep_parse(bad, sizeof(bad), &d, &ladder, secs)
		       == -EINVAL);
	}

	printf("test_ane_h18res: ok\n");
	return 0;
}
