// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#include "ane_h18res.h"
#include "../ane/h18/ane_h18_res_uapi.h"

#include <stddef.h>
#include <drm.h>
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#ifndef LIBANE_CONFIG_NO_ERR
#define ane_h18res_err(a, ...) \
	fprintf(stderr, "LIBANE: H18: ERR: " a, ##__VA_ARGS__)
#else
#define ane_h18res_err(...) \
	do {                \
	} while (0)
#endif

#define ANEP_MAGIC 0x50454E41U /* "ANEP" */
#define ANEP_CONST_BYTES 0x4000ULL
#define ANEP_HEADER 0x20ULL
#define ANEP_REC 0x20ULL
#define ANEP_MAX_BLOB ANE_H18_RES_MAX_PROG_BLOB
/* Record-count caps identical to the kernel parser in ane_h18_main.c;
 * they must gate before the table-bound check or the u32 sum wraps. */
#define ANEP_MAX_SECS 9
#define ANEP_MAX_IOS 16

/* The link layout the h18 fixtures were emitted with; io surfaces ladder
 * upward from iova_bufs by 0x4000-aligned size, text maps at the 0x8000
 * aligned ladder end, kern right behind the const window. Same defaults
 * as tools/ane_chain.py _resolve_layout (proven on h18-relu/clip). */
#define RES_BUFS_BASE 0x30000000ULL
#define RES_TEXT_CONST 0x140U

#define FW_DIR "/lib/firmware/"

struct res_layout {
	uint64_t bufs, text, kern;
	uint32_t text_const, kern_slot;
};

static inline uint32_t rd32(const void *p, uint64_t off)
{
	uint32_t v;
	memcpy(&v, (const uint8_t *)p + off, sizeof(v));
	return v;
}

static inline uint64_t rd64(const void *p, uint64_t off)
{
	uint64_t v;
	memcpy(&v, (const uint8_t *)p + off, sizeof(v));
	return v;
}

static inline uint64_t align_up(uint64_t v, uint64_t a)
{
	return (v + a - 1) & ~(a - 1);
}

struct anep_section {
	uint64_t size;
	const uint8_t *data;
};

struct anep_io {
	uint32_t id, dir;
	uint64_t size, doff, dsize;
};

/* Parse an ANEP pack: sections and io records, src/dst tables in io-table
 * order (dir 0 -> src, dir 1 -> dst), the io-surface ladder bytes, and
 * section views by id (2 = const and weights, 3 = text). Returns 0, -EINVAL on
 * a malformed pack, or -E2BIG when src/dst overflow the call ABI. */
static int anep_parse(const void *blob, uint64_t size,
		      struct ane_h18res_dev *dev,
		      uint64_t *io_ladder, struct anep_section sec[ANE_H18RES_MAX_SEC])
{
	uint32_t nsec, nio, i;

	if (size < ANEP_HEADER)
		return -EINVAL;
	if (rd32(blob, 0) != ANEP_MAGIC)
		return -EINVAL;
	if (rd64(blob, 16) != size)
		return -EINVAL;
	nsec = rd32(blob, 8);
	nio = rd32(blob, 12);
	if (!nsec || nsec > ANEP_MAX_SECS || !nio || nio > ANEP_MAX_IOS)
		return -EINVAL;
	if (ANEP_HEADER + ((uint64_t)nsec + (uint64_t)nio) * ANEP_REC > size)
		return -EINVAL;

	*io_ladder = 0;
	for (i = 0; i < nsec; i++) {
		uint64_t r = ANEP_HEADER + (uint64_t)i * ANEP_REC;
		uint32_t sid = rd32(blob, r);
		uint64_t sz = rd64(blob, r + 8);
		uint64_t off = rd64(blob, r + 16);

		if (off > size || sz > size - off)
			return -EINVAL;
		if (sid < ANE_H18RES_MAX_SEC) {
			sec[sid].size = sz;
			sec[sid].data = (const uint8_t *)blob + off;
		}
	}
	for (i = 0; i < nio; i++) {
		uint64_t r = ANEP_HEADER + ((uint64_t)nsec + i) * ANEP_REC;
		struct anep_io io;
		uint64_t aligned;

		io.id = rd32(blob, r);
		io.dir = rd32(blob, r + 4);
		io.size = rd64(blob, r + 8);
		io.doff = rd64(blob, r + 16);
		io.dsize = rd64(blob, r + 24);
		if (!io.size || io.dir > 1 || io.size > UINT64_MAX - 0x3fffULL)
			return -EINVAL;
		aligned = align_up(io.size, 0x4000);
		if (aligned > UINT64_MAX - *io_ladder)
			return -EINVAL;
		*io_ladder += aligned;
		if (io.dir == 0) {
			if (dev->nsrc >= ANE_H18RES_MAX_IO)
				return -E2BIG;
			dev->src[dev->nsrc].id = io.id;
			dev->src[dev->nsrc].size = io.size;
			dev->src[dev->nsrc].embedded = io.dsize != 0;
			dev->nsrc++;
		} else {
			if (dev->ndst >= ANE_H18RES_MAX_IO)
				return -E2BIG;
			dev->dst[dev->ndst].id = io.id;
			dev->dst[dev->ndst].size = io.size;
			dev->dst[dev->ndst].embedded = 0;
			dev->ndst++;
		}
	}
	return 0;
}

/* Zero (doff, dsize) of every embedded input record so the bound-call ABI
 * will bind them -- the only form of an embedded pack this module will
 * call at all. Mirrors _anep_unembed in tools/ane_chain.py. */
static void anep_unembed_inputs(void *blob, uint64_t size)
{
	uint32_t nsec, nio, i;

	if (size < ANEP_HEADER || rd32(blob, 0) != ANEP_MAGIC)
		return;
	nsec = rd32(blob, 8);
	nio = rd32(blob, 12);
	if (!nsec || nsec > ANEP_MAX_SECS || !nio || nio > ANEP_MAX_IOS)
		return;
	if (ANEP_HEADER + ((uint64_t)nsec + (uint64_t)nio) * ANEP_REC > size)
		return;
	for (i = 0; i < nio; i++) {
		uint64_t r = ANEP_HEADER + ((uint64_t)nsec + i) * ANEP_REC;
		uint64_t zero = 0;
		if (rd32(blob, r + 4) == 0 && rd64(blob, r + 24)) {
			memcpy((uint8_t *)blob + r + 16, &zero, 8);
			memcpy((uint8_t *)blob + r + 24, &zero, 8);
		}
	}
}

static int derive_layout(uint64_t io_ladder,
			 const struct anep_section sec[ANE_H18RES_MAX_SEC],
			 struct res_layout *layout)
{
	uint64_t text;
	uint64_t text_const;
	int kern_slot = sec[2].size > ANEP_CONST_BYTES;

	if (io_ladder > UINT64_MAX - RES_BUFS_BASE - 0x7fffULL)
		return -EFBIG;
	text = align_up(RES_BUFS_BASE + io_ladder, 0x8000);
	if (sec[3].size > ANEP_MAX_BLOB)
		return -EFBIG;
	if (sec[3].size > ANEP_CONST_BYTES) {
		uint64_t start = sec[3].size - ANEP_CONST_BYTES;

		/* A separate copy cannot fit. Verify the tail is outside the
		 * commands counted by section 7 and matches section 2. */
		if (sec[2].size < ANEP_CONST_BYTES || sec[7].size < 0x24 ||
		    rd32(sec[7].data, 0x20) > start ||
		    memcmp(sec[3].data + start, sec[2].data, ANEP_CONST_BYTES))
			return -EFBIG;
		text_const = 0;
	} else {
		text_const = sec[3].size <= RES_TEXT_CONST ? RES_TEXT_CONST
			: align_up(sec[3].size, 0x80);
	}
	layout->bufs = RES_BUFS_BASE;
	layout->text = text;
	layout->text_const = (uint32_t)text_const;
	layout->kern_slot = kern_slot;
	if (kern_slot) {
		uint64_t kern_off = align_up(sec[3].size, 0x8000);

		if (kern_off > UINT64_MAX - text)
			return -EFBIG;
		layout->kern = text + kern_off;
	} else {
		layout->kern = 0;
	}
	return 0;
}

static int res_retain_name(int fd, const char *name,
			   const struct res_layout *layout,
			   uint64_t *handle)
{
	struct ane_h18_res_retain_req req;

	memset(&req, 0, sizeof(req));
	req.version = ANE_H18_RES_ABI_VERSION;
	req.iova_bufs = layout->bufs;
	req.iova_text = layout->text;
	req.iova_kern = layout->kern;
	req.text_const = layout->text_const;
	req.kern_slot = layout->kern_slot;
	snprintf(req.name, sizeof(req.name), "%s", name);
	if (ioctl(fd, DRM_IOCTL_ANE_H18_ACCEL_RETAIN, &req) < 0)
		return -errno;
	*handle = req.handle;
	return 0;
}

static int res_retain_mem(int fd, const void *blob, uint64_t size,
			  const struct res_layout *layout,
			  uint64_t *handle)
{
	struct ane_h18_res_retain_mem_req req;

	memset(&req, 0, sizeof(req));
	req.version = ANE_H18_RES_ABI_VERSION;
	req.iova_bufs = layout->bufs;
	req.iova_text = layout->text;
	req.iova_kern = layout->kern;
	req.text_const = layout->text_const;
	req.kern_slot = layout->kern_slot;
	req.prog_ptr = (uintptr_t)blob;
	req.prog_size = size;
	if (ioctl(fd, DRM_IOCTL_ANE_H18_ACCEL_RETAIN_MEM, &req) < 0)
		return -errno;
	*handle = req.handle;
	return 0;
}

static int res_call_io(struct ane_nn *nn, struct ane_h18res_dev *dev,
		       void *const *inputs, void *const *outputs)
{
	struct ane_h18_res_call_multi_io req;
	uint32_t n_in = 0, n_out = 0, i;

	/* The driver expands CALL_IO to the same 1:1 call. Never retry a
	 * failed or short reply: the layer may already have executed. */
	if (dev->nsrc == 1 && dev->ndst == 1) {
		struct ane_h18_res_call_io one = {
			.version = ANE_H18_RES_ABI_VERSION, .handle = dev->handle,
			.in_surface_id = dev->src[0].id, .out_surface_id = dev->dst[0].id,
			.in_len = dev->src[0].size, .out_len = dev->dst[0].size,
			.in_ptr = (uintptr_t)inputs[0], .out_ptr = (uintptr_t)outputs[0],
		};
		int ret = ioctl(nn->fd, DRM_IOCTL_ANE_H18_ACCEL_CALL_IO, &one);

		if (ret < 0)
			return -errno;
		if (ret || one.output_bytes != dev->dst[0].size)
			return -EPROTO;
		dev->latency_ns = one.latency_ns;
		dev->digest = one.digest;
		return 0;
	}

	memset(&req, 0, sizeof(req));
	req.version = ANE_H18_RES_ABI_VERSION;
	req.handle = dev->handle;
	for (i = 0; i < dev->nsrc; i++) {
		if (dev->src[i].embedded || !inputs[i])
			continue;
		req.inputs[n_in].surface_id = dev->src[i].id;
		req.inputs[n_in].len = dev->src[i].size;
		req.inputs[n_in].ptr = (uintptr_t)inputs[i];
		n_in++;
	}
	for (i = 0; i < dev->ndst; i++) {
		req.outputs[n_out].surface_id = dev->dst[i].id;
		req.outputs[n_out].len = dev->dst[i].size;
		req.outputs[n_out].ptr = (uintptr_t)outputs[i];
		n_out++;
	}
	req.in_count = n_in;
	req.out_count = n_out;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_H18_ACCEL_CALL_MULTI_IO, &req) < 0)
		return -errno;
	dev->latency_ns = req.latency_ns;
	dev->digest = req.digest;
	return 0;
}

static int res_call_one(struct ane_nn *nn, struct ane_h18res_dev *dev)
{
	struct ane_h18_res_one_req req;

	memset(&req, 0, sizeof(req));
	req.version = ANE_H18_RES_ABI_VERSION;
	req.handle = dev->handle;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_H18_ACCEL_CALL_ONE, &req) < 0)
		return -errno;
	dev->latency_ns = req.latency_ns;
	dev->digest = req.digest;
	return 0;
}

static void *read_file(const char *path, uint64_t *size_out)
{
	FILE *f = fopen(path, "rb");
	void *buf;
	long sz;

	if (!f)
		return NULL;
	if (fseek(f, 0, SEEK_END) || (sz = ftell(f)) < 0 || fseek(f, 0, SEEK_SET)) {
		fclose(f);
		return NULL;
	}
	buf = malloc((size_t)sz ? (size_t)sz : 1);
	if (buf && fread(buf, 1, (size_t)sz, f) != (size_t)sz) {
		free(buf);
		buf = NULL;
	}
	fclose(f);
	if (buf)
		*size_out = (uint64_t)sz;
	return buf;
}

static const char *base_name(const char *path)
{
	const char *s = strrchr(path, '/');
	return s ? s + 1 : path;
}

/* Retain the pack: by firmware basename when /lib/firmware holds the
 * identical bytes (the unprivileged path), else RETAIN_MEM with the io
 * table's embedded records cleared (CAP_SYS_ADMIN). Embedded packs always
 * take RETAIN_MEM -- name-retain cannot un-embed and this module refuses
 * to call them. */
static int h18_retain(struct ane_nn *nn, const char *path, void *blob,
		      uint64_t size, struct ane_h18res_dev *dev,
		      const struct res_layout *layout)
{
	char fw_path[512];
	const char *name = base_name(path);
	uint64_t fw_size = 0;
	void *fw = NULL;
	int embedded = 0, ret;
	uint32_t i;

	for (i = 0; i < dev->nsrc; i++)
		embedded |= dev->src[i].embedded;

	if (!embedded && strlen(name) <= 63) {
		snprintf(fw_path, sizeof(fw_path), "%s%s", FW_DIR, name);
		fw = read_file(fw_path, &fw_size);
		if (fw && fw_size == size && !memcmp(fw, blob, size)) {
			free(fw);
			ret = res_retain_name(nn->fd, name, layout, &dev->handle);
			if (ret == -EPERM || ret == -ENOENT)
				goto mem_path;
			if (ret < 0) {
				ane_h18res_err("retain %s: %s\n", name,
					       strerror(-ret));
				return ret;
			}
			return 0;
		}
		free(fw);
	}

mem_path:
	if (embedded)
		anep_unembed_inputs(blob, size);
	ret = res_retain_mem(nn->fd, blob, size, layout, &dev->handle);
	if (ret == -EPERM) {
		ane_h18res_err(
			"retain %s: pack is not staged under " FW_DIR
			" and RETAIN_MEM needs CAP_SYS_ADMIN\n",
			name);
		return ret;
	}
	if (ret < 0) {
		ane_h18res_err("retain_mem %s: %s\n", name, strerror(-ret));
		return ret;
	}
	if (embedded)
		for (i = 0; i < dev->nsrc; i++)
			dev->src[i].embedded = 0;
	return 0;
}

int ane_h18res_open(struct ane_nn *nn, const char *path)
{
	struct ane_h18res_dev *dev;
	struct res_layout layout;
	struct anep_section sec[ANE_H18RES_MAX_SEC] = { 0 };
	uint64_t size = 0, io_ladder;
	void *blob;
	int ret;

	blob = read_file(path, &size);
	if (!blob) {
		ane_h18res_err("cannot read %s\n", path);
		return -ENOENT;
	}
	if (!size || size > ANEP_MAX_BLOB) {
		ane_h18res_err("%s: bad pack size %" PRIu64 "\n", path, size);
		free(blob);
		return -EINVAL;
	}
	dev = calloc(1, sizeof(*dev));
	if (!dev) {
		free(blob);
		return -ENOMEM;
	}
	ret = anep_parse(blob, size, dev, &io_ladder, sec);
	if (ret < 0) {
		ane_h18res_err(
			"%s: %s (h18 nodes take ANEP resident packs)\n",
			path,
			ret == -E2BIG ? "more than 8 io surfaces one way"
				      : "not an ANEP pack");
		free(dev);
		free(blob);
		return ret;
	}
	ret = derive_layout(io_ladder, sec, &layout);
	if (ret < 0) {
		ane_h18res_err(
			"%s: task stream too large for the const window layout\n",
			path);
		free(dev);
		free(blob);
		return ret;
	}
	ret = h18_retain(nn, path, blob, size, dev, &layout);
	free(blob);
	if (ret < 0) {
		free(dev);
		return ret;
	}
	for (uint32_t i = 0; i < dev->nsrc; i++)
		if (!dev->src[i].embedded) {
			dev->in_stage[i] = calloc(1, dev->src[i].size);
			if (!dev->in_stage[i])
				goto nomem;
		}
	for (uint32_t i = 0; i < dev->ndst; i++) {
		dev->out_stage[i] = calloc(1, dev->dst[i].size);
		if (!dev->out_stage[i])
			goto nomem;
	}
	nn->h18 = dev;
	/* ane_src_count/ane_dst_count read the anec header: project the
	 * resident surface counts there so index-mode callers see them
	 * (memcpy, the header's fields are const members). */
	{
		uint32_t counts[2] = { dev->nsrc, dev->ndst };
		memcpy((uint8_t *)&nn->anec + offsetof(struct anec, src_count),
		       counts, sizeof(counts));
	}
	return 0;

nomem:
	for (uint32_t i = 0; i < ANE_H18RES_MAX_IO; i++) {
		free(dev->in_stage[i]);
		free(dev->out_stage[i]);
	}
	{
		struct ane_h18_res_one_req req;
		memset(&req, 0, sizeof(req));
		req.version = ANE_H18_RES_ABI_VERSION;
		req.handle = dev->handle;
		ioctl(nn->fd, DRM_IOCTL_ANE_H18_ACCEL_FREE, &req);
	}
	free(dev);
	return -ENOMEM;
}

void ane_h18res_close(struct ane_nn *nn)
{
	struct ane_h18res_dev *dev = nn->h18;
	uint32_t i;

	if (!dev)
		return;
	if (dev->handle) {
		struct ane_h18_res_one_req req;
		memset(&req, 0, sizeof(req));
		req.version = ANE_H18_RES_ABI_VERSION;
		req.handle = dev->handle;
		ioctl(nn->fd, DRM_IOCTL_ANE_H18_ACCEL_FREE, &req);
	}
	for (i = 0; i < ANE_H18RES_MAX_IO; i++) {
		free(dev->in_stage[i]);
		free(dev->out_stage[i]);
	}
	free(dev);
	nn->h18 = NULL;
}

int ane_h18res_exec(struct ane_nn *nn)
{
	struct ane_h18res_dev *dev = nn->h18;
	uint32_t i, n_in = 0;

	if (!dev)
		return -EINVAL;
	for (i = 0; i < dev->nsrc; i++)
		if (!dev->src[i].embedded && dev->in_stage[i])
			n_in++;
	/* Programs with bidirectional IO use CALL_IO or CALL_MULTI_IO so
	 * staged inputs land and outputs come back. A program missing a
	 * direction (or whose every input is embedded) cannot fill the
	 * multi request's counts and keeps only its device-bound surfaces:
	 * CALL_ONE (digest only; reads stay zeroed). */
	if (!n_in || !dev->ndst)
		return res_call_one(nn, dev);
	return res_call_io(nn, dev, dev->in_stage, dev->out_stage);
}

int ane_h18res_exec_staged(struct ane_nn *nn, void *const *inputs,
			   void *const *outputs)
{
	struct ane_h18res_dev *dev = nn->h18;

	if (!dev->nsrc || !dev->ndst)
		return -EOPNOTSUPP;
	for (uint32_t i = 0; i < dev->nsrc; i++)
		if (dev->src[i].embedded)
			return -EOPNOTSUPP;
	return res_call_io(nn, dev, inputs, outputs);
}

uint64_t ane_h18res_src_size(struct ane_nn *nn, uint32_t idx)
{
	struct ane_h18res_dev *dev = nn->h18;
	if (!dev || idx >= dev->nsrc)
		return 0;
	return dev->src[idx].size;
}

uint64_t ane_h18res_dst_size(struct ane_nn *nn, uint32_t idx)
{
	struct ane_h18res_dev *dev = nn->h18;
	if (!dev || idx >= dev->ndst)
		return 0;
	return dev->dst[idx].size;
}

void ane_h18res_send(struct ane_nn *nn, void *from, uint32_t idx)
{
	struct ane_h18res_dev *dev = nn->h18;

	if (!dev || !from || idx >= dev->nsrc)
		return;
	if (dev->src[idx].embedded) {
		/* Naming an embedded surface EINVALs the call and wedges
		 * the domain (toxic-bind rule). Refuse here, never at the
		 * ioctl. */
		ane_h18res_err(
			"input %u is an embedded surface; this module "
			"refuses bound calls on it (issue #731)\n",
			dev->src[idx].id);
		return;
	}
	if (dev->in_stage[idx])
		memcpy(dev->in_stage[idx], from, dev->src[idx].size);
}

void ane_h18res_read(struct ane_nn *nn, void *to, uint32_t idx)
{
	struct ane_h18res_dev *dev = nn->h18;

	if (!dev || !to || idx >= dev->ndst || !dev->out_stage[idx])
		return;
	memcpy(to, dev->out_stage[idx], dev->dst[idx].size);
}

uint64_t ane_h18res_last_latency_ns(struct ane_nn *nn)
{
	return nn->h18 ? ((struct ane_h18res_dev *)nn->h18)->latency_ns : 0;
}

uint64_t ane_h18res_last_digest(struct ane_nn *nn)
{
	return nn->h18 ? ((struct ane_h18res_dev *)nn->h18)->digest : 0;
}
