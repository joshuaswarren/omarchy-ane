// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// HOST-ONLY ABI-1 header/bind/tile memory-safety regression test: no device,
// no kernel, no hardware.
//
// Links against libane with --wrap=open,close,ioctl,mmap so /dev/accel/accel0
// is answered by a fake ABI-1 DRM node and verifies:
//   1. Truncated ANEC headers (< sizeof(struct anec)) are refused instead of
//      succeeding on a short fread().
//   2. Unvalidated src_count/dst_count that would push positional bindings
//      past TILE_COUNT (and overflow args.handles[] / nn->chans[] / tiles[])
//      are refused cleanly at init time.
//   3. Zeroed nchw[] (e.g. Parakeet islands before ane_set_oracle_nchw) and
//      R == 0 do not divide by zero in ane_tile()/ane_untile() or bypass
//      tile_fits().
//   4. Integer-overflowing or overlapping nchw[] geometries (w*2 wrap,
//      n*c*plane wrap, plane/row < h) return UINT64_MAX from
//      ane_bind_tile_span() and are refused by __ane_tile_send() /
//      __ane_tile_read().
//   5. Unallocated channels (chans[bdx].map == NULL) and non-ABI-1 handles
//      (nn->m2 / nn->v3) are safely refused without NULL-pointer memcpy UB
//      or crashes, while valid tiling still round-trips cleanly.
//   6. ane_chan_import_fd refuses a buffer smaller than the channel's surface
//      on the first import and on every import that replaces it.
*/

#include <drm.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <ane_accel.h>
#include "ane.h"
#include "ane_bind.h"

#define FAKE_NODE "/dev/accel/accel0"
#define ANEC_HDR_BYTES 0x1000u

static int fake_fd = -1;
static unsigned n_bo_inits;
static unsigned n_bo_frees;
static unsigned n_submit_sync;
static unsigned n_imports;
static uint32_t next_handle;
static int failures;

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

int __real_open(const char *path, int flags, ...);
int __real_close(int fd);
int __real_ioctl(int fd, unsigned long request, ...);
void *__real_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off);

int __wrap_open(const char *path, int flags, ...)
{
	mode_t mode = 0;

	if (flags & O_CREAT) {
		va_list ap;

		va_start(ap, flags);
		mode = (mode_t)va_arg(ap, int);
		va_end(ap);
	}
	if (!strcmp(path, FAKE_NODE)) {
		int fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);

		if (fd >= 0) {
			fake_fd = fd;
		}
		return fd;
	}
	if (!strncmp(path, "/dev/accel/", strlen("/dev/accel/"))) {
		errno = ENOENT;
		return -1;
	}
	return __real_open(path, flags, mode);
}

int __wrap_close(int fd)
{
	if (fd >= 0 && fd == fake_fd) {
		fake_fd = -1;
	}
	return __real_close(fd);
}

void *__wrap_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off)
{
	if (fd < 0 || fd != fake_fd) {
		return __real_mmap(addr, len, prot, flags, fd, off);
	}
	return __real_mmap(NULL, len, prot, MAP_PRIVATE | MAP_ANONYMOUS, -1,
			   0);
}

static int fake_ioctl(int fd, unsigned long request, void *arg)
{
	if (fd < 0 || fd != fake_fd) {
		return __real_ioctl(fd, request, arg);
	}
	switch (request) {
	case DRM_IOCTL_VERSION: {
		drm_version_t *v = arg;

		if (v->name && v->name_len >= 3) {
			memcpy(v->name, "ane", 3);
		}
		v->name_len = 3;
		v->date_len = 0;
		v->desc_len = 0;
		v->version_major = ANE_ABI_MAJOR;
		v->version_minor = 0;
		v->version_patchlevel = 0;
		return 0;
	}
	case DRM_IOCTL_ANE_BO_INIT: {
		struct drm_ane_bo_init *a = arg;

		if (!a->size) {
			errno = EINVAL;
			return -1;
		}
		a->handle = ++next_handle;
		a->offset = (uint64_t)a->handle << 32;
		n_bo_inits++;
		return 0;
	}
	case DRM_IOCTL_ANE_BO_FREE:
		n_bo_frees++;
		return 0;
	case DRM_IOCTL_PRIME_FD_TO_HANDLE: {
		struct drm_prime_handle *p = arg;

		p->handle = ++next_handle;
		n_imports++;
		n_bo_inits++; /* an imported handle needs a BO_FREE too */
		return 0;
	}
	case DRM_IOCTL_ANE_SUBMIT:
		return 0;
	case DRM_IOCTL_ANE_SUBMIT_SYNC: {
		struct drm_ane_submit_sync *s = arg;

		n_submit_sync++;
		if (s->flags & ANE_SUBMIT_SYNC_OUT_FENCE) {
			s->out_fence_fd = 42;
		}
		return 0;
	}
	default:
		errno = EINVAL;
		return -1;
	}
}

int __wrap_ioctl(int fd, unsigned long request, ...)
{
	va_list ap;
	void *arg;

	va_start(ap, request);
	arg = va_arg(ap, void *);
	va_end(ap);
	return fake_ioctl(fd, request, arg);
}

/* Mutable mirror of struct anec for crafting test fixtures. */
struct anec_mut {
	uint64_t size;
	uint32_t td_size;
	uint32_t td_count;
	uint64_t tsk_size;
	uint64_t krn_size;
	uint32_t src_count;
	uint32_t dst_count;
	uint32_t tiles[TILE_COUNT];
	uint64_t nchw[TILE_COUNT][6];
} __attribute__((__packed__, aligned(1)));

static int write_file(const char *path, const void *buf, size_t len)
{
	FILE *fp = fopen(path, "wb");
	size_t wrote;

	if (!fp) {
		return -1;
	}
	wrote = fwrite(buf, 1, len, fp);
	fclose(fp);
	return wrote == len ? 0 : -1;
}

static void make_tmp_path(char *dst, size_t cap, const char *tag)
{
	const char *dir = getenv("TMPDIR");

	if (!dir || !*dir) {
		dir = "/tmp";
	}
	snprintf(dst, cap, "%s/test_bind_safety_%s_%ld.anec", dir, tag,
		 (long)getpid());
}

static void test_truncated_header(void)
{
	char path[256];
	struct anec_mut hdr;
	struct ane_nn *nn;

	memset(&hdr, 0, sizeof(hdr));
	hdr.size = 0x4000;
	hdr.td_size = 64;
	hdr.td_count = 0;
	hdr.src_count = 1;
	hdr.dst_count = 1;
	hdr.tiles[0] = 1;

	make_tmp_path(path, sizeof(path), "trunc");
	/* Write only 64 bytes (< sizeof(struct anec)). */
	check(write_file(path, &hdr, 64) == 0, "trunc: wrote 64-byte file");
	nn = __ane_init(path, 0);
	check(nn == NULL, "trunc: __ane_init refuses truncated ANEC header");
	if (nn) {
		ane_free(nn);
	}
	unlink(path);
}

static void test_oob_surface_counts(void)
{
	char path[256];
	uint8_t *buf;
	struct anec_mut *hdr;
	struct ane_nn *nn;
	const size_t total = ANEC_HDR_BYTES + 0x4000;

	buf = calloc(1, total);
	check(buf != NULL, "oob: alloc");
	if (!buf) {
		return;
	}
	hdr = (struct anec_mut *)buf;
	hdr->size = 0x4000;
	hdr->td_size = 64;
	hdr->td_count = 0;
	hdr->tiles[0] = 1;
	/* Positional mapping places src[0] at 4 + 29 = 33 (>= TILE_COUNT=32). */
	hdr->dst_count = 29;
	hdr->src_count = 1;

	make_tmp_path(path, sizeof(path), "oob_sum");
	check(write_file(path, buf, total) == 0, "oob_sum: wrote fixture");
	nn = __ane_init(path, 0);
	check(nn == NULL,
	      "oob_sum: __ane_init refuses dst_count=29 src_count=1");
	if (nn) {
		struct ane_borrow b = { .dir = 0, .pos = 0, .bo_handle = 1 };

		(void)ane_exec_map(nn, &b, 1);
		ane_free(nn);
	}
	unlink(path);

	/* Huge src_count exceeding TILE_COUNT altogether. */
	hdr->dst_count = 0;
	hdr->src_count = 30;
	make_tmp_path(path, sizeof(path), "oob_src");
	check(write_file(path, buf, total) == 0, "oob_src: wrote fixture");
	nn = __ane_init(path, 0);
	check(nn == NULL, "oob_src: __ane_init refuses src_count=30");
	if (nn) {
		ane_free(nn);
	}
	unlink(path);
	free(buf);
}

static void test_tile_span_and_divzero(void)
{
	uint64_t zero_geo[6] = { 0, 0, 0, 0, 0, 0 };
	uint64_t w_wrap[6] = { 1, 1, 1, (1ULL << 63) + 1, 0x4000, 64 };
	uint64_t nc_wrap[6] = { 1ULL << 32, 1ULL << 32, 1, 1, 4, 4 };
	uint64_t h_wrap[6] = { 1, 1, (1ULL << 62) + 1, 2, 8, 4 };
	uint64_t short_plane[6] = { 1, 2, 4, 1, 2, 2 };
	uint64_t valid_geo[6] = { 1, 2, 3, 4, 64, 16 };
	uint16_t src[64];
	uint16_t tile[64];
	uint16_t out[64];
	char path[256];
	uint8_t *buf;
	struct anec_mut *hdr;
	struct ane_nn *nn;
	struct ane_nn fake_m2;
	const size_t total = ANEC_HDR_BYTES + 0x4000;
	uint32_t i;

	check(ane_bind_tile_span(zero_geo) == UINT64_MAX,
	      "span: zeroed nchw returns UINT64_MAX");
	check(ane_bind_tile_span(w_wrap) == UINT64_MAX,
	      "span: w*2 overflow returns UINT64_MAX");
	check(ane_bind_tile_span(nc_wrap) == UINT64_MAX,
	      "span: n*c*plane overflow returns UINT64_MAX");
	check(ane_bind_tile_span(h_wrap) == UINT64_MAX,
	      "span: h*cols*2 overflow returns UINT64_MAX");
	check(ane_bind_tile_span(short_plane) == UINT64_MAX,
	      "span: plane/row < h returns UINT64_MAX");
	check(ane_bind_tile_span(valid_geo) == 128,
	      "span: valid geometry returns exact span 128");

	/* Direct ane_tile/ane_untile with R == 0 must not SIGFPE. */
	memset(src, 0x11, sizeof(src));
	memset(tile, 0x22, sizeof(tile));
	ane_tile(src, tile, 1, 1, 1, 1, 16, 0);
	ane_untile(src, tile, 1, 1, 1, 1, 16, 0);
	check(1, "direct: ane_tile/ane_untile survive R == 0");

	/* Build a valid ABI-1 ANEC with zeroed nchw[] (like Parakeet islands)
	 * and test __ane_tile_send/__ane_tile_read against zeroed, overflowing,
	 * unallocated, and valid geometries. */
	buf = calloc(1, total);
	check(buf != NULL, "tile: alloc");
	if (!buf) {
		return;
	}
	hdr = (struct anec_mut *)buf;
	hdr->size = 0x4000;
	hdr->td_size = 64;
	hdr->td_count = 0;
	hdr->dst_count = 1;
	hdr->src_count = 2;
	hdr->tiles[0] = 1;
	hdr->tiles[4] = 1; /* dst 0 */
	hdr->tiles[5] = 1; /* src 0 */
	/* tiles[6] left 0 (unallocated src 1) to test NULL map guards. */

	make_tmp_path(path, sizeof(path), "tile");
	check(write_file(path, buf, total) == 0, "tile: wrote fixture");
	nn = __ane_init(path, 0);
	check(nn != NULL, "tile: __ane_init succeeded on valid ANEC");
	if (nn) {
		/* Zeroed nchw must return -EINVAL, not SIGFPE. */
		check(__ane_tile_send(nn, src, 0) == -EINVAL,
		      "tile: __ane_tile_send refuses zeroed nchw");
		check(__ane_tile_read(nn, out, 0) == -EINVAL,
		      "tile: __ane_tile_read refuses zeroed nchw");

		/* Overflowing w*2 geometry must return -EINVAL. */
		ane_set_oracle_nchw(nn, 5, w_wrap);
		check(__ane_tile_send(nn, src, 0) == -EINVAL,
		      "tile: __ane_tile_send refuses w*2 overflow");

		/* Overflowing n*c*plane geometry must return -EINVAL. */
		ane_set_oracle_nchw(nn, 5, nc_wrap);
		check(__ane_tile_send(nn, src, 0) == -EINVAL,
		      "tile: __ane_tile_send refuses n*c*plane overflow");

		/* Overflowing h*cols*2 geometry must return -EINVAL. */
		ane_set_oracle_nchw(nn, 5, h_wrap);
		check(__ane_tile_send(nn, src, 0) == -EINVAL,
		      "tile: __ane_tile_send refuses h*cols*2 overflow");

		/* Overlapping short plane (plane/row < h) must return -EINVAL. */
		ane_set_oracle_nchw(nn, 5, short_plane);
		check(__ane_tile_send(nn, src, 0) == -EINVAL,
		      "tile: __ane_tile_send refuses plane/row < h");

		/* Unallocated channel (map == NULL) must not UB/crash. */
		ane_set_oracle_nchw(nn, 6, valid_geo);
		__ane_send(nn, src, 1);
		check(__ane_tile_send(nn, src, 1) == -EINVAL,
		      "tile: __ane_tile_send refuses unallocated channel");

		/* Valid geometry round-trips through tile_send -> untile. */
		for (i = 0; i < 24; i++) {
			src[i] = (uint16_t)(0x1000u + i);
		}
		ane_set_oracle_nchw(nn, 5, valid_geo);
		ane_set_oracle_nchw(nn, 4, valid_geo);
		check(__ane_tile_send(nn, src, 0) == 0,
		      "tile: __ane_tile_send accepts valid geometry");
		memcpy(nn->chans[4].map, nn->chans[5].map, 128);
		memset(out, 0, sizeof(out));
		check(__ane_tile_read(nn, out, 0) == 0,
		      "tile: __ane_tile_read accepts valid geometry");
		check(memcmp(src, out, 24 * sizeof(uint16_t)) == 0,
		      "tile: valid geometry round-trips bit-identically");

		ane_free(nn);
	}
	unlink(path);
	free(buf);

	/* ABI-2/ABI-3 handles must return -EOPNOTSUPP from tile_send/read. */
	memset(&fake_m2, 0, sizeof(fake_m2));
	fake_m2.m2 = (void *)1;
	check(__ane_tile_send(&fake_m2, src, 0) == -EOPNOTSUPP,
	      "tile: __ane_tile_send returns -EOPNOTSUPP on m2 handle");
	check(__ane_tile_read(&fake_m2, out, 0) == -EOPNOTSUPP,
	      "tile: __ane_tile_read returns -EOPNOTSUPP on m2 handle");
}

/* Every byte of a surface that held something else, and the byte behind it. */
static void test_tile_bytes(void)
{
	static const uint64_t geometries[][6] = {
		{ 1, 512, 1, 1, 64, 64 },     { 2, 3, 2, 1, 200, 64 },
		{ 1, 8, 3, 16, 192, 64 },     { 2, 2, 4, 100, 1088, 256 },
		{ 1, 8, 5, 375, 3840, 768 },  { 2, 2, 5, 749, 8192, 1536 },
		{ 1, 8, 3, 128, 768, 256 },
	};
	size_t k;

	for (k = 0; k < sizeof(geometries) / sizeof(geometries[0]); k++) {
		const uint64_t *g = geometries[k];
		const uint64_t row = g[3] * 2, dense = g[0] * g[1] * g[2] * row;
		const uint64_t total = g[0] * g[1] * g[4];
		uint8_t *in = malloc(dense), *out = malloc(dense + 1);
		uint8_t *want = calloc(1, total + 1), *got = malloc(total + 1);
		char what[64];
		uint64_t i;

		check(in && out && want && got, "tile-bytes: alloc");
		if (in && out && want && got) {
			for (i = 0; i < dense; i++) {
				in[i] = (uint8_t)(i * 31 + i / 251 + 1);
				want[i / row / g[2] * g[4] +
				     i / row % g[2] * g[5] + i % row] = in[i];
			}
			want[total] = 0xaa;
			memset(got, 0xaa, total + 1);
			memset(out, 0x55, dense + 1);
			ane_tile(in, got, g[0], g[1], g[2], g[3], g[4], g[5]);
			snprintf(what, sizeof(what),
				 "tile-bytes: ane_tile, geometry %zu", k);
			check(!memcmp(got, want, total + 1), what);
			ane_untile(out, want, g[0], g[1], g[2], g[3], g[4],
				   g[5]);
			snprintf(what, sizeof(what),
				 "tile-bytes: ane_untile, geometry %zu", k);
			check(!memcmp(out, in, dense) && out[dense] == 0x55,
			      what);
		}
		free(in);
		free(out);
		free(want);
		free(got);
	}
}

static void test_tile_trailing_padding_and_sync_fence(void)
{
	/* Plane with trailing padding (P=17, R=8, H=2, W=4 -> P/R == H and
	 * R/2 == W, yet P > H*R): dense fast path must NOT fire or overread
	 * the tight 32-byte input buffer. */
	const uint64_t pad_geo[6] = { 1, 2, 2, 4, 17, 8 };
	const uint64_t odd_row_geo[6] = { 1, 1, 2, 4, 20, 9 };
	uint16_t *tight_in;
	uint16_t *tight_out;
	uint8_t *tiled;
	size_t i;
	uint8_t *buf;
	struct anec_mut *hdr;
	char path[128];
	struct ane_nn *nn;
	int out_fd = -1;

	check(ane_bind_tile_span(pad_geo) == 34,
	      "tile-pad: ane_bind_tile_span returns exact padded plane span");
	check(ane_bind_tile_span(odd_row_geo) == 20,
	      "tile-pad: ane_bind_tile_span returns exact odd-row span");

	tight_in = malloc(32);
	tight_out = malloc(32);
	tiled = malloc(34);
	check(tight_in && tight_out && tiled, "tile-pad: alloc tight buffers");
	if (tight_in && tight_out && tiled) {
		for (i = 0; i < 16; i++) {
			tight_in[i] = (uint16_t)(0x2100u + i);
		}
		memset(tiled, 0xaa, 34);
		ane_tile(tight_in, tiled, 1, 2, 2, 4, 17, 8);
		check(tiled[16] == 0 && tiled[33] == 0,
		      "tile-pad: trailing plane pad bytes zeroed");
		check(memcmp(tiled, tight_in, 16) == 0 &&
		      memcmp(tiled + 17, tight_in + 8, 16) == 0,
		      "tile-pad: planes placed at exact byte stride P");

		memset(tight_out, 0x55, 32);
		ane_untile(tight_out, tiled, 1, 2, 2, 4, 17, 8);
		check(memcmp(tight_in, tight_out, 32) == 0,
		      "tile-pad: untile recovers exact tight input");

		/* Odd row stride (R=9, W=4 -> R/2 == W, yet R > W*2). */
		memset(tiled, 0xaa, 20);
		ane_tile(tight_in, tiled, 1, 1, 2, 4, 20, 9);
		check(tiled[8] == 0 && tiled[17] == 0,
		      "tile-pad: odd row pad bytes zeroed");
		check(memcmp(tiled, tight_in, 8) == 0 &&
		      memcmp(tiled + 9, tight_in + 4, 8) == 0,
		      "tile-pad: rows placed at exact byte stride R");
		memset(tight_out, 0x55, 16);
		ane_untile(tight_out, tiled, 1, 1, 2, 4, 20, 9);
		check(memcmp(tight_in, tight_out, 16) == 0,
		      "tile-pad: odd-row untile recovers exact tight input");
	}
	free(tight_in);
	free(tight_out);
	free(tiled);

	/* ane_exec_sync with ANE_SUBMIT_SYNC_OUT_FENCE and out_fence_fd==NULL
	 * must fail with -EINVAL BEFORE issuing the ioctl (no leaked fd). */
	buf = calloc(1, ANEC_HDR_BYTES + 0x4000);
	check(buf != NULL, "sync-fence: alloc fixture");
	if (!buf) {
		return;
	}
	hdr = (struct anec_mut *)buf;
	hdr->size = 0x4000;
	hdr->td_size = 64;
	hdr->td_count = 0;
	hdr->dst_count = 1;
	hdr->src_count = 1;
	hdr->tiles[0] = 1;
	hdr->tiles[4] = 1;
	hdr->tiles[5] = 1;
	make_tmp_path(path, sizeof(path), "sync");
	check(write_file(path, buf, ANEC_HDR_BYTES + 0x4000) == 0,
	      "sync-fence: wrote fixture");
	nn = __ane_init(path, 0);
	check(nn != NULL, "sync-fence: __ane_init succeeded");
	if (nn) {
		n_submit_sync = 0;
		errno = 0;
		check(ane_exec_sync(nn, ANE_SUBMIT_SYNC_OUT_FENCE, -1, NULL) ==
			      -EINVAL &&
		      errno == EINVAL && n_submit_sync == 0,
		      "sync-fence: OUT_FENCE with NULL out_fence_fd refused before ioctl");

		check(ane_exec_sync(nn, ANE_SUBMIT_SYNC_OUT_FENCE, -1,
				    &out_fd) == 0 &&
		      n_submit_sync == 1 && out_fd == 42,
		      "sync-fence: OUT_FENCE with valid pointer succeeds");
		ane_free(nn);
	}
	unlink(path);
	free(buf);
}

/* ane_chan_import_fd on channel bdx with a buffer of `bytes`. A plain file
 * stands in for the dma-buf: both answer lseek(SEEK_END) with their size. */
static int import_sized(struct ane_nn *nn, int bdx, uint64_t bytes)
{
	FILE *fp = tmpfile();
	int saved = -2;

	check(fp != NULL, "import: tmpfile");
	if (!fp) {
		return saved;
	}
	if (ftruncate(fileno(fp), (off_t)bytes) == 0) {
		saved = ane_chan_import_fd(nn, bdx, fileno(fp));
	}
	check(saved != -2, "import: sized the stand-in buffer");
	fclose(fp);
	return saved;
}

/* An imported buffer smaller than the channel's surface lets the engine DMA
 * past its end, so every import must be checked against the surface the
 * program declares: the first one, and each one that replaces it. */
static void test_import_size_check(void)
{
	const uint64_t surface = 2 * 0x4000;
	const size_t total = ANEC_HDR_BYTES + 0x4000;
	char path[256];
	uint8_t *buf;
	struct anec_mut *hdr;
	struct ane_nn *nn;
	uint32_t own, first, second;
	int saved;

	buf = calloc(1, total);
	check(buf != NULL, "import: alloc");
	if (!buf) {
		return;
	}
	hdr = (struct anec_mut *)buf;
	hdr->size = 0x4000;
	hdr->td_size = 64;
	hdr->td_count = 0;
	hdr->dst_count = 1;
	hdr->src_count = 1;
	hdr->tiles[0] = 1;
	hdr->tiles[4] = 1; /* dst 0 */
	hdr->tiles[5] = 2; /* src 0: `surface` bytes */
	make_tmp_path(path, sizeof(path), "import");
	check(write_file(path, buf, total) == 0, "import: wrote fixture");
	free(buf);
	nn = __ane_init(path, 0);
	unlink(path);
	check(nn != NULL, "import: __ane_init succeeded");
	if (!nn) {
		return;
	}
	own = nn->chans[5].handle;

	n_imports = 0;
	check(import_sized(nn, 5, surface - 1) == -1 && n_imports == 0 &&
		      nn->chans[5].handle == own,
	      "import: a first buffer below the surface size is refused");

	saved = import_sized(nn, 5, surface);
	first = nn->chans[5].handle;
	check(saved == (int)own && n_imports == 1 && first != own,
	      "import: a first buffer of the surface size is accepted");
	ane_bo_destroy(nn, own);

	check(import_sized(nn, 5, surface - 1) == -1 && n_imports == 1 &&
		      nn->chans[5].handle == first,
	      "import: a replacement below the surface size is refused");
	check(import_sized(nn, 5, 1) == -1 && n_imports == 1 &&
		      nn->chans[5].handle == first,
	      "import: a 1-byte replacement is refused");

	saved = import_sized(nn, 5, surface);
	second = nn->chans[5].handle;
	check(saved == (int)first && second != first,
	      "import: a replacement of the surface size is accepted");
	ane_bo_destroy(nn, (uint32_t)saved);

	n_imports = 0;
	check(import_sized(nn, 6, surface) == -1 && n_imports == 0 &&
		      nn->chans[6].handle == 0,
	      "import: a channel the program does not use is refused");

	ane_free(nn);
}

int main(void)
{
	test_truncated_header();
	test_oob_surface_counts();
	test_tile_span_and_divzero();
	test_tile_bytes();
	test_tile_trailing_padding_and_sync_fence();
	test_import_size_check();
	check(n_bo_inits == n_bo_frees, "bo: every BO_INIT matched by BO_FREE");

	if (!failures) {
		printf("PASS libane-bind-safety\n");
	}
	return failures ? 1 : 0;
}
