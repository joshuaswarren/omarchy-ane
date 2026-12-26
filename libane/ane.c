// SPDX-License-Identifier: MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#include <asm/types.h>
#include <drm.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <ane_accel.h>
#include "ane.h"
#include "ane_m2.h"
#include "ane_bind.h"
#include "ane_m2.h"
#include "ane_v3.h"
#include "ane_h18res.h"

#ifndef LIBANE_CONFIG_NO_ERR
#define ane_err(a, ...) fprintf(stderr, "LIBANE: ERR: " a, ##__VA_ARGS__)
#else
#define ane_err(...) \
	do {         \
	} while (0)
#endif

/*
 * ANE_TRACE_TIMING set to anything but "" or "0": one stderr line per load
 * stage and per ane_exec, "LIBANE: TIMING stage=NAME ms=MS bytes=N"
 * (CLOCK_MONOTONIC; tools/ane_cold_start.py parses it). Unset: one
 * predictable branch per stage, no clock read, no output.
 */
static int trace_timing = -1;

static uint64_t timing_start(void)
{
	struct timespec ts;

	if (trace_timing < 0) {
		const char *v = getenv("ANE_TRACE_TIMING");

		trace_timing = v && *v && strcmp(v, "0");
	}
	if (!trace_timing)
		return 0;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static void timing_end(const char *stage, uint64_t start, uint64_t bytes)
{
	if (start)
		fprintf(stderr, "LIBANE: TIMING stage=%s ms=%.3f bytes=%llu\n",
			stage, (double)(timing_start() - start) / 1e6,
			(unsigned long long)bytes);
}

/*
 * ANE_LOAD_STAGED=1 restores the two-pass load: pread the payload into a
 * malloc'd staging buffer, parse the task stream there, memcpy it into the
 * buffer objects. Default (unset, empty, "0"): one pass -- the payload is
 * loaded straight into the chans[0] mapping (mmap the file and memcpy)
 * and parsed there, so a program is copied once, not twice, and no
 * staging buffer stays resident. Read once per load, not a hot path.
 * The M1 (ABI 1) path only.
 */
static int load_staged(void)
{
	const char *v = getenv("ANE_LOAD_STAGED");

	return v && *v && strcmp(v, "0");
}

#define TILE_SHIFT_DEFAULT 0xEUL /* H13 island containers: 0x4000-B units */
#define TILE_ALIGN	   0x4000UL

#define tile_align(x) 	((((uint64_t)(x)) + TILE_ALIGN - 1) & -TILE_ALIGN)
#define tile_size(nn, bdx) 	(((uint64_t)to_anec(nn)->tiles[bdx]) << (nn)->tile_shift)

#define ANEC_HEADER_SIZE   0x1000UL
#define src_bdx(nn, idx)   ((nn)->bind.src[idx])
#define dst_bdx(nn, idx)   ((nn)->bind.dst[idx])

#define MAX_ANE_DEVICES	   2
#define MAX_NODE_LEN	   30
#define MAX_NODE_COUNT	   64

static inline void *ane_malloc(const uint64_t size)
{
	void *ptr = malloc(size);
	if (ptr == NULL) {
		ane_err("failed to malloc size 0x%lx\n", size);
		return NULL;
	}
	return ptr;
}

static inline void *ane_zmalloc(const uint64_t size)
{
	void *ptr = malloc(size);
	if (ptr == NULL) {
		ane_err("failed to malloc size 0x%lx\n", size);
		return NULL;
	}
	memset(ptr, 0, size);
	return ptr;
}

static inline void set_nid(void *td, int nid)
{
	uint32_t hdr0 = *(uint32_t *)td;
	hdr0 = (hdr0 & 0xf00ffff) | ((nid & 0xff) << 16);
	memcpy(td, &hdr0, sizeof(uint32_t));
}

static inline void set_btsp_and_command(struct ane_nn *nn)
{
	const struct anec *anec = to_anec(nn);

	memcpy(nn->chans[0].map, nn->data, anec->size);

	/* do not fucking overflow */
	memcpy(nn->btsp_chan.map, nn->data, anec->td_size);
	set_nid(nn->btsp_chan.map, ANE_FIFO_NID);
}

static inline int bo_init(struct ane_nn *nn, struct ane_bo *bo)
{
	struct drm_ane_bo_init args = { .size = bo->size };
	int err = ioctl(nn->fd, DRM_IOCTL_ANE_BO_INIT, &args);
	if (err < 0) {
		ane_err("DRM_IOCTL_ANE_BO_INIT failed with 0x%x\n", err);
		return -EINVAL;
	}

	bo->handle = args.handle;
	bo->offset = args.offset;

	return 0;
}

static inline void bo_free(struct ane_nn *nn, struct ane_bo *bo)
{
	if (bo->handle) {
		struct drm_ane_bo_free args = { .handle = bo->handle };
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &args);
	}
	bo->handle = 0;
	bo->offset = 0;
}

static inline int bo_mmap(struct ane_nn *nn, struct ane_bo *bo)
{
	bo->map = mmap(0, bo->size, PROT_READ | PROT_WRITE, MAP_SHARED, nn->fd,
		       bo->offset);

	if (bo->map == MAP_FAILED) {
		bo->map = NULL;
		ane_err("failed to mmap bo size 0x%lx\n", bo->size);
		return -EINVAL;
	}

	return 0;
}

static inline void bo_munmap(struct ane_nn *nn, struct ane_bo *bo)
{
	(void)nn;
	if (bo->map) {
		munmap(bo->map, bo->size);
	}
	bo->map = NULL;
}

static inline int ane_bo_init(struct ane_nn *nn, struct ane_bo *bo)
{
	uint64_t t;
	int err;

	if (!bo->size)
		return -EINVAL;

	t = timing_start();
	err = bo_init(nn, bo);
	if (err < 0) {
		return err;
	}
	timing_end("bo_init", t, bo->size);

	t = timing_start();
	err = bo_mmap(nn, bo);
	if (err < 0) {
		bo_free(nn, bo);
		return err;
	}
	timing_end("bo_mmap", t, bo->size);

	return 0;
}

static inline void ane_bo_free(struct ane_nn *nn, struct ane_bo *bo)
{
	bo_munmap(nn, bo);
	bo_free(nn, bo);
}

static inline void ane_chan_free(struct ane_nn *nn)
{
	ane_bo_free(nn, &nn->btsp_chan);

	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		ane_bo_free(nn, &nn->chans[bdx]);
	}
}

static inline int ane_place_program(struct ane_nn *nn, const char *path);

static inline int ane_chan_init(struct ane_nn *nn, const char *path,
				int staged)
{
	const struct anec *anec = to_anec(nn);
	struct ane_bo *bo;
	uint64_t t;
	int err;

	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (anec->tiles[bdx]) {
			bo = &nn->chans[bdx];
			bo->size = tile_size(nn, bdx);
			err = ane_bo_init(nn, bo);
			if (err < 0)
				goto error;
		}
	}

	bo = &nn->btsp_chan;
	bo->size = tile_align(anec->td_size);
	err = ane_bo_init(nn, bo);
	if (err < 0)
		goto error;

	if (!staged) {
		err = ane_place_program(nn, path);
		if (err < 0) {
			ane_chan_free(nn);
		}
		return err;
	}

	t = timing_start();
	set_btsp_and_command(nn);
	timing_end("copy", t, anec->size + anec->td_size);

	return 0;

error:
	ane_err("failed to init memory-mapped channels\n");
	ane_chan_free(nn);
	return err;
}

static inline int ane_fread(const char *fname, void *data, uint64_t size)
{
	uint64_t done;
	FILE *fp = fopen(fname, "rb");
	if (!fp) {
		ane_err("failed to open file %s", fname);
		return -EINVAL;
	}

	done = fread((char *)data, sizeof(char), size, fp);
	fclose(fp);
	if (done != size) {
		ane_err("only read 0x%zx/0x%zx requested\n", done, size);
		return -EINVAL;
	}

	return 0;
}

static inline int ane_fwrite(const char *fname, void *data, uint64_t size)
{
	uint64_t done;
	FILE *fp = fopen(fname, "wb");
	if (!fp) {
		ane_err("failed to open file %s", fname);
		return -EINVAL;
	}

	done = fwrite((char *)data, sizeof(char), size, fp);
	if (done != size) {
		ane_err("only wrote 0x%zx/0x%zx requested\n", done, size);
	}

	fclose(fp);
	return 0;
}

/* Bytes read (a short file reads fewer than size), or -EINVAL. */
static inline int64_t ane_pread(const char *fname, void *data, uint64_t size,
				uint64_t offset)
{
	uint64_t done;
	FILE *fp = fopen(fname, "rb");
	if (!fp) {
		ane_err("failed to open file %s", fname);
		return -EINVAL;
	}

	/* Set the file position indicator in front of third double value. */
	if (fseek(fp, offset, SEEK_SET) != 0) {
		ane_err("fseek() failed on file %s", fname);
		fclose(fp);
		return -EINVAL;
	}

	done = fread((char *)data, sizeof(char), size, fp);
	if (done != size) {
		ane_err("only read 0x%zx/0x%zx requested\n", done, size);
	}

	fclose(fp);
	return (int64_t)done;
}

/* Bulk payload into the program buffer object (direct path). mmap the file
 * and memcpy: one userspace pass, no intermediate buffer (a pread makes the
 * kernel copy per page-cache page; the memcpy runs at mapping speed). Short
 * file: copy only what is there, the caller zeroes the tail -- the same
 * bytes the staged path's fread + memset produced. Falls back to ane_pread
 * when the file cannot be mapped. Returns bytes copied, or -EINVAL. */
static inline int64_t ane_load_payload(const char *path, void *dst,
					       uint64_t size)
{
	struct stat st;
	void *src;
	uint64_t have;
	uint64_t t;
	int64_t done = -EINVAL;
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd >= 0 && fstat(fd, &st) == 0 && st.st_size > (off_t)ANEC_HEADER_SIZE) {
		t = timing_start();
		src = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE,
			   fd, 0);
		if (src != MAP_FAILED) {
			have = (uint64_t)st.st_size - ANEC_HEADER_SIZE;
			if (have > size) {
				have = size;
			}
			timing_end("model_map", t, 0);
			t = timing_start();
			memcpy(dst, (uint8_t *)src + ANEC_HEADER_SIZE, have);
			timing_end("model_map_copy", t, have);
			done = (int64_t)have;
			munmap(src, (size_t)st.st_size);
		}
	}
	if (fd >= 0) {
		close(fd);
	}
	if (done >= 0) {
		return done;
	}
	t = timing_start();
	done = ane_pread(path, dst, size, ANEC_HEADER_SIZE);
	timing_end("model_pread_fallback", t, size);
	return done;
}

/* Direct load (default): the payload is loaded straight into the chans[0]
 * mapping -- the file's bytes land in the buffer object once, no staging
 * buffer -- then the task stream is parsed in place, and only the td copy
 * to the bootstrap channel remains. Byte-identical to the staged path: a
 * short file leaves the same zero tail, because fresh BO pages are zero. */
static inline int ane_place_program(struct ane_nn *nn, const char *path)
{
	const struct anec *anec = to_anec(nn);
	uint32_t channel;
	uint64_t need;
	uint64_t have;
	uint64_t t;
	int64_t got;

	got = ane_load_payload(path, nn->chans[0].map, anec->size);
	if (got < 0) {
		return -EINVAL;
	}
	t = timing_start();
	memset((uint8_t *)nn->chans[0].map + got, 0,
	       anec->size - (uint64_t)got);
	timing_end("model_zero_tail", t, anec->size - (uint64_t)got);

	t = timing_start();
	if (!ane_bind_init(anec, nn->chans[0].map, anec->size, &nn->bind)) {
		ane_err("%s: task stream does not name every surface; "
			"channel map is positional\n", path);
#ifdef LIBANE_CONFIG_STRICT_BIND
		return -EINVAL;
#endif
	}

	if (ane_bind_overrun(anec, nn->chans[0].map, anec->size,
			     nn->tile_shift, &channel, &need, &have)) {
		ane_err("%s: surface channel %u needs %llu bytes but is allocated "
			"%llu; refusing the program\n",
			path, channel, (unsigned long long)need,
			(unsigned long long)have);
		return -EINVAL;
	}
	timing_end("bind_check", t, anec->size);

	t = timing_start();
	memcpy(nn->btsp_chan.map, nn->chans[0].map, anec->td_size);
	set_nid(nn->btsp_chan.map, ANE_FIFO_NID);
	timing_end("copy", t, anec->td_size);

	return 0;
}

static inline int is_ane_device(int fd, int *abi_major, int *abi_minor)
{
	drm_version_t version = {};
	int err = ioctl(fd, DRM_IOCTL_VERSION, &version);
	if (err < 0) {
		ane_err("failed to get drm version with %d", err);
		return -EINVAL;
	}

	if (!version.name_len) {
		return -EINVAL;
	}
	if (version.name_len > SIZE_MAX - 1) {
		return -EINVAL;
	}

	version.name = (char *)ane_malloc(version.name_len + 1);
	if (!version.name) {
		return -ENOMEM;
	}
	version.date_len = 0;
	version.desc_len = 0;

	err = ioctl(fd, DRM_IOCTL_VERSION, &version);
	if (err < 0) {
		ane_err("failed to get drm version with %d", err);
		free(version.name);
		return -EINVAL;
	}

	/* Results might not be null-terminated strings */
	version.name[version.name_len] = '\0';
	/* The driver must be the in-tree 'ane' or a suffixed bring-up module
	   ('ane_h18', 'ane_t6021', ...). Check the name first: a driver that
	   is not an ANE is rejected before its ABI is read, so a non-ANE node
	   reporting a colliding ABI version never masquerades as this driver. */
	if (strcmp(version.name, "ane") != 0 &&
	    strncmp(version.name, "ane_", 4) != 0) {
		free(version.name);
		return -EINVAL;
	}
	free(version.name);

	/* ABI 1 is the M1 submit path; ABI 2 is the T6021 program path; ABI 3
	 * is the in-tree H15 (T8122), H16 and H17 line on the aurora node
	 * (ane_accel.h). ABI 0 is a suffixed bring-up module that declares
	 * no submit ABI: the ane_h18 resident-call module on T8152 registers
	 * no .major and reports 0.0, so without this admission every libane
	 * tool reports 'failed to find device' on chips it serves. The node
	 * opens cleanly here; its driver-private resident ioctls work on the
	 * fd, and the submit paths below refuse abi_major 0 with a named
	 * error. A versioned ABI this libane does not know is still
	 * rejected. */
	if (version.version_major != ANE_ABI_MAJOR &&
	    version.version_major != ANE_ABI_M2_MAJOR &&
	    version.version_major != ANE_ABI_V3_MAJOR &&
	    version.version_major != 0) {
		return -EINVAL;
	}

	*abi_major = version.version_major;
	if (abi_minor) {
		*abi_minor = version.version_minor;
	}
	return 0;
}

static inline int open_fd(const char *node, int *abi_major, int *abi_minor)
{
	int fd = open(node, O_RDWR | O_CLOEXEC, S_IRUSR | S_IWUSR);
	if (fd < 0) {
		return -ENODEV;
	}

	if (is_ane_device(fd, abi_major, abi_minor) < 0) {
		close(fd);
		return -EINVAL;
	}

	return fd;
}

/* True when /sys/class/accel/accelN/device/uevent binds the node to an ANE
 * driver ("ane" or "ane_*"). Used to count a node another session holds
 * exclusively (open -> -EBUSY) so dev_id stays a stable index over the
 * ANE devices on the box. */
static inline int accel_busy_is_ane(int i)
{
	char path[MAX_NODE_LEN + 64];
	char buf[1024];
	char *p;
	ssize_t n;
	int fd;

	snprintf(path, sizeof(path),
		 "/sys/class/accel/accel%d/device/uevent", i);
	fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return 0;
	}
	n = read(fd, buf, sizeof(buf) - 1);
	close(fd);
	if (n <= 0) {
		return 0;
	}
	buf[n] = '\0';
	for (p = buf; (p = strstr(p, "DRIVER=")); p += 7) {
		if (p[7] == 'a' && p[8] == 'n' && p[9] == 'e' &&
		    (p[10] == '_' || p[10] == '\n' || p[10] == '\0')) {
			return 1;
		}
	}
	return 0;
}

static inline int device_open(int dev_id, int *abi_major, int *abi_minor)
{
	int fd;
	char node[MAX_NODE_LEN];
	int found = 0;

	if (dev_id < 0 || dev_id >= MAX_ANE_DEVICES) {
		ane_err("invalid dev_id; 0 <= dev_id <= %d\n",
			MAX_ANE_DEVICES - 1);
		return -EINVAL;
	}

	for (int i = 0; i < MAX_NODE_COUNT; i++) {
		snprintf(node, MAX_NODE_LEN, "/dev/accel/accel%d", i);

		fd = open(node, O_RDWR | O_CLOEXEC, S_IRUSR | S_IWUSR);
		if (fd < 0) {
			/* An accel node held by another session (exclusive open,
			 * EBUSY) cannot be probed, but dev_id indexes the ANE
			 * devices on the box, not the openable ones -- a held
			 * node still takes a slot in the count, so a second
			 * session can reach accel1 while accel0 is in use.
			 * /sys/class/accel/accelN/device/uevent carries the
			 * bound driver name; count the node when it names an
			 * ANE driver. */
			if (errno == EBUSY && accel_busy_is_ane(i)) {
				found++;
			}
			continue;
		}
		if (is_ane_device(fd, abi_major, abi_minor) < 0) {
			close(fd);
			continue;
		}

		if (dev_id == found) {
			return fd;
		}

		found++;
		close(fd);
	}

	ane_err("failed to find device with dev_id %d\n", dev_id);
	return -ENODEV;
}

static inline void device_close(int fd)
{
	if (!(fd < 0)) {
		close(fd);
	}
}

static inline int ane_device_open(struct ane_nn *nn, int dev_id,
				  int *abi_major, int *abi_minor)
{
	int fd = device_open(dev_id, abi_major, abi_minor);
	if (fd < 0) {
		return -EINVAL;
	}

	nn->fd = fd;

	return 0;
}

static inline void ane_device_close(struct ane_nn *nn)
{
	if (!nn->fd_shared) {
		device_close(nn->fd);
	}
	nn->fd = 0;
}

/* ---- T6050 (M5 Max) enumeration on the T6021-family path ----------------- */

/* The chip table: chip dev_id -> the (DRM version major, GET_CAPS
 * chip_family) its node reports. T6050 is measured on the M5 Max (abi 3,
 * family 17, aurora GET_CAPS, 2026-11-22); T8142 (M5) shares ABI 3 and
 * family 17 (ANE_CHIP_H17); T8140 is measured on the A18 Pro (MacBook
 * Neo, j700, abi 3, family 17, aurora GET_CAPS, MacLab neo2,
 * 2026-12-12); T6041 is measured on the M4 Max (abi 3,
 * family 16, aurora GET_CAPS, MacLab m4-max-16, 2026-12-11) and T8132 on
 * the M4 (MacBook Air 13-inch j713, abi 3, family 16, GET_CAPS +
 * mul/add-512x512 fp16 bit-exact, 2026-12-12). T6000 is measured on the
 * M1 Pro (abi 1, family 13, aurora GET_CAPS + the H13 mul-512x512 fp16
 * matvec gate bit-exact, MacLab m1-pro, 2026-12-12) and T8103 on the
 * 13-inch M1 (abi 1, family 13, aurora GET_CAPS + the H13 mul-512x512
 * fp16 matvec gate bit-exact, MacLab naeems-m1-air, 2026-12-12); the
 * aurora ane.ko answers GET_CAPS on its ABI-1 nodes. T8112 is measured
 * on the M2 (MacBook Air 15-inch j415, abi 2, family 14, aurora
 * GET_CAPS + firmware bring-up, MacLab m2air15, 2026-12-12) — the ABI-2
 * node also answers GET_CAPS. */
struct ane_dev_id_row {
	uint32_t chip;
	int abi_major;
	uint32_t chip_family;
};

static const struct ane_dev_id_row ane_dev_id_table[] = {
	{ ANE_DEV_ID_T6000, ANE_ABI_MAJOR, ANE_CHIP_H13 },
	{ ANE_DEV_ID_T8103, ANE_ABI_MAJOR, ANE_CHIP_H13 },
	{ ANE_DEV_ID_T8112, ANE_ABI_M2_MAJOR, ANE_CHIP_H14 },
	{ ANE_DEV_ID_T8122, ANE_ABI_V3_MAJOR, ANE_CHIP_H15 },
	{ ANE_DEV_ID_T6041, ANE_ABI_V3_MAJOR, ANE_CHIP_H16 },
	{ ANE_DEV_ID_T8132, ANE_ABI_V3_MAJOR, ANE_CHIP_H16 },
	{ ANE_DEV_ID_T6050, ANE_ABI_V3_MAJOR, ANE_CHIP_H17 },
	{ ANE_DEV_ID_T8142, ANE_ABI_V3_MAJOR, ANE_CHIP_H17 },
	{ ANE_DEV_ID_T8140, ANE_ABI_V3_MAJOR, ANE_CHIP_H17 },
};

/* The aurora GET_CAPS argument and ioctl live in the uapi header
 * (ane/src/uapi/drm/ane_accel.h): struct ane_v3_get_caps,
 * ANE_V3_GET_CAPS_IOCTL. */

/* Read GET_CAPS from an open ane node; 0 fills family, -1 leaves it 0. */
static inline int ane_read_chip_family(int fd, uint32_t *chip_family)
{
	struct ane_v3_get_caps caps = {};

	*chip_family = 0;
	if (ioctl(fd, ANE_V3_GET_CAPS_IOCTL, &caps) < 0) {
		return -1;
	}
	if (caps.size < sizeof(caps)) {
		return -1;
	}
	*chip_family = caps.chip_family;

	return 0;
}

int ane_device_info(int dev_id, struct ane_dev_info *info)
{
	int abi_major = 0;
	int fd = device_open(dev_id, &abi_major, NULL);

	if (fd < 0) {
		return fd;
	}

	info->abi_major = abi_major;
	info->fd = fd;
	ane_read_chip_family(fd, &info->chip_family);

	return 0;
}

int ane_device_info_by_chip(uint32_t chip, struct ane_dev_info *info)
{
	const struct ane_dev_id_row *want = NULL;

	for (size_t r = 0; r < sizeof(ane_dev_id_table) / sizeof(*ane_dev_id_table); r++) {
		if (ane_dev_id_table[r].chip == chip) {
			want = &ane_dev_id_table[r];
			break;
		}
	}
	if (!want) {
		ane_err("chip dev_id 0x%x is not in the libane table\n", chip);
		return -EINVAL;
	}

	for (int i = 0; i < MAX_NODE_COUNT; i++) {
		char node[MAX_NODE_LEN];
		int abi_major = 0;
		uint32_t family = 0;
		int fd;

		snprintf(node, MAX_NODE_LEN, "/dev/accel/accel%d", i);

		fd = open_fd(node, &abi_major, NULL);
		if (fd < 0) {
			continue;
		}
		ane_read_chip_family(fd, &family);
		if (abi_major == want->abi_major && family == want->chip_family) {
			info->abi_major = abi_major;
			info->chip_family = family;
			info->fd = fd;
			return 0;
		}
		close(fd);
	}

	ane_err("no node matches chip dev_id 0x%x (abi %d, family %u)\n",
		want->chip, want->abi_major, want->chip_family);
	return -ENODEV;
}

static inline int ane_model_init(struct ane_nn *nn, const char *path,
				 int staged)
{
	struct anec *anec = to_anec(nn);
	uint32_t channel;
	uint64_t need;
	uint64_t have;
	uint64_t t = timing_start();
	int64_t got;

	if (ane_fread(path, anec, sizeof(struct anec)) < 0) {
		return -EINVAL;
	}

	/* ANEP resident packs only parse on the ABI-0 (ane_h18) backend;
	 * feeding one to the anec parser used to walk it into a segfault,
	 * so refuse by magic before any field is trusted. */
	if (!memcmp(anec, "ANEP", 4)) {
		ane_err("%s is an ANEP resident pack; those load on "
			"ane_h18 (ABI 0) nodes only\n", path);
		return -EINVAL;
	}

	if (!anec->size) {
		ane_err("invalid anec at %s\n", path);
		return -EINVAL;
	}

	if (anec->src_count > TILE_COUNT - ANE_BIND_FIRST_SURFACE ||
	    anec->dst_count > TILE_COUNT - ANE_BIND_FIRST_SURFACE ||
	    anec->src_count + anec->dst_count >
		    TILE_COUNT - ANE_BIND_FIRST_SURFACE) {
		ane_err("%s: surface counts (%u src, %u dst) exceed %u "
			"channels\n",
			path, anec->src_count, anec->dst_count,
			(unsigned)(TILE_COUNT - ANE_BIND_FIRST_SURFACE));
		return -EINVAL;
	}

	/* The program lands in chans[0] and the bootstrap copy reads td_size
	 * bytes of it: a header that does not fit there would write or read
	 * past the mapping. */
	if (anec->size > tile_size(nn, 0) || anec->td_size > anec->size) {
		ane_err("%s: program %llu B (td %u B) does not fit the %llu-B "
			"chans[0] tile\n", path, (unsigned long long)anec->size,
			anec->td_size, (unsigned long long)tile_size(nn, 0));
		return -EINVAL;
	}

	if (!staged) {
		/* Direct load: the payload lands in the chans[0] buffer
		 * object and is parsed there (ane_chan_init), so no
		 * staging buffer exists and nn->data stays NULL. */
		timing_end("model_header", t, sizeof(*anec));
		return 0;
	}

	/* 16 KiB aligned and zero past a short read, as before. pread fills
	 * the rest, so a full program pays no memset pass. */
	if (posix_memalign(&nn->data, TILE_ALIGN, anec->size)) {
		ane_err("failed to allocate 0x%llx bytes for %s\n",
			(unsigned long long)anec->size, path);
		nn->data = NULL;
		return -ENOMEM;
	}

	got = ane_pread(path, nn->data, anec->size, ANEC_HEADER_SIZE);
	if (got < 0) {
		free(nn->data);
		return -EINVAL;
	}
	memset((uint8_t *)nn->data + got, 0, anec->size - (uint64_t)got);
	timing_end("model_read", t, anec->size);

	t = timing_start();
	if (!ane_bind_init(anec, nn->data, anec->size, &nn->bind)) {
		ane_err("%s: task stream does not name every surface; "
			"channel map is positional\n", path);
#ifdef LIBANE_CONFIG_STRICT_BIND
		free(nn->data);
		return -EINVAL;
#endif
	}

	if (ane_bind_overrun(anec, nn->data, anec->size, nn->tile_shift,
			     &channel, &need, &have)) {
		ane_err("%s: surface channel %u needs %llu bytes but is allocated "
			"%llu; refusing the program\n",
			path, channel, (unsigned long long)need,
			(unsigned long long)have);
		free(nn->data);
		return -EINVAL;
	}

	timing_end("bind_check", t, anec->size);
	return 0;
}

static inline void ane_model_free(struct ane_nn *nn)
{
	free(nn->data);
}

static struct ane_nn *ane_init_common(const char *path, int dev_id,
				      uint32_t tile_shift,
				      const struct ane_m2_port_spec *ports,
				      uint32_t port_count, int shared_fd)
{
	struct ane_nn *nn;
	int abi_major = 0;
	int abi_minor = 0;
	int staged;
	uint64_t total = timing_start();
	uint64_t t;

	staged = load_staged();

	if (!tile_shift || tile_shift > 20) {
		ane_err("refusing tile shift %u (must be 1..20)\n",
			tile_shift);
		return NULL;
	}

	nn = ane_zmalloc(sizeof(struct ane_nn));
	if (!nn) {
		return NULL;
	}
	nn->tile_shift = tile_shift;

	t = timing_start();
	if (shared_fd >= 0) {
		nn->fd = shared_fd;
		nn->fd_shared = 1;
		if (is_ane_device(shared_fd, &abi_major, &abi_minor) < 0) {
			ane_err("shared fd is not an ANE device\n");
			free(nn);
			return NULL;
		}
	} else if (ane_device_open(nn, dev_id, &abi_major, &abi_minor) < 0) {
		ane_err("failed to open device with dev_id %d\n", dev_id);
		free(nn);
		return NULL;
	}
	timing_end("device_open", t, 0);

	/* ABI 2 (T6021): sections + program/procedure on the accel node; the
	 * M1 channel machinery does not apply. */
	if (abi_major == ANE_ABI_M2_MAJOR) {
		t = timing_start();
		if (ane_m2_open(nn, path, ports, port_count) < 0) {
			ane_err("failed to load ABI-2 program from %s\n",
				path);
			ane_device_close(nn);
			free(nn);
			return NULL;
		}
		timing_end("m2_open", t, 0);
		timing_end("init_total", total, 0);
		return nn;
	}

	/* ABI 3 (in-tree H15/H16/H17): HWX + 4 host sections via H16_LOAD. */
	if (abi_major == ANE_ABI_V3_MAJOR) {
		if (ports) {
			ane_err("port tables are not used on the ABI-3 HWX path\n");
			ane_device_close(nn);
			free(nn);
			return NULL;
		}
		t = timing_start();
		if (ane_v3_open(nn, path, abi_minor) < 0) {
			ane_err("failed to load ABI-3 HWX program from %s\n",
				path);
			ane_device_close(nn);
			free(nn);
			return NULL;
		}
		timing_end("v3_open", t, 0);
		timing_end("init_total", total, 0);
		return nn;
	}

	/* ABI 0 (ane_h18 resident-call, T8152): no submit ABI, but the
	 * resident ioctls on the accel node drive it -- the h18 backend
	 * retains the ANEP pack and maps the index path onto CALL_MULTI_IO.
	 * */
	if (abi_major == 0) {
		if (ports) {
			ane_err("port tables are not used on the ABI-0 "
				"resident path\n");
			ane_device_close(nn);
			free(nn);
			return NULL;
		}
		t = timing_start();
		if (ane_h18res_open(nn, path) < 0) {
			ane_device_close(nn);
			free(nn);
			return NULL;
		}
		timing_end("h18res_open", t, 0);
		timing_end("init_total", total, 0);
		return nn;
	}

	if (ports) {
		ane_err("port tables need the ABI-2 (T6021) device\n");
		ane_device_close(nn);
		free(nn);
		return NULL;
	}

	if (ane_model_init(nn, path, staged) < 0) {
		ane_err("failed to load anec from %s\n", path);
		ane_device_close(nn);
		free(nn);
		return NULL;
	}

	if (ane_chan_init(nn, path, staged) < 0) {
		ane_err("failed to init memory-mapped chans\n");
		ane_device_close(nn);
		ane_model_free(nn);
		free(nn);
		return NULL;
	}

	timing_end("init_total", total, to_anec(nn)->size);
	return nn;
}

struct ane_nn *__ane_init_shift(const char *path, int dev_id,
				uint32_t tile_shift)
{
	return ane_init_common(path, dev_id, tile_shift, NULL, 0, -1);
}

struct ane_nn *ane_m2_init_ports(const char *path,
				 const struct ane_m2_port_spec *ports,
				 uint32_t port_count, int dev_id)
{
	return ane_init_common(path, dev_id, TILE_SHIFT_DEFAULT, ports,
			       port_count, -1);
}

/* Shared-fd variants: the caller opens the accel node once and lends
 * the fd; every program on it shares one drm_file, so their GEM
 * handles live in one namespace -- the precondition for ane_exec_map
 * borrows across programs (a foreign handle number only aliases). */
struct ane_nn *__ane_init_on(const char *path, int fd)
{
	return ane_init_common(path, -1, TILE_SHIFT_DEFAULT, NULL, 0, fd);
}

struct ane_nn *ane_m2_init_ports_on(const char *path,
				    const struct ane_m2_port_spec *ports,
				    uint32_t port_count, int fd)
{
	return ane_init_common(path, -1, TILE_SHIFT_DEFAULT, ports,
			       port_count, fd);
}

struct ane_nn *__ane_init(const char *path, int dev_id)
{
	return __ane_init_shift(path, dev_id, TILE_SHIFT_DEFAULT);
}

void __ane_free(struct ane_nn *nn)
{
	if (nn->h18) {
		ane_h18res_close(nn);
	} else if (nn->m2) {
		ane_m2_close(nn);
	} else if (nn->v3) {
		ane_v3_close(nn);
	} else {
		ane_chan_free(nn);
	}
	if (!nn->fd_shared) {
		ane_device_close(nn);
	}
	ane_model_free(nn);
	free(nn);
}

/* A tile slot a linked peer's handle may take: not the command buffer (0), not
 * the kernel-buffer slot (1, the driver refuses a job that names it), and not
 * one of this program's own tiles. Link time and submit time both use this. */
static int resident_slot_free(const struct ane_nn *nn, int bdx)
{
	return bdx >= 2 && bdx < ANE_TILE_COUNT && !nn->anec.tiles[bdx];
}

static uint32_t resident_free_slots(const struct ane_nn *nn)
{
	uint32_t free_slots = 0;
	int bdx;

	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		free_slots += resident_slot_free(nn, bdx);
	}
	return free_slots > nn->nresident ? free_slots - nn->nresident : 0;
}

static int resident_has(const struct ane_nn *nn, uint32_t handle)
{
	uint32_t i;
	int bdx;

	if (nn->btsp_chan.handle == handle) {
		return 1;
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (nn->anec.tiles[bdx] && nn->chans[bdx].handle == handle) {
			return 1;
		}
	}
	for (i = 0; i < nn->nresident; i++) {
		if (nn->resident[i] == handle) {
			return 1;
		}
	}
	return 0;
}

int ane_resident_link(struct ane_nn *nn, const struct ane_nn *peer)
{
	uint32_t want[ANE_TILE_COUNT + 1];
	uint32_t n = 0, i;
	int bdx;

	if (nn == peer || nn->fd != peer->fd) {
		return -EINVAL;
	}
	if (nn->m2 || nn->v3 || nn->h18 || peer->m2 || peer->v3 || peer->h18) {
		return -EOPNOTSUPP;
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (peer->anec.tiles[bdx] && peer->chans[bdx].handle) {
			want[n++] = peer->chans[bdx].handle;
		}
	}
	if (peer->btsp_chan.handle) {
		want[n++] = peer->btsp_chan.handle;
	}
	for (i = 0; i < n; i++) {
		if (resident_has(nn, want[i])) {
			want[i] = 0;
		}
	}
	for (i = 0, bdx = 0; i < n; i++) {
		bdx += want[i] != 0;
	}
	if ((uint32_t)bdx > resident_free_slots(nn)) {
		return -ENOSPC;
	}
	for (i = 0; i < n; i++) {
		if (want[i]) {
			nn->resident[nn->nresident++] = want[i];
		}
	}
	return 0;
}

void ane_resident_clear(struct ane_nn *nn)
{
	nn->nresident = 0;
}

int ane_resident_group(struct ane_nn *const *nns, uint32_t n)
{
	int rc = 0;
	uint32_t i, j;

	for (i = 0; i < n; i++) {
		for (j = 0; j < n; j++) {
			int r;

			if (i == j) {
				continue;
			}
			r = ane_resident_link(nns[i], nns[j]);
			if (r == -ENOSPC) {
				rc = r;
			} else if (r) {
				return r;
			}
		}
	}
	return rc;
}

static int submit_names(const struct drm_ane_submit *args, uint32_t handle)
{
	int bdx;

	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (args->handles[bdx] == handle) {
			return 1;
		}
	}
	return args->btsp_handle == handle;
}

/* The ABI-1 SUBMIT, with linked peers' handles in the free tile slots. A handle
 * the job already names (an exec_map borrow of a peer's output) is not named a
 * second time. There is no retry: the driver cannot say whether an -EINVAL came
 * before or after the engine started, and a job must never run twice. Free a
 * peer only after ane_resident_clear on the programs that link it. */
static int ane_submit_resident(struct ane_nn *nn, struct drm_ane_submit *args)
{
	uint32_t e = 0;
	int bdx;

	for (bdx = 2; bdx < ANE_TILE_COUNT && e < nn->nresident; bdx++) {
		if (!resident_slot_free(nn, bdx)) {
			continue;
		}
		if (!args->handles[bdx] && !submit_names(args, nn->resident[e])) {
			args->handles[bdx] = nn->resident[e];
		}
		e++;
	}
	return ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT, args);
}

static int ane_exec_with_state_swap(struct ane_nn *nn, int swap_state,
				    uint32_t state_src_idx,
				    uint32_t state_dst_idx)
{
	const struct anec *anec = to_anec(nn);
	struct drm_ane_submit args;

	memset(&args, 0, sizeof(args));

	args.tsk_size = anec->tsk_size;
	args.td_count = anec->td_count;
	args.td_size = anec->td_size;

	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (anec->tiles[bdx]) {
			args.handles[bdx] = nn->chans[bdx].handle;
		}
	}

	if (swap_state) {
		uint32_t src = src_bdx(nn, state_src_idx);
		uint32_t dst = dst_bdx(nn, state_dst_idx);
		uint32_t handle;

		if (src >= ANE_TILE_COUNT || dst >= ANE_TILE_COUNT) {
			return -EINVAL;
		}
		handle = args.handles[src];
		args.handles[src] = args.handles[dst];
		args.handles[dst] = handle;
	}
	args.btsp_handle = nn->btsp_chan.handle;

	return ane_submit_resident(nn, &args);
}

int ane_exec_sync(struct ane_nn *nn, uint32_t flags, int in_fence_fd,
		  int *out_fence_fd)
{
	const struct anec *anec;
	struct drm_ane_submit_sync args;
	int ret;

	if (!nn) {
		errno = EINVAL;
		return -EINVAL;
	}
	if (nn->m2 || nn->v3 || nn->h18)
		return -ENOTSUP; /* ABI 1 nodes only: this is the v1 surface */
	if ((flags & ANE_SUBMIT_SYNC_OUT_FENCE) && !out_fence_fd) {
		errno = EINVAL;
		return -EINVAL;
	}

	anec = to_anec(nn);
	memset(&args, 0, sizeof(args));
	args.submit.tsk_size = anec->tsk_size;
	args.submit.td_count = anec->td_count;
	args.submit.td_size = anec->td_size;
	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (anec->tiles[bdx])
			args.submit.handles[bdx] = nn->chans[bdx].handle;
	}
	args.submit.btsp_handle = nn->btsp_chan.handle;
	args.flags = flags;
	args.in_fence_fd = in_fence_fd;

	ret = ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT_SYNC, &args);
	if (out_fence_fd)
		*out_fence_fd = ret ? -1 : args.out_fence_fd;
	return ret;
}

int ane_chan_export_fd(struct ane_nn *nn, int bdx)
{
	struct drm_prime_handle ph;

	if (!nn || bdx < 0 || bdx >= TILE_COUNT)
		return -1;
	if (nn->h18) {
		errno = EOPNOTSUPP;
		return -1;
	}
	memset(&ph, 0, sizeof(ph));
	ph.handle = nn->chans[bdx].handle;
	ph.fd = -1;
	if (ioctl(nn->fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) < 0)
		return -1;
	return ph.fd;
}

int ane_chan_import_fd(struct ane_nn *nn, int bdx, int dmabuf_fd)
{
	struct drm_prime_handle ph;
	uint64_t surface;
	uint32_t saved;
	off_t dsize;

	if (!nn || bdx < 0 || bdx >= TILE_COUNT || dmabuf_fd < 0)
		return -1;
	if (nn->h18) {
		errno = EOPNOTSUPP;
		return -1;
	}
	/* Gemini/Kilo review on the dmabuf PR: the imported buffer must be
	 * at least as large as the surface this channel feeds, or the ANE
	 * DMAs past the end. dmabuf fds answer lseek(SEEK_END). The size is
	 * the one the program declares: an import sets chans[bdx].size to 0,
	 * so that field would let any buffer replace an imported one. */
	surface = tile_size(nn, bdx);
	if (!surface) {
		fprintf(stderr,
			"ane_chan_import: channel %d has no surface; refused\n",
			bdx);
		errno = EINVAL;
		return -1;
	}
	dsize = lseek(dmabuf_fd, 0, SEEK_END);
	if (dsize < 0 || (uint64_t)dsize < surface) {
		fprintf(stderr,
			"ane_chan_import: dmabuf %lld B < surface %llu B refused\n",
			(long long)(dsize < 0 ? -1 : dsize),
			(unsigned long long)surface);
		return -1;
	}
	if (lseek(dmabuf_fd, 0, SEEK_SET) < 0)
		return -1;

	memset(&ph, 0, sizeof(ph));
	ph.fd = dmabuf_fd;
	if (ioctl(nn->fd, DRM_IOCTL_PRIME_FD_TO_HANDLE, &ph) < 0)
		return -1;
	/* keep the old handle so a caller can restore private operation;
	 * the CPU mmap/size of the replaced channel go stale here - the
	 * importer must not touch chans[bdx].map after an import (the
	 * imported memory is device-side; the CPU view belongs to the
	 * exporter). */
	saved = nn->chans[bdx].handle;
	nn->chans[bdx].handle = ph.handle;
	nn->chans[bdx].map = NULL;
	nn->chans[bdx].size = 0;
	nn->chans[bdx].offset = 0;
	return (int)saved;
}

int ane_exec(struct ane_nn *nn)
{
	uint64_t t = timing_start();
	int ret = nn->m2 ? ane_m2_exec(nn) :
		  nn->v3 ? ane_v3_exec(nn) :
		  nn->h18 ? ane_h18res_exec(nn) :
			    ane_exec_with_state_swap(nn, 0, 0, 0);

	timing_end("exec", t, 0);
	return ret;
}

int ane_exec_staged(struct ane_nn *nn, void *const *inputs,
		    void *const *outputs)
{
	if (nn->v3)
		return ane_v3_exec_staged(nn, inputs, outputs);
	if (nn->h18)
		return ane_h18res_exec_staged(nn, inputs, outputs);
	return -EOPNOTSUPP;
}

/* The BO handle bound to nn's port at direction `dir`, dir-position
 * `pos` -- the same positions send/read take. Handles are what exec
 * binds per call, so a handle taken here can be borrowed into another
 * program's exec through ane_exec_map. */
int ane_io_handle(struct ane_nn *nn, uint32_t dir, uint32_t pos,
		  uint32_t *handle)
{
	if (nn->m2) {
		return ane_m2_io_handle(nn, dir, pos, handle);
	}
	if (nn->v3 || nn->h18) {
		return -EOPNOTSUPP;
	}
	if (dir == 0 && pos < ane_src_count(nn)) {
		uint32_t bdx = src_bdx(nn, pos);

		if (bdx >= TILE_COUNT) {
			return -EINVAL;
		}
		*handle = nn->chans[bdx].handle;
		return 0;
	}
	if (dir == 1 && pos < ane_dst_count(nn)) {
		uint32_t bdx = dst_bdx(nn, pos);

		if (bdx >= TILE_COUNT) {
			return -EINVAL;
		}
		*handle = nn->chans[bdx].handle;
		return 0;
	}
	return -EINVAL;
}

int ane_io_export_fd(struct ane_nn *nn, uint32_t dir, uint32_t pos)
{
	struct drm_prime_handle ph = { .flags = DRM_CLOEXEC, .fd = -1 };
	int ret;

	if (!nn)
		return -EINVAL;
	ret = ane_io_handle(nn, dir, pos, &ph.handle);
	if (ret)
		return ret;
	return ioctl(nn->fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) < 0 ? -errno : ph.fd;
}

/* Exec with per-call handle overrides: each borrow pair redirects
 * input dir-position `in_pos` to `bo_handle`, so the consumer reads
 * whatever that BO last held -- a producer's output, or a shared
 * input -- with no host copy. On the M1 path this is the same
 * per-call handles[] mechanism the resident-state swap already uses;
 * on ABI-2 it is the io table's bo_handle. Neither loaded program's
 * buffers are touched. */
int ane_exec_map(struct ane_nn *nn, const struct ane_borrow *borrows,
		 uint32_t nborrows)
{
	const struct anec *anec;
	struct drm_ane_submit args;
	uint32_t b;
	int bdx;

	if (nn->m2) {
		return ane_m2_exec_map(nn, borrows, nborrows);
	}
	if (nn->v3 || nn->h18) {
		return -EOPNOTSUPP;
	}
	anec = to_anec(nn);
	for (b = 0; b < nborrows; b++) {
		uint32_t n = borrows[b].dir ? ane_dst_count(nn)
					    : ane_src_count(nn);
		uint32_t ch;

		if (borrows[b].dir > 1 || borrows[b].pos >= n) {
			return -EINVAL;
		}
		ch = borrows[b].dir ? dst_bdx(nn, borrows[b].pos)
				    : src_bdx(nn, borrows[b].pos);
		if (ch >= ANE_TILE_COUNT) {
			return -EINVAL;
		}
	}
	memset(&args, 0, sizeof(args));
	args.tsk_size = anec->tsk_size;
	args.td_count = anec->td_count;
	args.td_size = anec->td_size;
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (anec->tiles[bdx]) {
			args.handles[bdx] = nn->chans[bdx].handle;
		}
	}
	for (b = 0; b < nborrows; b++) {
		if (borrows[b].dir) {
			args.handles[dst_bdx(nn, borrows[b].pos)] =
				borrows[b].bo_handle;
		} else {
			args.handles[src_bdx(nn, borrows[b].pos)] =
				borrows[b].bo_handle;
		}
	}
	args.btsp_handle = nn->btsp_chan.handle;
	return ane_submit_resident(nn, &args);
}

int ane_bo_create(struct ane_nn *nn, uint64_t size, uint32_t *handle)
{
	struct drm_ane_bo_init args = { 0 };
	uint64_t alloc_size = size;

	if (!nn || !handle) {
		return -EINVAL;
	}
	if (nn->v3 || nn->h18) {
		return -EOPNOTSUPP;
	}
	if (nn->m2) {
		int err = ane_m2_bo_size(size, &alloc_size);

		if (err) {
			return err;
		}
	}
	args.size = alloc_size;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_BO_INIT, &args) < 0) {
		return -EINVAL;
	}
	*handle = args.handle;
	return 0;
}

void ane_bo_destroy(struct ane_nn *nn, uint32_t handle)
{
	struct drm_ane_bo_free args = { .handle = handle };

	if (handle && !nn->v3 && !nn->h18) {
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &args);
	}
}

/* Batched exec on the M1 (ABI 1) surface: `batch` copies of this
 * program's submit in one DRM_IOCTL_ANE_SUBMIT_BATCH. The kernel runs
 * them back to back under one engine hold, so the per-call syscall +
 * engine-acquire + inter-job idle tax drops out of every call after
 * the first. Identical submits are exactly what --repeat produces.
 * Needs a kernel with DRM_ANE_SUBMIT_BATCH (aurora-silicon/linux
 * 0x0c); older kernels answer -EINVAL/-ENOTTY and the caller falls
 * back to per-call submits. */
static int ane_v1_exec_batch(struct ane_nn *nn, uint32_t batch)
{
	const struct anec *anec = to_anec(nn);
	struct drm_ane_submit_batch args;
	struct drm_ane_submit *subs;
	uint32_t b;
	int bdx, ret, saved_errno = 0;

	if (batch < 1 || batch > DRM_ANE_SUBMIT_BATCH_MAX)
		return -EINVAL;
	subs = calloc(batch, sizeof(*subs));
	if (!subs)
		return -ENOMEM;
	for (b = 0; b < batch; b++) {
		subs[b].tsk_size = anec->tsk_size;
		subs[b].td_count = anec->td_count;
		subs[b].td_size = anec->td_size;
		for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
			if (anec->tiles[bdx])
				subs[b].handles[bdx] = nn->chans[bdx].handle;
		}
		subs[b].btsp_handle = nn->btsp_chan.handle;
	}
	memset(&args, 0, sizeof(args));
	args.submits_ptr = (uint64_t)(uintptr_t)subs;
	args.count = batch;
	ret = ioctl(nn->fd, DRM_IOCTL_ANE_SUBMIT_BATCH, &args);
	if (ret)
		saved_errno = errno;
	free(subs);
	if (ret &&
	    (saved_errno == EINVAL || saved_errno == ENOTTY ||
	     saved_errno == ENOSYS)) {
		for (b = 0; b < batch; b++) {
			ret = ane_exec_with_state_swap(nn, 0, 0, 0);
			if (ret)
				break;
		}
	} else if (ret) {
		errno = saved_errno;
	}
	return ret;
}

/* Heterogeneous exec list on the M1 (ABI 1) surface: n submits, one
 * per nn, in a single DRM_IOCTL_ANE_SUBMIT_BATCH. Each element carries
 * its own handles[] and btsp, with borrows[k] redirecting that
 * element's dir-positions the way ane_exec_map does. The kernel holds
 * the union of every element's buffers in the DART for the whole
 * list, so alternating programs stops paying the program-switch remap
 * between elements, and resident links are not needed inside a batch.
 * Same unsupported-ioctl fallback contract as ane_v1_exec_batch. */
static int ane_v1_exec_list(struct ane_nn **nns,
			    const struct ane_borrow *const *borrows,
			    const uint32_t *nborrows, uint32_t n)
{
	struct drm_ane_submit_batch args;
	struct drm_ane_submit *subs;
	uint32_t k;
	int ret, saved_errno = 0;

	if (!n || n > DRM_ANE_SUBMIT_BATCH_MAX)
		return -EINVAL;
	subs = calloc(n, sizeof(*subs));
	if (!subs)
		return -ENOMEM;
	for (k = 0; k < n; k++) {
		struct ane_nn *nn = nns[k];
		const struct anec *anec;
		uint32_t nb = nborrows ? nborrows[k] : 0;
		uint32_t b;
		int bdx;

		if (!nn || nn->m2 || nn->v3 || nn->h18 ||
		    nn->fd != nns[0]->fd ||
		    (nb && !(borrows && borrows[k]))) {
			free(subs);
			return -EOPNOTSUPP;
		}
		anec = to_anec(nn);
		for (b = 0; b < nb; b++) {
			uint32_t cnt = borrows[k][b].dir ? ane_dst_count(nn)
							 : ane_src_count(nn);
			uint32_t ch;

			if (borrows[k][b].dir > 1 ||
			    borrows[k][b].pos >= cnt) {
				free(subs);
				return -EINVAL;
			}
			ch = borrows[k][b].dir
				? dst_bdx(nn, borrows[k][b].pos)
				: src_bdx(nn, borrows[k][b].pos);
			if (ch >= ANE_TILE_COUNT) {
				free(subs);
				return -EINVAL;
			}
		}
		subs[k].tsk_size = anec->tsk_size;
		subs[k].td_count = anec->td_count;
		subs[k].td_size = anec->td_size;
		for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
			if (anec->tiles[bdx])
				subs[k].handles[bdx] = nn->chans[bdx].handle;
		}
		for (b = 0; b < nb; b++) {
			uint32_t ch = borrows[k][b].dir
				? dst_bdx(nn, borrows[k][b].pos)
				: src_bdx(nn, borrows[k][b].pos);
			subs[k].handles[ch] = borrows[k][b].bo_handle;
		}
		subs[k].btsp_handle = nn->btsp_chan.handle;
	}
	memset(&args, 0, sizeof(args));
	args.submits_ptr = (uint64_t)(uintptr_t)subs;
	args.count = n;
	ret = ioctl(nns[0]->fd, DRM_IOCTL_ANE_SUBMIT_BATCH, &args);
	if (ret)
		saved_errno = errno;
	free(subs);
	if (ret &&
	    (saved_errno == EINVAL || saved_errno == ENOTTY ||
	     saved_errno == ENOSYS)) {
		for (k = 0; k < n; k++) {
			ret = ane_exec_map(nns[k],
					   borrows ? borrows[k] : NULL,
					   nborrows ? nborrows[k] : 0);
			if (ret)
				break;
		}
	} else if (ret) {
		errno = saved_errno;
	}
	return ret;
}

/* Batched exec: `batch` calls per ioctl -- the t6021 batched exec, or
 * SUBMIT_BATCH on the M1 ABI-1 surface. The ABI-3 path has no batch
 * and refuses batch > 1. */
int ane_exec_batch(struct ane_nn *nn, uint32_t batch)
{
	uint64_t t = timing_start();
	int ret;

	if (nn->m2)
		ret = ane_m2_exec_batch(nn, batch);
	else if (batch > 1 && !nn->v3 && !nn->h18)
		ret = ane_v1_exec_batch(nn, batch);
	else if (batch > 1)
		ret = -ENOSYS;
	else if (nn->v3)
		ret = ane_v3_exec(nn);
	else if (nn->h18)
		ret = ane_h18res_exec(nn);
	else
		ret = ane_exec_with_state_swap(nn, 0, 0, 0);
	timing_end("exec", t, 0);
	return ret;
}

/* n independent calls in one driver round trip. The m2 (ABI-2) path
 * uses EXEC_LIST; M1 (ABI-1) programs use SUBMIT_BATCH, again with
 * every nn on one fd so element borrows resolve in one handle
 * namespace. Other backends return -EOPNOTSUPP and callers fall back
 * to one exec per element. */
int ane_exec_list(struct ane_nn **nns,
		  const struct ane_borrow *const *borrows,
		  const uint32_t *nborrows, uint32_t n)
{
	uint64_t t = timing_start();
	uint32_t k;
	int ret;

	if (!n || n > ANE_M2_EXEC_LIST_MAX) {
		return -EINVAL;
	}
	for (k = 0; k < n; k++) {
		if (!nns[k]) {
			return -EOPNOTSUPP;
		}
	}
	if (nns[0]->m2)
		ret = ane_m2_exec_list(nns, borrows, nborrows, n);
	else
		ret = ane_v1_exec_list(nns, borrows, nborrows, n);
	timing_end("exec", t, 0);
	return ret;
}

int ane_exec_loop(struct ane_nn *nn, uint32_t iterations,
		  uint32_t state_src_idx, uint32_t state_dst_idx)
{
	if (nn->m2 || nn->v3 || nn->h18)
		return -EOPNOTSUPP;
	if (!iterations || state_src_idx >= ane_src_count(nn) ||
	    state_dst_idx >= ane_dst_count(nn)) {
		return -EINVAL;
	}
	if (__ane_src_size(nn, state_src_idx) !=
	    __ane_dst_size(nn, state_dst_idx)) {
		return -EINVAL;
	}
	for (uint32_t iteration = 0; iteration < iterations; iteration++) {
		int ret = ane_exec_with_state_swap(nn, iteration & 1,
						   state_src_idx,
						   state_dst_idx);
		if (ret < 0) {
			return ret;
		}
	}
	return 0;
}

uint64_t ane_kernel_capacity(struct ane_nn *nn)
{
	const struct anec *anec;
	uint64_t offset;

	if (!nn || nn->m2 || nn->v3 || nn->h18 || !nn->chans[0].map) {
		return 0;
	}
	anec = to_anec(nn);
	offset = (anec->tsk_size + 15) & ~15ULL;
	return offset <= nn->chans[0].size ? nn->chans[0].size - offset : 0;
}

int ane_bind_kernel(struct ane_nn *nn, const void *from, uint64_t size)
{
	const struct anec *anec;
	uint64_t offset;
	uint64_t capacity;

	if (!nn || nn->m2 || nn->v3 || nn->h18 || !nn->chans[0].map || !from)
		return -EINVAL;
	anec = to_anec(nn);
	offset = (anec->tsk_size + 15) & ~15ULL;
	capacity = ane_kernel_capacity(nn);
	if (size > capacity || offset + size > nn->chans[0].size)
		return -EINVAL;
	if (size)
		memcpy((uint8_t *)nn->chans[0].map + offset, from, size);
	return 0;
}

#ifndef LIBANE_CONFIG_NO_INDEX_CHECK
#define INDEX_CHECK(cnt, idx, ret)                                             \
	({                                                                     \
		if (idx >= cnt) {                                              \
			ane_err("tried to index %d but max is %d; bailing.\n", \
				idx, cnt);                                     \
			return ret;                                            \
		}                                                              \
	})
#else
#define INDEX_CHECK(nn, idx, ret) \
	do {                      \
	} while (0)
#endif /* LIBANE_CONFIG_NO_INDEX_CHECK */

uint64_t __ane_src_size(struct ane_nn *nn, const uint32_t idx)
{
	uint32_t bdx;

	if (nn->m2) {
		return ane_m2_src_size(nn, idx);
	}
	if (nn->v3) {
		return ane_v3_src_size(nn, idx);
	}
	if (nn->h18) {
		return ane_h18res_src_size(nn, idx);
	}
	INDEX_CHECK(ane_src_count(nn), idx, 0);
	bdx = src_bdx(nn, idx);
	if (bdx >= TILE_COUNT) {
		return 0;
	}
	return tile_size(nn, bdx);
}

uint64_t __ane_dst_size(struct ane_nn *nn, const uint32_t idx)
{
	uint32_t bdx;

	if (nn->m2) {
		return ane_m2_dst_size(nn, idx);
	}
	if (nn->v3) {
		return ane_v3_dst_size(nn, idx);
	}
	if (nn->h18) {
		return ane_h18res_dst_size(nn, idx);
	}
	INDEX_CHECK(ane_dst_count(nn), idx, 0);
	bdx = dst_bdx(nn, idx);
	if (bdx >= TILE_COUNT) {
		return 0;
	}
	return tile_size(nn, bdx);
}

/* The M2 port model, not the ANEC header, counts the M2 io: the header
 * of an Apple-compiled ANEC records one output however many the port
 * table binds, so the legacy index check would skip every later one. */
void __ane_send(struct ane_nn *nn, void *from, const uint32_t idx)
{
	uint32_t bdx;
	uint64_t sz;

	if (nn->m2) {
		ane_m2_send(nn, from, idx);
		return;
	}
	if (nn->v3) {
		ane_v3_send(nn, from, idx);
		return;
	}
	if (nn->h18) {
		ane_h18res_send(nn, from, idx);
		return;
	}
	INDEX_CHECK(ane_src_count(nn), idx, );
	bdx = src_bdx(nn, idx);
	if (bdx >= TILE_COUNT || !nn->chans[bdx].map || !from) {
		return;
	}
	sz = tile_size(nn, bdx);
	if (sz) {
		memcpy(nn->chans[bdx].map, from, sz);
	}
}

void __ane_read(struct ane_nn *nn, void *to, const uint32_t idx)
{
	uint32_t bdx;
	uint64_t sz;

	if (nn->m2) {
		ane_m2_read(nn, to, idx);
		return;
	}
	if (nn->v3) {
		ane_v3_read(nn, to, idx);
		return;
	}
	if (nn->h18) {
		ane_h18res_read(nn, to, idx);
		return;
	}
	INDEX_CHECK(ane_dst_count(nn), idx, );
	bdx = dst_bdx(nn, idx);
	if (bdx >= TILE_COUNT || !nn->chans[bdx].map || !to) {
		return;
	}
	sz = tile_size(nn, bdx);
	if (sz) {
		memcpy(to, nn->chans[bdx].map, sz);
	}
}

int ane_chan_map(struct ane_nn *nn, int dir, uint32_t idx, void **out_ptr,
		 uint64_t *out_bytes)
{
	uint32_t bdx;

	if (!nn || !out_ptr || !out_bytes)
		return -EINVAL;
	if (nn->m2)
		return ane_m2_chan_map(nn, dir, idx, out_ptr, out_bytes);
	if (nn->v3)
		return ane_v3_chan_map(nn, dir, idx, out_ptr, out_bytes);
	if (nn->h18)
		return -EOPNOTSUPP;
	if (dir != 0 && dir != 1)
		return -EINVAL;
	if (dir == 0) {
		INDEX_CHECK(ane_src_count(nn), idx, -EINVAL);
		bdx = src_bdx(nn, idx);
	} else {
		INDEX_CHECK(ane_dst_count(nn), idx, -EINVAL);
		bdx = dst_bdx(nn, idx);
	}
	if (bdx >= TILE_COUNT)
		return -EINVAL;
	*out_ptr = nn->chans[bdx].map;
	*out_bytes = tile_size(nn, bdx);
	if (!*out_ptr)
		return -EINVAL;
	return 0;
}

/* Rows this long are not worth writing twice: ane_tile clears only the gap
 * behind each one. Below it, one memset of the surface beats a call per row.
 * Measured with tools/ane_tile_abba.c. */
#define TILE_LONG_ROW 256

/* The rows of a [N, C, 1, 1] surface are 2 bytes. A constant length makes that
 * a load and a store in place of a call. */
static inline void copy_row(uint8_t *dst, const uint8_t *src,
			    const uint64_t bytes)
{
	if (bytes == sizeof(uint16_t))
		memcpy(dst, src, sizeof(uint16_t));
	else
		memcpy(dst, src, bytes);
}

// clang-format off
void ane_tile(void *data, void *tile, const uint64_t N, const uint64_t C,
	      const uint64_t H, const uint64_t W, const uint64_t P,
	      const uint64_t R)
{
	uint64_t row_bytes, min_plane, nc, total_tile, dense_elems, total_dense;
	const uint8_t *src_base;
	uint8_t *dst_base;

	if (!data || !tile || !N || !C || !H || !W || !R) {
		return;
	}

	if (__builtin_mul_overflow(W, (uint64_t)sizeof(uint16_t), &row_bytes) ||
	    R < row_bytes ||
	    __builtin_mul_overflow(H, R, &min_plane) || P < min_plane ||
	    __builtin_mul_overflow(N, C, &nc) ||
	    __builtin_mul_overflow(nc, P, &total_tile) ||
	    __builtin_mul_overflow(nc, H, &dense_elems) ||
	    __builtin_mul_overflow(dense_elems, row_bytes, &total_dense)) {
		return;
	}

	if (R == row_bytes && P == min_plane) {
		memcpy(tile, data, total_dense);
		return;
	}

	if (row_bytes < TILE_LONG_ROW)
		memset(tile, 0, total_tile);
	src_base = (const uint8_t *)data;
	dst_base = (uint8_t *)tile;

	for (uint64_t n = 0; n < N; n++) {
		for (uint64_t c = 0; c < C; c++) {
			uint64_t plane_idx = n * C + c;
			for (uint64_t h = 0; h < H; h++) {
				const uint8_t *src = src_base +
					(plane_idx * H + h) * row_bytes;
				uint8_t *dst = dst_base +
					plane_idx * P + h * R;
				copy_row(dst, src, row_bytes);
				if (row_bytes >= TILE_LONG_ROW)
					memset(dst + row_bytes, 0,
					       (h + 1 < H ? R : P - h * R) -
						       row_bytes);
			}
		}
	}
	return;
}

void ane_untile(void *data, void *tile, const uint64_t N, const uint64_t C,
		const uint64_t H, const uint64_t W, const uint64_t P,
		const uint64_t R)
{
	uint64_t row_bytes, min_plane, nc, total_tile, dense_elems, total_dense;
	const uint8_t *src_base;
	uint8_t *dst_base;

	if (!data || !tile || !N || !C || !H || !W || !R) {
		return;
	}

	if (__builtin_mul_overflow(W, (uint64_t)sizeof(uint16_t), &row_bytes) ||
	    R < row_bytes ||
	    __builtin_mul_overflow(H, R, &min_plane) || P < min_plane ||
	    __builtin_mul_overflow(N, C, &nc) ||
	    __builtin_mul_overflow(nc, P, &total_tile) ||
	    __builtin_mul_overflow(nc, H, &dense_elems) ||
	    __builtin_mul_overflow(dense_elems, row_bytes, &total_dense)) {
		return;
	}

	if (R == row_bytes && P == min_plane) {
		memcpy(data, tile, total_dense);
		return;
	}

	src_base = (const uint8_t *)tile;
	dst_base = (uint8_t *)data;

	for (uint64_t n = 0; n < N; n++) {
		for (uint64_t c = 0; c < C; c++) {
			uint64_t plane_idx = n * C + c;
			for (uint64_t h = 0; h < H; h++) {
				const uint8_t *src = src_base +
					plane_idx * P + h * R;
				uint8_t *dst = dst_base +
					(plane_idx * H + h) * row_bytes;
				copy_row(dst, src, row_bytes);
			}
		}
	}
	return;
}

void ane_set_oracle_nchw(struct ane_nn *nn, uint32_t ch, const uint64_t nchw[6])
{
	if (ch >= TILE_COUNT) {
		return;
	}
	for (uint32_t i = 0; i < 6; i++) {
		nn->anec.nchw[ch][i] = nchw[i];
	}
}
// clang-format on

/* ane_tile/ane_untile write and read the whole header geometry of a channel;
 * refuse one whose span runs past the channel's mapping. */
static int tile_fits(struct ane_nn *nn, const int bdx)
{
	const struct anec *anec = to_anec(nn);
	uint64_t geometry[6];
	uint64_t span;

	if (bdx < 0 || bdx >= TILE_COUNT || !nn->chans[bdx].map)
		return 0;
	for (int i = 0; i < 6; i++)
		geometry[i] = anec->nchw[bdx][i];
	span = ane_bind_tile_span(geometry);
	if (span != UINT64_MAX && span <= nn->chans[bdx].size)
		return 1;
	ane_err("channel %d geometry spans %llu bytes past its %llu-byte "
		"mapping; refusing the transfer\n",
		bdx, (unsigned long long)span,
		(unsigned long long)nn->chans[bdx].size);
	return 0;
}

int __ane_tile_send(struct ane_nn *nn, void *from, const uint32_t idx)
{
	const struct anec *anec;
	int bdx;

	if (!nn || !from)
		return -EINVAL;
	if (nn->m2 || nn->v3 || nn->h18)
		return -EOPNOTSUPP;
	anec = to_anec(nn);
	INDEX_CHECK(ane_src_count(nn), idx, -EINVAL);
	bdx = src_bdx(nn, idx);
	if (!tile_fits(nn, bdx))
		return -EINVAL;
	ane_tile(from, nn->chans[bdx].map, anec->nchw[bdx][0],
		 anec->nchw[bdx][1], anec->nchw[bdx][2], anec->nchw[bdx][3],
		 anec->nchw[bdx][4], anec->nchw[bdx][5]);
	return 0;
}

int __ane_tile_read(struct ane_nn *nn, void *to, const uint32_t idx)
{
	const struct anec *anec;
	int bdx;

	if (!nn || !to)
		return -EINVAL;
	if (nn->m2 || nn->v3 || nn->h18)
		return -EOPNOTSUPP;
	anec = to_anec(nn);
	INDEX_CHECK(ane_dst_count(nn), idx, -EINVAL);
	bdx = dst_bdx(nn, idx);
	if (!tile_fits(nn, bdx))
		return -EINVAL;
	ane_untile(to, nn->chans[bdx].map, anec->nchw[bdx][0],
		   anec->nchw[bdx][1], anec->nchw[bdx][2], anec->nchw[bdx][3],
		   anec->nchw[bdx][4], anec->nchw[bdx][5]);
	return 0;
}
