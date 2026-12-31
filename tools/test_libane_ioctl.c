// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#include <drm.h>
#include <errno.h>
#include <fcntl.h>
#include <malloc.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <ane_accel.h>
#include "ane.h"
#include "ane_m2.h"
#include "ane_sha256.h"

/*
// HOST-ONLY ioctl argument check: no device, no kernel, no hardware.
//
// libane is compiled into this program with -ftrivial-auto-var-init=pattern
// (tools/Makefile), so a stack member that libane does not set holds 0xfe
// bytes, every run. The link wraps open, ioctl and mmap: open of
// /dev/accel/accel0 gives a fake DRM node (any other accel node is refused,
// so no real device is opened), and the fake answers DRM_IOCTL_VERSION and
// every ANE ioctl. Like the in-tree drivers, it refuses a nonzero pad,
// flags or reserved member with -EINVAL, and it checks that every BO handle
// is freed exactly once. The program file is a real H14 fixture. Nothing
// executes it: the fake checks only the argument structs.
//
// usage: test_libane_ioctl [fixtures-dir]   (default ../fixtures/h14-anec)
*/

#define FAKE_NODE "/dev/accel/accel0"
#define MAX_BOS 1024

int __real_open(const char *path, int flags, ...);
int __real_close(int fd);
int __real_ioctl(int fd, unsigned long request, ...);
void *__real_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off);

static int abi_major;
static int fake_fd = -1;
/* Every device open registers its fd: a session (and this test) holds
 * several nns open at once, and an ioctl must be answered for each of
 * them, not only the latest. */
#define MAX_FAKE_FDS 64
static int fake_fds[MAX_FAKE_FDS];
static unsigned n_fake_fds;
static int mmap_countdown; /* nonzero: the Nth mmap of the fake node fails */
static int failures;
static uint32_t next_handle;
static uint8_t live[MAX_BOS + 1];

static int fake_fd_p(int fd)
{
	unsigned i;

	for (i = 0; i < n_fake_fds; i++) {
		if (fake_fds[i] == fd) {
			return 1;
		}
	}
	return 0;
}

/* Driver-lifetime emulation for the section-release case: page-aligned
 * byte accounting (bo_total_bytes), a firmware hold (a BO whose IOVA rode
 * a sent LOAD_PROGRAM keeps its bytes counted until reboot, never freed),
 * and dedup of byte-identical PROG_LOADs by a digest over every section's
 * id, size and bytes. A dedup hit returns the cached program id and never
 * marks its BOs fw_ref -- exactly ane_t6021_rtclient_main.c. */
static uint64_t held_bytes;
static uint64_t bo_bytes[MAX_BOS + 1];
static uint8_t fw_ref[MAX_BOS + 1];
static uint8_t is_sec[MAX_BOS + 1]; /* rode a PROG_LOAD section list */
static unsigned live_sec_bos;
static uint8_t *bo_map[MAX_BOS + 1]; /* fake mmap base per handle */
static uint64_t bo_map_len[MAX_BOS + 1];

/* Every BO_INIT size in order: the section-allocation order test reads
 * the first six of an open. */
#define MAX_INIT_SIZES 4096
static uint64_t init_sizes[MAX_INIT_SIZES];
static unsigned n_init_sizes;

static struct {
	uint8_t digest[ANE_SHA256_LEN];
	uint32_t prog_id;
} fake_progs[64];
static unsigned fake_nprogs;
static uint32_t next_prog_id;

/* PROG_LOOKUP modelling. The registry key must be the SAME digest
 * libane presents with PROG_LOOKUP, so the fake hashes the section
 * bytes it reads from the BO maps with the same SHA-256 construction
 * libane uses (u64 id, u64 size, bytes, sections in order). */
static int fake_lookup_enotty;	/* kernel without PROG_LOOKUP */
static int fake_release_errno;	/* non-zero: PROG_RELEASE fails with errno */
static unsigned fake_release_calls;
static uint32_t fake_last_release_id;
static int fail_next_proc_create;
static int fake_quarantine;	/* quarantined firmware refuses */
static int fake_quarantine_on_lookup;
/* Models the race w7K called out: the device quarantines WHILE a
 * lookup sits in its critical section. The fake's lookup handler
 * flips the flag itself, so a check outside the critical section
 * would miss it and wrongly return a hit. */
static int fail_next_prog_load;	/* a failed load publishes nothing */

static uint64_t page_align64(uint64_t v)
{
	return (v + 0x3fffull) & ~0x3fffull;
}

static void check(int cond, const char *what)
{
	if (!cond) {
		printf("FAIL %s\n", what);
		failures++;
	}
}

static int refuse(const char *what, uint64_t value)
{
	printf("FAIL %s = %#llx (the in-tree driver returns -EINVAL)\n", what,
	       (unsigned long long)value);
	failures++;
	errno = EINVAL;
	return -1;
}

int __wrap_open(const char *path, int flags, ...)
{
	mode_t mode = 0;
	va_list ap;

	if (flags & O_CREAT) {
		va_start(ap, flags);
		mode = (mode_t)va_arg(ap, int);
		va_end(ap);
	}
	if (!strcmp(path, FAKE_NODE)) {
		fake_fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);
		if (fake_fd >= 0 && n_fake_fds < MAX_FAKE_FDS) {
			fake_fds[n_fake_fds++] = fake_fd;
		}
		return fake_fd;
	}
	if (!strncmp(path, "/dev/accel/", strlen("/dev/accel/"))) {
		errno = ENOENT;
		return -1;
	}
	return __real_open(path, flags, mode);
}

/* A closed fd leaves the fake: its number is reused by the next open, and
 * a real file that gets it must not be answered (or mapped) by the fake. */
int __wrap_close(int fd)
{
	unsigned i;

	for (i = 0; i < n_fake_fds; i++) {
		if (fake_fds[i] == fd) {
			memmove(&fake_fds[i], &fake_fds[i + 1],
				(n_fake_fds - i - 1) * sizeof(fake_fds[0]));
			n_fake_fds--;
			break;
		}
	}
	return __real_close(fd);
}

void *__wrap_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off)
{
	if (!fake_fd_p(fd)) {
		return __real_mmap(addr, len, prot, flags, fd, off);
	}
	if (mmap_countdown && --mmap_countdown == 0) {
		errno = ENOMEM;
		return MAP_FAILED;
	}
	/* The fake hands out offsets of handle<<32; remember each base so
	 * a PROG_LOAD can read the bytes it must hash. */
	{
		void *base = __real_mmap(NULL, len, PROT_READ | PROT_WRITE,
					 MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

		if (base != MAP_FAILED && (off >> 32) <= MAX_BOS) {
			bo_map[off >> 32] = base;
			bo_map_len[off >> 32] = len;
		}
		return base;
	}
}

static int fake_version(drm_version_t *v)
{
	if (v->name && v->name_len >= 3) {
		memcpy(v->name, "ane", 3);
	}
	v->name_len = 3;
	v->date_len = 0;
	v->desc_len = 0;
	v->version_major = abi_major;
	v->version_minor = 0;
	v->version_patchlevel = 0;
	return 0;
}

static int fake_bo_init(struct drm_ane_bo_init *a)
{
	if (a->pad) {
		return refuse("drm_ane_bo_init.pad", a->pad);
	}
	if (!a->size || next_handle == MAX_BOS) {
		return refuse("drm_ane_bo_init.size", a->size);
	}
	a->handle = ++next_handle;
	a->offset = (uint64_t)a->handle << 32;
	live[a->handle] = 1;
	bo_bytes[a->handle] = page_align64(a->size);
	held_bytes += bo_bytes[a->handle];
	if (n_init_sizes < MAX_INIT_SIZES) {
		init_sizes[n_init_sizes++] = a->size;
	}
	return 0;
}

static int fake_bo_free(const struct drm_ane_bo_free *a)
{
	if (a->pad) {
		return refuse("drm_ane_bo_free.pad", a->pad);
	}
	if (!a->handle || a->handle > next_handle || !live[a->handle]) {
		return refuse("drm_ane_bo_free.handle (not live)", a->handle);
	}
	live[a->handle] = 0;
	bo_map[a->handle] = NULL;
	bo_map_len[a->handle] = 0;
	if (is_sec[a->handle]) {
		is_sec[a->handle] = 0;
		live_sec_bos--;
	}
	if (fw_ref[a->handle]) {
		/* The firmware received this IOVA: like
		 * ane_t6021_bo_release, the bytes stay held until reboot. */
		fw_ref[a->handle] = 0;
		return 0;
	}
	held_bytes -= bo_bytes[a->handle];
	bo_bytes[a->handle] = 0;
	return 0;
}

static unsigned allocations;
void *__real_malloc(size_t size);
void *__real_calloc(size_t count, size_t size);

void *__wrap_malloc(size_t size)
{
	allocations++;
	return __real_malloc(size);
}

void *__wrap_calloc(size_t count, size_t size)
{
	allocations++;
	return __real_calloc(count, size);
}

static unsigned fake_submit_calls;
static struct drm_ane_submit fake_last_submit;
static int fake_submit_einval_on_extras;	/* a stale peer handle: refuse a job that names extra BOs */
static unsigned fake_batch_calls;
static int fake_batch_errno;	/* non-zero: SUBMIT_BATCH fails with errno */
static uint32_t fake_last_batch_count;

static int fake_submit(const struct drm_ane_submit *a)
{
	if (a->pad) {
		return refuse("drm_ane_submit.pad", a->pad);
	}
	fake_submit_calls++;
	fake_last_submit = *a;
	if (fake_submit_einval_on_extras) {
		int bdx, n = 0;

		for (bdx = 2; bdx < ANE_TILE_COUNT; bdx++)
			n += a->handles[bdx] != 0;
		if (n > fake_submit_einval_on_extras - 1) {
			errno = EINVAL;
			return -1;
		}
	}
	return 0;
}

static int fake_submit_batch(const struct drm_ane_submit_batch *a)
{
	const struct drm_ane_submit *subs = (const void *)(uintptr_t)a->submits_ptr;
	uint32_t i;

	if (a->flags) {
		return refuse("drm_ane_submit_batch.flags", a->flags);
	}
	fake_batch_calls++;
	fake_last_batch_count = a->count;
	if (fake_batch_errno) {
		errno = fake_batch_errno;
		return -1;
	}
	if (!a->count || a->count > DRM_ANE_SUBMIT_BATCH_MAX) {
		return refuse("drm_ane_submit_batch.count", a->count);
	}
	/* Compare every byte against the corresponding single-job request. */
	for (i = 0; i < a->count; i++)
		check(subs && !memcmp(&subs[i], &fake_last_submit, sizeof(*subs)),
		      "batch record matches single submit");
	return 0;
}

static int fake_prog_load(struct drm_ane_prog_load *a)
{
	const struct drm_ane_generic_bind *b =
		(const void *)(uintptr_t)a->generic_ptr;
	const struct drm_ane_section *s =
		(const void *)(uintptr_t)a->sections_ptr;
	struct ane_sha256_ctx sha;
	uint8_t digest[ANE_SHA256_LEN];
	uint32_t i;
	unsigned j;

	if (a->pad) {
		return refuse("drm_ane_prog_load.pad", a->pad);
	}
	if (a->generic_count > ANE_M2_MAX_BINDS) {
		return refuse("drm_ane_prog_load.generic_count",
			      a->generic_count);
	}
	for (i = 0; i < a->generic_count; i++) {
		if (b[i].pad) {
			return refuse("drm_ane_generic_bind.pad", b[i].pad);
		}
	}
	if (fake_quarantine) {
		/* A quarantined firmware refuses every load-time
		 * command; a failed load publishes nothing. */
		errno = ETIMEDOUT;
		return -1;
	}
	/* The driver's key: SHA-256 over every section's (u64 id, u64
	 * size, bytes), sections in order -- the same construction
	 * libane presents with PROG_LOOKUP. */
	ane_sha256_init(&sha);
	for (i = 0; i < a->section_count; i++) {
		uint64_t hdr[2] = { s[i].id, s[i].size };

		if (!s[i].bo_handle || s[i].bo_handle > next_handle) {
			return refuse("drm_ane_section.bo_handle",
				      s[i].bo_handle);
		}
		ane_sha256_update(&sha, hdr, sizeof(hdr));
		if (bo_map[s[i].bo_handle] &&
		    s[i].offset + s[i].size <= bo_map_len[s[i].bo_handle]) {
			ane_sha256_update(&sha,
					  bo_map[s[i].bo_handle] +
						  s[i].offset,
					  s[i].size);
		}
		/* is_sec marks section-ness for every PROG_LOAD (test
		 * instrumentation); fw_ref below stays miss-only, like the
		 * driver. */
		if (!is_sec[s[i].bo_handle]) {
			is_sec[s[i].bo_handle] = 1;
			live_sec_bos++;
		}
	}
	ane_sha256_final(&sha, digest);
	if (fail_next_prog_load) {
		/* A failed load publishes NO reusable entry. */
		fail_next_prog_load = 0;
		errno = ETIMEDOUT;
		return -1;
	}
	for (j = 0; j < fake_nprogs; j++) {
		if (!memcmp(fake_progs[j].digest, digest,
			    ANE_SHA256_LEN)) {
			a->prog_id_out = fake_progs[j].prog_id;
			printf("  [fake LOAD hit j=%u key=%02x%02x%02x]\n", j,
			       digest[0], digest[1], digest[2]);
			return 0;
		}
	}
	if (fake_nprogs == sizeof(fake_progs) / sizeof(*fake_progs)) {
		return refuse("firmware program table", fake_nprogs);
	}
	memcpy(fake_progs[fake_nprogs].digest, digest, ANE_SHA256_LEN);
	fake_progs[fake_nprogs].prog_id = ++next_prog_id;
	fake_nprogs++;
	for (i = 0; i < a->section_count; i++) {
		fw_ref[s[i].bo_handle] = 1;
		if (!is_sec[s[i].bo_handle]) {
			is_sec[s[i].bo_handle] = 1;
			live_sec_bos++;
		}
	}
	a->prog_id_out = next_prog_id;
	return 0;
}

static int fake_prog_lookup(struct drm_ane_prog_lookup *a)
{
	unsigned j;

	if (a->pad || a->digest_len != ANE_SHA256_LEN) {
		return refuse("drm_ane_prog_lookup.digest_len", a->digest_len);
	}
	if (fake_quarantine) {
		/* Quarantine invalidates eligibility before any lookup. */
		errno = ENODEV;
		return -1;
	}
	if (fake_quarantine_on_lookup) {
		/* The race w7K called out: the device quarantines while
		 * this lookup sits in its critical section (the real
		 * handler checks INSIDE the fw lock). Flip here, then
		 * refuse -- the lookup must never publish a hit. */
		fake_quarantine = 1;
		errno = ENODEV;
		return -1;
	}
	if (fake_lookup_enotty) {
		/* An older kernel: the ioctl does not exist. */
		errno = ENOTTY;
		return -1;
	}
	for (j = 0; j < fake_nprogs; j++) {
		if (!memcmp(fake_progs[j].digest,
			    (const void *)(uintptr_t)a->digest_ptr,
			    ANE_SHA256_LEN)) {
			a->found_out = 1;
			a->prog_id_out = fake_progs[j].prog_id;
			printf("  [fake LOOKUP hit j=%u key=%02x%02x%02x]\n",
			       j, fake_progs[j].digest[0],
			       fake_progs[j].digest[1],
			       fake_progs[j].digest[2]);
			return 0;
		}
	}
	a->found_out = 0;
	a->prog_id_out = 0;
	printf("  [fake LOOKUP miss key=%02x%02x%02x nprogs=%u]\n",
	       ((const uint8_t *)(uintptr_t)a->digest_ptr)[0],
	       ((const uint8_t *)(uintptr_t)a->digest_ptr)[1],
	       ((const uint8_t *)(uintptr_t)a->digest_ptr)[2], fake_nprogs);
	return 0;
}

/* The last EXEC the fake saw, for tests that replay it with mutated
 * fields (the batch contract test below). */
static struct drm_ane_exec fake_last_exec;

static int fake_exec(const struct drm_ane_exec *a)
{
	const struct drm_ane_exec_io *io = (const void *)(uintptr_t)a->io_ptr;
	uint32_t i;

	fake_last_exec = *a;
	/* Snapshot the io array too: libane passes a stack array that is
	 * dead by the time a test replays the recorded EXEC. Static
	 * storage: no free, and the pointer never dangles. */
	if (a->count && a->count <= ANE_M2_MAX_BINDS) {
		static struct drm_ane_exec_io fake_last_ios[ANE_M2_MAX_BINDS];

		memmove(fake_last_ios, io,
			(size_t)a->count * sizeof(fake_last_ios[0]));
		fake_last_exec.io_ptr = (uint64_t)(uintptr_t)fake_last_ios;
	}
	if (a->pad > 16) {
		/* The batch contract cap. Expected by the batch test, so
		 * this refusal prints without refuse()'s failure tally:
		 * the test owns the count. */
		printf("refused drm_ane_exec.pad = %#llx (the in-tree driver returns -EINVAL)\n",
		       (unsigned long long)a->pad);
		errno = EINVAL;
		return -1;
	}
	if (!a->count || a->count > ANE_M2_MAX_BINDS) {
		return refuse("drm_ane_exec.count", a->count);
	}
	for (i = 0; i < a->count; i++) {
		if (io[i].flags) {
			return refuse("drm_ane_exec_io.flags", io[i].flags);
		}
		/* dma is the in-tree header's reserved member. */
		if (io[i].dma) {
			return refuse("drm_ane_exec_io.dma", io[i].dma);
		}
	}
	return 0;
}

static int fake_prime_unsupported;
static unsigned fake_prime_calls;
static uint32_t fake_last_prime_handle;
static uint32_t fake_last_prime_flags;

static int fake_prime_handle_to_fd(struct drm_prime_handle *a)
{
	if (fake_prime_unsupported) {
		errno = ENOSYS;
		return -1;
	}
	if (a->flags & ~(uint32_t)DRM_CLOEXEC) {
		return refuse("drm_prime_handle.flags", a->flags);
	}
	if (!a->handle || a->handle > next_handle || !live[a->handle]) {
		return refuse("drm_prime_handle.handle (not live)",
			      a->handle);
	}
	fake_prime_calls++;
	fake_last_prime_handle = a->handle;
	fake_last_prime_flags = a->flags;
	a->fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);
	return a->fd < 0 ? -1 : 0;
}

int __wrap_ioctl(int fd, unsigned long request, ...)
{
	va_list ap;
	void *arg;

	va_start(ap, request);
	arg = va_arg(ap, void *);
	va_end(ap);
	if (!fake_fd_p(fd)) {
		return __real_ioctl(fd, request, arg);
	}
	switch (request) {
	case DRM_IOCTL_VERSION:
		return fake_version(arg);
	case DRM_IOCTL_ANE_BO_INIT:
		return fake_bo_init(arg);
	case DRM_IOCTL_ANE_BO_FREE:
		return fake_bo_free(arg);
	case DRM_IOCTL_ANE_SUBMIT:
		return abi_major == ANE_ABI_MAJOR ? fake_submit(arg) :
			refuse("SUBMIT on ABI 2", request);
	case DRM_IOCTL_ANE_SUBMIT_BATCH:
		return abi_major == ANE_ABI_MAJOR ? fake_submit_batch(arg) :
			refuse("SUBMIT_BATCH on ABI 2", request);
	case DRM_IOCTL_ANE_PROG_LOAD:
		return fake_prog_load(arg);
	case DRM_IOCTL_ANE_PROC_CREATE:
		if (fail_next_proc_create) {
			fail_next_proc_create = 0;
			errno = ENOMEM;
			return -1;
		}
		((struct drm_ane_proc_create *)arg)->proc_id_out = 1;
		return 0;
	case DRM_IOCTL_ANE_EXEC:
		return abi_major == ANE_ABI_M2_MAJOR ? fake_exec(arg) :
			refuse("EXEC on ABI 1", request);
	case DRM_IOCTL_ANE_PROG_LOOKUP:
		return abi_major == ANE_ABI_M2_MAJOR ?
			fake_prog_lookup(arg) :
			refuse("PROG_LOOKUP on ABI 1", request);
	case DRM_IOCTL_PRIME_HANDLE_TO_FD:
		return fake_prime_handle_to_fd(arg);
	case DRM_IOCTL_ANE_PROG_RELEASE:
		fake_release_calls++;
		fake_last_release_id =
			((struct drm_ane_prog_release *)arg)->prog_id;
		if (fake_release_errno) {
			errno = fake_release_errno;
			return -1;
		}
		/* the fake firmware always accepts the owner-voluntary
		 * drop: held_out = 0, nothing else to model */
		((struct drm_ane_prog_release *)arg)->held_out = 0;
		return 0;
	}
	return refuse("unknown ioctl", request);
}

/* mmap_fail: 0 runs init, exec and free; N makes the Nth BO mmap fail, so
 * init must fail and free every BO it created. */
static void run_case(const char *name, int abi, const char *path,
		     int mmap_fail)
{
	int before = failures;
	struct ane_nn *nn;
	uint32_t h;

	abi_major = abi;
	mmap_countdown = mmap_fail;
	nn = ane_init(path);
	if (mmap_fail && nn) {
		printf("FAIL %s: init passed with a failed mmap\n", name);
		failures++;
		ane_free(nn);
	} else if (!mmap_fail && !nn) {
		printf("FAIL %s: init failed\n", name);
		failures++;
	} else if (nn) {
		if (ane_exec(nn)) {
			printf("FAIL %s: exec failed\n", name);
			failures++;
		}
		ane_free(nn);
	}
	if (mmap_countdown) {
		printf("FAIL %s: mmap %d not reached\n", name, mmap_fail);
		failures++;
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL %s: BO handle %u not freed\n", name, h);
			failures++;
			live[h] = 0;
		}
	}
	printf("  [%s] %s\n", failures == before ? "ok" : "FAIL", name);
}

/* A/B: load the same program through the staged fallback (ANE_LOAD_STAGED=1)
 * and the direct path (default), and require byte-identical buffer object
 * contents -- chans[] and the bootstrap channel -- plus the documented
 * nn->data meaning (staging pointer in staged mode, NULL in direct mode). */
struct bo_snap {
	uint64_t size;
	uint8_t *bytes;
};

static struct bo_snap bo_snap_chan(struct ane_bo *bo)
{
	struct bo_snap s = { .size = bo->size, .bytes = NULL };

	if (bo->size) {
		s.bytes = malloc(bo->size);
		memcpy(s.bytes, bo->map, bo->size);
	}
	return s;
}

static int bo_snap_same(const struct bo_snap *a, const struct bo_snap *b)
{
	return a->size == b->size &&
	       (!a->size || !memcmp(a->bytes, b->bytes, a->size));
}

static void bo_snap_free(struct bo_snap *s)
{
	free(s->bytes);
	s->bytes = NULL;
}

static void run_ab(const char *path)
{
	const int before = failures;
	struct ane_nn *staged_nn, *direct_nn;
	struct bo_snap staged_chans[TILE_COUNT], direct_chans[TILE_COUNT];
	struct bo_snap staged_btsp, direct_btsp;
	int bdx;

	setenv("ANE_LOAD_STAGED", "1", 1);
	staged_nn = ane_init(path);
	unsetenv("ANE_LOAD_STAGED");
	direct_nn = ane_init(path);

	if (!staged_nn || !direct_nn) {
		printf("FAIL A/B: init failed (staged %p direct %p)\n",
		       (void *)staged_nn, (void *)direct_nn);
		failures++;
		if (staged_nn) {
			ane_free(staged_nn);
		}
		if (direct_nn) {
			ane_free(direct_nn);
		}
		return;
	}

	if (staged_nn->data == NULL) {
		printf("FAIL A/B: staged mode left nn->data NULL\n");
		failures++;
	} else if ((uintptr_t)staged_nn->data & 0x3fff) {
		printf("FAIL A/B: staged nn->data is not 16 KiB aligned\n");
		failures++;
	}
	if (direct_nn->data != NULL) {
		printf("FAIL A/B: direct mode allocated a staging buffer "
		       "(nn->data %p)\n", direct_nn->data);
		failures++;
	}

	for (bdx = 0; bdx < TILE_COUNT; bdx++) {
		staged_chans[bdx] = bo_snap_chan(&staged_nn->chans[bdx]);
		direct_chans[bdx] = bo_snap_chan(&direct_nn->chans[bdx]);
		if (!bo_snap_same(&staged_chans[bdx], &direct_chans[bdx])) {
			printf("FAIL A/B: chans[%d] bytes differ (staged %llu B "
			       "vs direct %llu B)\n", bdx,
			       (unsigned long long)staged_chans[bdx].size,
			       (unsigned long long)direct_chans[bdx].size);
			failures++;
		}
	}
	staged_btsp = bo_snap_chan(&staged_nn->btsp_chan);
	direct_btsp = bo_snap_chan(&direct_nn->btsp_chan);
	if (!bo_snap_same(&staged_btsp, &direct_btsp)) {
		printf("FAIL A/B: btsp_chan bytes differ\n");
		failures++;
	}

	for (bdx = 0; bdx < TILE_COUNT; bdx++) {
		bo_snap_free(&staged_chans[bdx]);
		bo_snap_free(&direct_chans[bdx]);
	}
	bo_snap_free(&staged_btsp);
	bo_snap_free(&direct_btsp);
	ane_free(staged_nn);
	ane_free(direct_nn);
	printf("  [%s] A/B: staged vs direct BO bytes, and nn->data\n",
	       failures == before ? "ok" : "FAIL");
}

/* A program file shorter than its header's size: libane loads it with the
 * unread tail zero (not leftover bytes) -- in the staging buffer in staged
 * mode (16 KiB aligned), in the chans[0] buffer object in direct mode.
 * M_PERTURB fills new heap memory with nonzero bytes, so a tail that
 * nothing zeroes is seen on every run. */
static void run_short_file(const char *path, uint64_t cut, int staged)
{
	const uint64_t cut_amt = cut;
	char tmp[] = "/tmp/test_libane_short-XXXXXX";
	int before = failures;
	struct ane_nn *nn;
	uint8_t buf[4096];
	uint64_t size, left;
	FILE *in = fopen(path, "rb");
	int fd = mkstemp(tmp);
	FILE *out = fd < 0 ? NULL : fdopen(fd, "wb");
	size_t got;

	if (!in || !out) {
		printf("FAIL short file: cannot copy %s\n", path);
		failures++;
		goto done;
	}
	if (fread(buf, 1, 0x1000, in) != 0x1000) {
		printf("FAIL short file: %s has no 4 KiB header\n", path);
		failures++;
		goto done;
	}
	memcpy(&size, buf, sizeof(size)); /* struct anec: size comes first */
	fwrite(buf, 1, 0x1000, out);
	for (left = size - cut_amt; left; left -= got) {
		got = fread(buf, 1, left < sizeof(buf) ? left : sizeof(buf), in);
		if (!got)
			break;
		fwrite(buf, 1, got, out);
	}
	fclose(out);
	out = NULL;

	if (!staged) {
		run_ab(tmp);
	}
	if (staged) {
		setenv("ANE_LOAD_STAGED", "1", 1);
	} else {
		unsetenv("ANE_LOAD_STAGED");
	}
	abi_major = ANE_ABI_MAJOR;
	mallopt(M_PERTURB, 0x5a);
	nn = ane_init(tmp);
	mallopt(M_PERTURB, 0);
	unsetenv("ANE_LOAD_STAGED");
	if (!nn) {
		printf("FAIL short file: init failed\n");
		failures++;
		goto done;
	}
	if (staged) {
		if ((uintptr_t)nn->data & 0x3fff) {
			printf("FAIL short file: nn->data %p is not 16 KiB "
			       "aligned\n", nn->data);
			failures++;
		}
		for (uint64_t i = size - cut_amt; i < size; i++) {
			if (((uint8_t *)nn->data)[i]) {
				printf("FAIL short file: byte %#llx past the "
				       "file end is %#x\n", (unsigned long long)i,
				       ((uint8_t *)nn->data)[i]);
				failures++;
				break;
			}
		}
	} else {
		if (nn->data != NULL) {
			printf("FAIL short file: direct mode allocated a "
			       "staging buffer\n");
			failures++;
		}
		for (uint64_t i = size - cut_amt; i < size; i++) {
			if (((uint8_t *)nn->chans[0].map)[i]) {
				printf("FAIL short file: chans[0] byte %#llx "
				       "past the file end is %#x\n",
				       (unsigned long long)i,
				       ((uint8_t *)nn->chans[0].map)[i]);
				failures++;
				break;
			}
		}
	}
	/* The bytes that are in the file must be the file's: a payload fd
	 * mistaken for the fake node reads back as zeros. */
	{
		const uint8_t *loaded = staged ? nn->data : nn->chans[0].map;
		uint64_t want = size - cut_amt < sizeof(buf) ? size - cut_amt
							      : sizeof(buf);
		FILE *again = fopen(tmp, "rb");

		if (!again || fseek(again, 0x1000, SEEK_SET) ||
		    fread(buf, 1, want, again) != want ||
		    memcmp(loaded, buf, want)) {
			printf("FAIL short file: loaded payload differs from "
			       "the file\n");
			failures++;
		}
		if (again)
			fclose(again);
	}
	ane_free(nn);
done:
	if (in)
		fclose(in);
	if (out)
		fclose(out);
	if (fd >= 0)
		unlink(tmp);
	printf("  [%s] ABI 1: short program file (%llu B cut), zero tail, "
	       "%s mode\n", failures == before ? "ok" : "FAIL",
	       (unsigned long long)cut_amt, staged ? "staged" : "direct");
}

/* A header whose program does not fit its own buffers: size past the
 * chans[0] tile allocation (or no chans[0] tile at all), or a td_size past
 * size. libane copies size bytes into chans[0] and td_size bytes out of it,
 * so it must refuse the file instead of writing past the mapping. */
static void run_bad_header(const char *path, const char *what,
			   uint32_t tiles0, uint32_t td_extra, int staged)
{
	char tmp[] = "/tmp/test_libane_hdr-XXXXXX";
	int before = failures;
	uint8_t buf[4096];
	uint64_t size;
	uint32_t td_size;
	struct ane_nn *nn;
	FILE *in = fopen(path, "rb");
	int fd = mkstemp(tmp);
	FILE *out = fd < 0 ? NULL : fdopen(fd, "wb");
	size_t got;

	if (!in || !out || fread(buf, 1, sizeof(buf), in) != sizeof(buf)) {
		printf("FAIL bad header: cannot copy %s\n", path);
		failures++;
		goto done;
	}
	/* struct anec: size at 0, td_size at 8, tiles[] at 40 */
	memcpy(&size, buf, sizeof(size));
	memcpy(&td_size, buf + 8, sizeof(td_size));
	if (td_extra) {
		td_size = (uint32_t)size + td_extra;
		memcpy(buf + 8, &td_size, sizeof(td_size));
	} else {
		memcpy(buf + 40, &tiles0, sizeof(tiles0));
	}
	do {
		fwrite(buf, 1, sizeof(buf), out);
		got = fread(buf, 1, sizeof(buf), in);
	} while (got == sizeof(buf));
	fwrite(buf, 1, got, out);
	fclose(out);
	out = NULL;

	if (staged)
		setenv("ANE_LOAD_STAGED", "1", 1);
	abi_major = ANE_ABI_MAJOR;
	nn = ane_init(tmp);
	unsetenv("ANE_LOAD_STAGED");
	if (nn) {
		printf("FAIL bad header: %s loaded\n", what);
		failures++;
		ane_free(nn);
	}
done:
	if (in)
		fclose(in);
	if (out)
		fclose(out);
	if (fd >= 0)
		unlink(tmp);
	printf("  [%s] ABI 1: refuse header, %s, %s mode\n",
	       failures == before ? "ok" : "FAIL", what,
	       staged ? "staged" : "direct");
}

/* The resident-session shape that fails on hardware (boot 2105990f:
 * REFUSE at prog_006 after the whole table was cached): one client's load
 * leaves the fw_ref floor held, further clients of byte-identical
 * programs must not hold their own section copies, and closing everyone
 * returns the counter to the floor. */
#define SEC_RELEASE_N 4

static void fake_reset(void)
{
	uint32_t h;

	for (h = 0; h <= MAX_BOS; h++) {
		live[h] = 0;
		bo_bytes[h] = 0;
		fw_ref[h] = 0;
		is_sec[h] = 0;
		bo_map[h] = NULL;
		bo_map_len[h] = 0;
	}
	held_bytes = 0;
	live_sec_bos = 0;
	next_handle = 0;
	next_prog_id = 0;
	fake_nprogs = 0;
	n_init_sizes = 0;
	fake_lookup_enotty = 0;
	fake_release_errno = 0;
	fake_quarantine = 0;
	fail_next_prog_load = 0;
}

static void run_section_release(const char *path)
{
	const int before = failures;
	struct ane_nn *seed_nn, *nns[SEC_RELEASE_N];
	uint64_t base, floor_bytes;
	uint32_t k;

	/* Seed: the first load of the program is a dedup MISS, so its
	 * section BOs are sent to the firmware and stay held (fw_ref)
	 * after the client closes -- the floor a fresh boot builds. */
	abi_major = ANE_ABI_M2_MAJOR;
	fake_reset();
	base = held_bytes;
	seed_nn = ane_init(path);
	if (!seed_nn) {
		printf("FAIL section-release: seed init failed\n");
		failures++;
		return;
	}
	ane_free(seed_nn);
	floor_bytes = held_bytes - base;
	if (!floor_bytes) {
		printf("FAIL section-release: no fw_ref floor after a first "
		       "load (fake marks nothing)\n");
		failures++;
	}
	if (live_sec_bos) {
		printf("FAIL section-release: %u section BOs live after the "
		       "seed closed\n", live_sec_bos);
		failures++;
	}
	/* SEC_RELEASE_N further clients of the byte-identical program:
	 * every load is a dedup hit, so no client may hold section BOs
	 * once its program is loaded. */
	for (k = 0; k < SEC_RELEASE_N; k++) {
		nns[k] = ane_init(path);
		if (!nns[k]) {
			printf("FAIL section-release: client %u init "
			       "failed\n", k);
			failures++;
			break;
		}
		if (live_sec_bos) {
			printf("FAIL section-release: client %u holds %u "
			       "section BOs after its load (duplicate copies "
			       "pinned for the nn lifetime)\n", k,
			       live_sec_bos);
			failures++;
			break;
		}
	}
	while (k--) {
		ane_free(nns[k]);
	}
	if (held_bytes != base + floor_bytes) {
		printf("FAIL section-release: held %llu != floor %llu after "
		       "all clients closed\n", (unsigned long long)held_bytes,
		       (unsigned long long)(base + floor_bytes));
		failures++;
	}
	printf("  [%s] ABI 2: resident pattern, one fw_ref floor, no client "
	       "section copies\n", failures == before ? "ok" : "FAIL");
}

/* The open allocates the six section BOs in DESCENDING size order: the
 * big contiguous request must land while the dma32 window's largest
 * hole is fresh. The fake records every BO_INIT size in order. */
static void run_sec_order(const char *path)
{
	const int before = failures;
	struct ane_nn *nn;
	unsigned k;

	abi_major = ANE_ABI_M2_MAJOR;
	fake_reset();
	nn = ane_init(path);
	if (!nn) {
		printf("FAIL section-order: init failed\n");
		failures++;
		return;
	}
	if (n_init_sizes < ANE_M2_SEC_COUNT) {
		printf("FAIL section-order: only %u BO_INITs recorded\n",
		       n_init_sizes);
		failures++;
		ane_free(nn);
		return;
	}
	for (k = 1; k < ANE_M2_SEC_COUNT; k++) {
		if (init_sizes[k] > init_sizes[k - 1]) {
			printf("FAIL section-order: BO_INIT %u (%llu B) is "
			       "larger than BO_INIT %u (%llu B) -- sections "
			       "are not allocated largest first\n",
			       k, (unsigned long long)init_sizes[k],
			       k - 1, (unsigned long long)init_sizes[k - 1]);
			failures++;
			break;
		}
	}
	ane_free(nn);
	printf("  [%s] ABI 2: section BOs allocated descending by size "
	       "(%llu, %llu, %llu, %llu, %llu, %llu)\n",
	       failures == before ? "ok" : "FAIL",
	       (unsigned long long)init_sizes[0],
	       (unsigned long long)init_sizes[1],
	       (unsigned long long)init_sizes[2],
	       (unsigned long long)init_sizes[3],
	       (unsigned long long)init_sizes[4],
	       (unsigned long long)init_sizes[5]);
}

/* Three passes of LOOKUP_N synthetic programs (byte-different copies
 * of the fixture; the flip lands in the constant tail so every parse
 * still succeeds and every digest differs). Each pass runs as its own
 * set of device opens -- own fds, own handles, everything closed at
 * pass end, so the state that survives into the next pass is exactly
 * what survives a process exit. Pass 1 first-loads and holds; passes 2
 * and 3 must reuse the held programs through PROG_LOOKUP with ZERO
 * section BO_INITs and flat held bytes. A different-content program of
 * the same section sizes must NOT alias a held one. */
#define LOOKUP_N 38

/* Build + digest a program buffer the way ane_m2_open would. */
static int ane_m2_fread_build_digest(const void *buf, uint64_t len,
				     uint8_t out[ANE_SHA256_LEN])
{
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	int err;

	err = ane_m2_program_build(buf, len, &model, &secs);
	if (err) {
		return -1;
	}
	err = ane_m2_program_digest(&secs, out);
	ane_m2_sections_free(&secs);
	return err;
}

/* The synthetic lookup programs live in one per-run private directory:
 * two concurrent make check runs on one host must not share file names
 * (one run used to load the other's /tmp/t6021-lookup-*.anec and
 * segfault). One mkdtemp at test start, everything under it, removed
 * on every exit path. */
static char lookup_dir[512];

static void run_prog_lookup_cleanup(void)
{
	char p[512];
	int n;

	if (!lookup_dir[0]) {
		return;
	}
	for (n = 0; n < LOOKUP_N; n++) {
		snprintf(p, sizeof(p), "%s/p%02d.anec", lookup_dir, n);
		unlink(p);
	}
	snprintf(p, sizeof(p), "%s/alias.anec", lookup_dir);
	unlink(p);
	rmdir(lookup_dir);
	lookup_dir[0] = '\0';
}

static void run_prog_lookup_body(const char *path)
{
	const int before = failures;
	static struct ane_nn *nns[3][LOOKUP_N];
	static char paths[LOOKUP_N][512];
	static unsigned d1_prog[LOOKUP_N];
	uint64_t held_pass1 = 0;
	int pass, n;

	abi_major = ANE_ABI_M2_MAJOR;
	fake_reset();

	/* Two-process overlap and owner exit: the first process loads
	 * and stays open, the second process gets the same program by
	 * lookup, the first process exits, the survivor still works. */
	{
		struct ane_nn *a = ane_init(path);
		struct ane_nn *b = a ? ane_init(path) : NULL;

		check(a != NULL, "lookup: first process loads");
		check(b != NULL, "lookup: second process loads by lookup");
		if (a) {
			ane_free(a);	/* owner exit */
		}
		if (b) {
			check(ane_exec(b) == 0,
			      "lookup: survivor still executes");
			ane_free(b);
		}
	}

	/* LOOKUP_N byte-different programs. The flip walks back from the
	 * tail until the BUILT sections' digest actually differs from
	 * the unmodified fixture (the file tail can be unhashed
	 * padding). */
	for (n = 0; n < LOOKUP_N; n++) {
		uint8_t *buf;
		long len, off;
		int ok = 0;
		uint8_t base[ANE_SHA256_LEN], d[ANE_SHA256_LEN];
		FILE *in = fopen(path, "rb");
		FILE *out;

		snprintf(paths[n], sizeof(paths[n]),
			 "%s/p%02d.anec", lookup_dir, n);
		if (!in) {
			printf("FAIL lookup: cannot read %s\n", path);
			failures++;
			return;
		}
		fseek(in, 0, SEEK_END);
		len = ftell(in);
		fseek(in, 0, SEEK_SET);
		buf = malloc((size_t)len);
		if (fread(buf, 1, (size_t)len, in) != (size_t)len) {
			len = 0;
		}
		fclose(in);
		if (!len ||
		    ane_m2_fread_build_digest(buf, (uint64_t)len, base)) {
			printf("FAIL lookup: cannot digest %s\n", path);
			failures++;
			free(buf);
			return;
		}
		for (off = 1; off < 512 && off <= len; off++) {
			buf[len - off] ^= (uint8_t)(n + 1);
			if (!ane_m2_fread_build_digest(buf, (uint64_t)len,
						       d) &&
			    memcmp(base, d, ANE_SHA256_LEN) != 0) {
				ok = 1;
				break;
			}
			buf[len - off] ^= (uint8_t)(n + 1);
		}
		if (ok) {
			printf("  [dbg p%02d off=%ld base=%02x%02x%02x new=%02x%02x%02x]\n",
			       n, (long)off, base[0], base[1], base[2], d[0],
			       d[1], d[2]);
		}
		out = fopen(paths[n], "wb");
		if (!ok || !out) {
			if (out)
				fclose(out);
			printf("FAIL lookup: no content-affecting flip for "
			       "%s\n", paths[n]);
			failures++;
			free(buf);
			return;
		}
		fwrite(buf, 1, (size_t)len, out);
		fclose(out);
		/* Read back and digest the FILE: the written bytes must
		 * build to a different program than the fixture. */
		in = fopen(paths[n], "rb");
		if (!in) {
			printf("FAIL lookup: cannot reread %s\n", paths[n]);
			failures++;
			free(buf);
			return;
		}
		{
			uint8_t *check_buf = malloc((size_t)len);
			uint8_t d2[ANE_SHA256_LEN];

			if (fread(check_buf, 1, (size_t)len, in) !=
				    (size_t)len ||
			    ane_m2_fread_build_digest(check_buf,
						      (uint64_t)len, d2) ||
			    memcmp(d2, base, ANE_SHA256_LEN) == 0) {
				printf("FAIL lookup: written %s does not "
				       "change the program digest\n",
				       paths[n]);
				failures++;
				fclose(in);
				free(check_buf);
				free(buf);
				return;
			}
			free(check_buf);
			fclose(in);
		}
		free(buf);
	}

	for (pass = 0; pass < 3; pass++) {
		unsigned start = n_init_sizes;
		unsigned per_prev = 0;

		for (n = 0; n < LOOKUP_N; n++) {
			unsigned delta;

			nns[pass][n] = ane_init(paths[n]);
			check(nns[pass][n] != NULL, "lookup: init ok");
			if (!nns[pass][n]) {
				continue;
			}
			delta = n_init_sizes - start - per_prev;
			per_prev = n_init_sizes - start;
			if (pass == 0) {
				/* Every first load costs its sections
				 * plus its io BOs. */
				d1_prog[n] = delta;
			} else {
				/* A lookup hit costs the io BOs only:
				 * ZERO section BO_INITs. */
				check(delta == d1_prog[n] - ANE_M2_SEC_COUNT,
				      "lookup pass 2/3: zero section BO_INITs");
			}
			if (delta != (pass == 0 ? d1_prog[n] :
				      d1_prog[n] - ANE_M2_SEC_COUNT)) {
				printf("  [dbg lookup pass %d prog %02d delta=%u sizes:", pass, n, delta);
				for (unsigned q = start; q < start + delta && q < MAX_INIT_SIZES; q++) {
					printf(" %llu", (unsigned long long)init_sizes[q]);
				}
				printf("]\n");
			}
		}
		for (n = 0; n < LOOKUP_N; n++) {
			if (nns[pass][n]) {
				ane_free(nns[pass][n]);
			}
		}
		if (pass == 0) {
			held_pass1 = held_bytes;
			/* LOOKUP_N programs + the add fixture the
			 * overlap sub-case loaded. */
			check(fake_nprogs == LOOKUP_N + 1,
			      "lookup: distinct programs registered");
		} else {
			check(held_bytes == held_pass1,
			      "lookup: held bytes flat");
		}
	}

	/* Quarantine racing a lookup: the flip happens inside the fake's
	 * lookup handler (the modeled critical section), so the lookup
	 * must be refused (-ENODEV), never a hit, and the fallback must
	 * fail at PROG_LOAD the same way a real quarantined load does.
	 * A wrongful hit would make ane_init succeed instead. */
	{
		struct ane_nn *q = ane_init(paths[0]);
		unsigned nprogs_before;

		check(q != NULL, "quarantine: program loads first");
		ane_free(q);
		nprogs_before = fake_nprogs;
		fake_quarantine_on_lookup = 1;
		q = ane_init(paths[0]);
		check(q == NULL,
		      "quarantine: lookup racing the flip is refused, "
		      "not a hit");
		check(fake_quarantine == 1,
		      "quarantine: the flag is set by the race");
		check(fake_nprogs == nprogs_before,
		      "quarantine: the raced load published nothing");
		fake_quarantine = 1;
		q = ane_init(paths[0]);
		check(q == NULL, "quarantine: still refused after the race");
		fake_quarantine = 0;
		fake_quarantine_on_lookup = 0;
		q = ane_init(paths[0]);
		check(q != NULL, "quarantine: loads again once lifted");
		if (q) {
			ane_free(q);
		}
	}

	/* Same sizes, different content: no alias. The 39th program
	 * allocates its own sections (15 BO_INITs -- a size-keyed lookup
	 * would have returned the held program and allocated nothing)
	 * and becomes its own registered program. */
	{
		char alias[512];
		unsigned start = n_init_sizes;
		unsigned delta;
		struct ane_nn *nn;
		uint8_t pdig[ANE_SHA256_LEN], adig[ANE_SHA256_LEN];
		FILE *in = fopen(paths[0], "rb");
		FILE *out = NULL;
		uint8_t *buf;
		long len, off;
		int ok = 0;

		snprintf(alias, sizeof(alias), "%s/alias.anec",
			 lookup_dir);
		out = fopen(alias, "wb");
		if (!in || !out) {
			if (in)
				fclose(in);
			if (out)
				fclose(out);
			printf("FAIL lookup: cannot write %s\n", alias);
			failures++;
			return;
		}
		fseek(in, 0, SEEK_END);
		len = ftell(in);
		fseek(in, 0, SEEK_SET);
		buf = malloc((size_t)len);
		if (fread(buf, 1, (size_t)len, in) != (size_t)len) {
			len = 0;
		}
		fclose(in);
		if (ane_m2_fread_build_digest(buf, (uint64_t)len, pdig)) {
			printf("FAIL lookup: cannot digest %s\n", paths[0]);
			failures++;
			free(buf);
			fclose(out);
			return;
		}
		/* Same sizes, different bytes: walk the flip until the
		 * built digest differs from the held program's. */
		for (off = 1; off < 512 && off <= len; off++) {
			buf[len - off] ^= 0x5a;
			if (!ane_m2_fread_build_digest(buf, (uint64_t)len,
						       adig) &&
			    memcmp(pdig, adig, ANE_SHA256_LEN) != 0) {
				ok = 1;
				break;
			}
			buf[len - off] ^= 0x5a;
		}
		fwrite(buf, 1, (size_t)len, out);
		free(buf);
		fclose(out);
		if (!ok) {
			printf("FAIL lookup: no content-affecting flip for "
			       "%s\n", alias);
			failures++;
			return;
		}
		nn = ane_init(alias);
		delta = n_init_sizes - start;
		check(nn != NULL, "lookup: different content loads");
		check(delta == d1_prog[0],
		      "lookup: same-size different-content did NOT alias "
		      "a held program (allocated its own sections)");
		check(fake_nprogs == LOOKUP_N + 2,
		      "lookup: the different content is its own program");
		if (nn) {
			ane_free(nn);
		}
	}

	(void)before;
}

/* One private mkdtemp directory (honouring $TMPDIR, default /tmp),
 * every lookup file under it, removed on every exit path -- the body
 * returns early on several failure paths. */
static void run_prog_lookup(const char *path)
{
	const char *base = getenv("TMPDIR");
	const char *report = getenv("T6021_LOOKUP_DIR_REPORT");
	char pattern[512];

	if (!base || !*base) {
		base = "/tmp";
	}
	snprintf(pattern, sizeof(pattern), "%s/t6021-lookup-XXXXXX", base);
	if (!mkdtemp(pattern)) {
		printf("FAIL lookup: mkdtemp %s failed\n", pattern);
		failures++;
		return;
	}
	memcpy(lookup_dir, pattern, strlen(pattern) + 1);
	/* Regression hook: test_private_tmpdir.sh reads the private
	 * directory back through this file, so it never has to watch
	 * or touch the shared /tmp names itself. */
	if (report) {
		FILE *r = fopen(report, "a");

		if (r) {
			fprintf(r, "%s\n", lookup_dir);
			fclose(r);
		}
	}
	run_prog_lookup_body(path);
	run_prog_lookup_cleanup();
}

/* Batched EXEC contract: drm_ane_exec.pad 2..16 is a call count (0 and
 * 1 stay "one call"). The driver today refuses every nonzero pad, so
 * the pad=4 replay is the red contract test: it goes green with the
 * driver change. The pad replay must not double-count the fake's own
 * refusal, so the refusal's failure tally is rolled back. */
static void run_exec_batch(const char *path)
{
	const int before = failures;
	struct ane_nn *nn;
	struct drm_ane_exec a;
	int fd, rc;

	abi_major = ANE_ABI_M2_MAJOR;
	mmap_countdown = 0;
	nn = ane_init(path);
	if (!nn) {
		printf("FAIL exec-batch: init failed\n");
		failures++;
		return;
	}
	if (ane_exec(nn)) {
		printf("FAIL exec-batch: single exec failed\n");
		failures++;
		ane_free(nn);
		return;
	}
	fd = nn->fd;

	a = fake_last_exec;
	a.pad = 4;
	rc = ioctl(fd, DRM_IOCTL_ANE_EXEC, &a);
	if (rc) {
		printf("FAIL exec-batch: pad=4 refused, errno %d\n", errno);
		failures++;
	}

	/* pad=17 must be refused; the fake's cap refusal carries no
	 * tally of its own. */
	a.pad = 17;
	rc = ioctl(fd, DRM_IOCTL_ANE_EXEC, &a);
	if (!rc) {
		printf("FAIL exec-batch: pad=17 accepted\n");
		failures++;
	}

	a.pad = 1;
	rc = ioctl(fd, DRM_IOCTL_ANE_EXEC, &a);
	if (rc) {
		printf("FAIL exec-batch: pad=1 refused, errno %d\n", errno);
		failures++;
	}
	ane_free(nn);
	printf("%s exec-batch contract\n",
	       failures == before ? "ok" : "FAIL");
}

/* ABI 1 ane_exec_batch: a kernel with DRM_ANE_SUBMIT_BATCH takes one
 * ioctl for `batch` submits; a kernel without it (-EINVAL/-ENOTTY/
 * -ENOSYS) must fall back to `batch` ordinary SUBMITs and still
 * return success. */
static void run_v1_submit_batch(const char *path)
{
	const int before = failures;
	const int errs[3] = { EINVAL, ENOTTY, ENOSYS };
	const uint32_t sizes[] = { 2, 16, 17, DRM_ANE_SUBMIT_BATCH_MAX };
	struct ane_borrow overrides[] = { { 0, 0, 123 }, { 1, 0, 456 } };
	const struct ane_borrow *borrows[] = { overrides };
	const uint32_t counts[] = { 2 };
	struct ane_nn *nn, *list[ANE_M2_EXEC_LIST_MAX];
	unsigned i;

	abi_major = ANE_ABI_MAJOR;
	mmap_countdown = 0;
	nn = ane_init(path);
	if (!nn) {
		printf("FAIL v1-submit-batch: init failed\n");
		failures++;
		return;
	}

	check(ane_exec(nn) == 0, "reference plain submit");
	fake_submit_calls = 0;
	fake_batch_errno = 0;
	for (i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
		fake_batch_calls = allocations = 0;
		check(ane_exec_batch(nn, sizes[i]) == 0, "repeat batch succeeds");
		check(fake_batch_calls == 1 && fake_last_batch_count == sizes[i] &&
		      !fake_submit_calls, "one batch ioctl without serial submits");
		if (sizes[i] <= 16)
			check(!allocations, "ane-run batches need no heap allocation");
	}
	for (i = 0; i < ANE_M2_EXEC_LIST_MAX; i++)
		list[i] = nn;
	fake_batch_calls = allocations = 0;
	check(ane_exec_list(list, NULL, NULL, ANE_M2_EXEC_LIST_MAX) == 0 &&
	      fake_batch_calls == 1 && fake_last_batch_count == ANE_M2_EXEC_LIST_MAX &&
	      !fake_submit_calls, "full ABI 1 list in one ioctl");
	check(!allocations, "ABI 1 list needs no heap allocation");

	check(ane_exec_map(nn, overrides, 2) == 0, "reference mapped submit");
	fake_submit_calls = fake_batch_calls = 0;
	check(ane_exec_list(list, borrows, counts, 1) == 0 &&
	      fake_batch_calls == 1 && !fake_submit_calls, "list with input and output overrides");
	overrides[1].pos = ane_dst_count(nn);
	fake_batch_calls = 0;
	check(ane_exec_list(list, borrows, counts, 1) == -EINVAL &&
	      !fake_batch_calls, "bad second override rejected before ioctl");
	check(ane_exec_batch(nn, DRM_ANE_SUBMIT_BATCH_MAX + 1) == -EINVAL &&
	      !fake_batch_calls, "oversized batch rejected before ioctl");
	fake_batch_errno = EIO;
	check(ane_exec_batch(nn, 17) == -1 && errno == EIO &&
	      fake_batch_calls == 1 && !fake_submit_calls, "batch error not replayed");
	check(ane_exec_list(list, NULL, NULL, 2) == -1 && errno == EIO &&
	      fake_batch_calls == 2 && !fake_submit_calls, "list error not replayed");

	for (i = 0; i < 3; i++) {
		fake_submit_calls = 0;
		fake_batch_calls = 0;
		fake_batch_errno = errs[i];
		if (ane_exec_batch(nn, 4)) {
			printf("FAIL v1-submit-batch(%d): fallback exec "
			       "refused\n", errs[i]);
			failures++;
		}
		if (fake_batch_calls != 1 || fake_submit_calls != 4) {
			printf("FAIL v1-submit-batch(%d): batch_calls=%u "
			       "submit_calls=%u want 1/4\n",
			       errs[i], fake_batch_calls, fake_submit_calls);
			failures++;
		}
	}
	fake_batch_errno = 0;
	ane_free(nn);
	printf("  [%s] ABI 1: ane_exec_batch SUBMIT_BATCH + serial fallback\n",
	       failures == before ? "ok" : "FAIL");
}

static int submit_names(const struct drm_ane_submit *s, uint32_t handle)
{
	int bdx;

	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
		if (s->handles[bdx] == handle)
			return 1;
	return 0;
}

/* ABI 1 resident peers: the in-tree driver keeps in the DART only the
 * buffers a job names, so alternating between two programs remaps both
 * buffer sets on every call. Linking peers makes each submit also name the
 * peers' buffers, in tile slots the program does not use. The linked submit
 * must keep its own buffers where they were, never touch slot 1 (the kernel
 * buffer slot must stay empty) or btsp_handle, stay inside the 32 slots,
 * refuse peers from another file, and heal itself if the driver refuses a
 * stale handle. */
static void run_v1_resident_peers(const char *path)
{
	const int before = failures;
	struct ane_nn *a, *b, *c;
	struct drm_ane_submit plain;
	int bdx, own = 0, linked = 0, rc;

	abi_major = ANE_ABI_MAJOR;
	mmap_countdown = 0;
	a = ane_init(path);
	if (!a) {
		printf("FAIL v1-resident: init failed\n");
		failures++;
		return;
	}
	b = __ane_init_on(path, a->fd);
	c = ane_init(path);
	if (!b || !c) {
		printf("FAIL v1-resident: peer init failed\n");
		failures++;
		return;
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
		own += a->anec.tiles[bdx] != 0;

	fake_submit_einval_on_extras = 0;
	if (ane_exec(a)) {
		printf("FAIL v1-resident: plain exec failed\n");
		failures++;
	}
	plain = fake_last_submit;

	if (ane_resident_link(a, b)) {
		printf("FAIL v1-resident: link refused\n");
		failures++;
	}
	/* linking the same peer again adds nothing */
	if (ane_resident_link(a, b) || a->nresident != (uint32_t)own + 1) {
		printf("FAIL v1-resident: re-link not idempotent (%u handles, want %d)\n", a->nresident, own + 1);
		failures++;
	}
	if (ane_exec(a) || fake_submit_calls == 0) {
		printf("FAIL v1-resident: linked exec failed\n");
		failures++;
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (a->anec.tiles[bdx] && fake_last_submit.handles[bdx] != plain.handles[bdx]) {
			printf("FAIL v1-resident: own slot %d moved\n", bdx);
			failures++;
		}
		if (!a->anec.tiles[bdx] && fake_last_submit.handles[bdx])
			linked++;
	}
	if (fake_last_submit.handles[1] || fake_last_submit.btsp_handle != plain.btsp_handle) {
		printf("FAIL v1-resident: slot 1 or btsp changed\n");
		failures++;
	}
	for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
		if (b->anec.tiles[bdx] && !submit_names(&fake_last_submit, b->chans[bdx].handle)) {
			printf("FAIL v1-resident: peer tile %d not named\n", bdx);
			failures++;
		}
	if (!submit_names(&fake_last_submit, b->btsp_chan.handle)) {
		printf("FAIL v1-resident: peer btsp not named\n");
		failures++;
	}
	if (linked != own + 1) {
		printf("FAIL v1-resident: %d extra slots, want %d\n", linked, own + 1);
		failures++;
	}

	/* a peer on another file cannot be named: handles are per file */
	if (ane_resident_link(a, c) != -EINVAL) {
		printf("FAIL v1-resident: cross-file link accepted\n");
		failures++;
	}
	if (ane_resident_link(a, a) != -EINVAL) {
		printf("FAIL v1-resident: self link accepted\n");
		failures++;
	}

	/* more peers than free slots: refused, earlier links stay */
	for (bdx = 0, rc = 0; bdx < ANE_TILE_COUNT && !rc; bdx++) {
		struct ane_nn *p = __ane_init_on(path, a->fd);

		if (!p)
			break;
		rc = ane_resident_link(a, p);
	}
	if (rc != -ENOSPC) {
		printf("FAIL v1-resident: overfull link returned %d, want %d\n", rc, -ENOSPC);
		failures++;
	}
	if (ane_exec(a)) {
		printf("FAIL v1-resident: exec after a full link failed\n");
		failures++;
	}
	for (bdx = 0, linked = 0; bdx < ANE_TILE_COUNT; bdx++)
		linked += !a->anec.tiles[bdx] && fake_last_submit.handles[bdx];
	/* every linked handle fits a free slot (resident[] is TILE_COUNT long) and all of them are named */
	if (a->nresident > (uint32_t)(ANE_TILE_COUNT - 2 - own) || (uint32_t)linked != a->nresident) {
		printf("FAIL v1-resident: %u linked handles, %d extra slots, %d free\n", a->nresident, linked,
		       ANE_TILE_COUNT - 2 - own);
		failures++;
	}

	/* the driver refuses a job that names a freed peer's handle: the error
	 * reaches the caller after ONE submit (a refused job is never run twice,
	 * and the links are not silently dropped); clearing the links fixes it */
	fake_submit_einval_on_extras = own + 1;
	fake_submit_calls = 0;
	if (!ane_exec(a) || fake_submit_calls != 1 || a->nresident == 0) {
		printf("FAIL v1-resident: stale handle: %u submits, %u links kept (want 1 and >0)\n", fake_submit_calls,
		       a->nresident);
		failures++;
	}
	ane_resident_clear(a);
	fake_submit_calls = 0;
	if (ane_exec(a) || fake_submit_calls != 1) {
		printf("FAIL v1-resident: exec after ane_resident_clear failed\n");
		failures++;
	}
	fake_submit_einval_on_extras = 0;

	/* a peer's output borrowed into this program's input (exec_map, the
	 * chaining pattern) is named once, not again as a linked handle */
	{
		struct ane_borrow br = { .dir = 0, .pos = 0, .bo_handle = b->chans[b->bind.dst[0]].handle };
		int seen = 0;

		ane_resident_clear(a);
		if (ane_resident_link(a, b) || ane_exec_map(a, &br, 1)) {
			printf("FAIL v1-resident: borrow exec failed\n");
			failures++;
		}
		for (bdx = 0; bdx < ANE_TILE_COUNT; bdx++)
			seen += fake_last_submit.handles[bdx] == br.bo_handle;
		if (seen != 1 || fake_last_submit.handles[a->bind.src[0]] != br.bo_handle) {
			printf("FAIL v1-resident: borrowed handle named %d times\n", seen);
			failures++;
		}
	}

	ane_resident_link(a, b);
	ane_resident_clear(a);
	ane_exec(a);
	for (bdx = 0, linked = 0; bdx < ANE_TILE_COUNT; bdx++)
		linked += !a->anec.tiles[bdx] && fake_last_submit.handles[bdx];
	if (linked) {
		printf("FAIL v1-resident: ane_resident_clear left %d extras\n", linked);
		failures++;
	}
	/* a group links every ordered pair: each member names the others' buffers */
	{
		struct ane_nn *g[3] = { a, b, __ane_init_on(path, a->fd) };
		int m, o;

		ane_resident_clear(b);
		if (!g[2] || ane_resident_group(g, 3)) {
			printf("FAIL v1-resident: group link failed\n");
			failures++;
		} else {
			for (m = 0; m < 3; m++) {
				ane_exec(g[m]);
				for (o = 0; o < 3; o++)
					for (bdx = 0; o != m && bdx < ANE_TILE_COUNT; bdx++)
						if (g[o]->anec.tiles[bdx] &&
						    !submit_names(&fake_last_submit, g[o]->chans[bdx].handle)) {
							printf("FAIL v1-resident: group member %d misses %d\n", m, o);
							failures++;
						}
			}
		}
	}
	printf("  [%s] ABI 1: resident peers name peer buffers in free slots\n",
	       failures == before ? "ok" : "FAIL");
}

/* Older ABI-2 kernels (e.g. in-tree linux-aurora 7.3.0) predate
 * DRM_ANE_PROG_RELEASE and return -EINVAL or -ENOTTY; ane_close must stay
 * silent on those while still logging real errors such as -ENODEV. */
static void run_prog_release_compat(const char *path)
{
	const int before = failures;
	const int cases[3] = { EINVAL, ENOTTY, ENODEV };
	const int expect_err[3] = { 0, 0, 1 };
	int i;

	for (i = 0; i < 3; i++) {
		struct ane_nn *nn;
		int pipefd[2];
		int saved_err;
		char buf[512];
		ssize_t n;
		int saw_err;

		abi_major = ANE_ABI_M2_MAJOR;
		fake_reset();
		fake_release_errno = cases[i];
		nn = ane_init(path);
		if (!nn) {
			printf("FAIL prog-release-compat(%d): init failed\n",
			       cases[i]);
			failures++;
			continue;
		}
		if (pipe(pipefd) < 0) {
			printf("FAIL prog-release-compat(%d): pipe failed\n",
			       cases[i]);
			failures++;
			ane_free(nn);
			continue;
		}
		fflush(stderr);
		saved_err = dup(STDERR_FILENO);
		dup2(pipefd[1], STDERR_FILENO);
		close(pipefd[1]);
		ane_free(nn);
		fflush(stderr);
		dup2(saved_err, STDERR_FILENO);
		close(saved_err);
		n = read(pipefd[0], buf, sizeof(buf) - 1);
		close(pipefd[0]);
		buf[n > 0 ? n : 0] = '\0';
		saw_err = strstr(buf, "DRM_IOCTL_ANE_PROG_RELEASE failed") != NULL;
		if (saw_err != expect_err[i]) {
			printf("FAIL prog-release-compat(errno=%d): saw_err=%d "
			       "want %d (stderr=%s)\n",
			       cases[i], saw_err, expect_err[i], buf);
			failures++;
		}
	}
	fake_release_errno = 0;
	printf("  [%s] ABI 2: PROG_RELEASE compat (silent EINVAL/ENOTTY, "
	       "logs ENODEV)\n", failures == before ? "ok" : "FAIL");
}

/* Zero-copy channel map on ABI 2: ane_chan_map must hand out the io
 * BO's live mapping at the declared surface size (the guard tail stays
 * hidden), with byte parity against the memcpy path both ways -- bytes
 * ane_send places are visible through the map, bytes placed through the
 * map are what ane_read returns. Out-of-range dir/idx refuse -EINVAL,
 * and scratch (dir 2) stays unreachable through the public positions. */
static void run_m2_chan_map(const char *path)
{
	const int before = failures;
	struct ane_nn *nn;
	void *in_p = NULL, *out_p = NULL, *bad_p = (void *)1;
	uint64_t in_n = 0, out_n = 0, bad_n = 1;
	uint8_t *golden = NULL, *echo = NULL;
	uint32_t i;
	int rc;

	abi_major = ANE_ABI_M2_MAJOR;
	mmap_countdown = 0;
	nn = ane_init(path);
	if (!nn) {
		printf("FAIL m2-chan-map: init failed\n");
		failures++;
		return;
	}
	if (ane_chan_map(nn, 0, 0, &in_p, &in_n) ||
	    ane_chan_map(nn, 0, 1, &bad_p, &bad_n) ||
	    ane_chan_map(nn, 1, 0, &out_p, &out_n)) {
		printf("FAIL m2-chan-map: a valid port refused the map\n");
		failures++;
	}
	if (in_p && in_n != ane_src_size(nn, 0)) {
		printf("FAIL m2-chan-map: input map %llu != src_size %llu\n",
		       (unsigned long long)in_n,
		       (unsigned long long)ane_src_size(nn, 0));
		failures++;
	}
	if (out_p && out_n != ane_dst_size(nn, 0)) {
		printf("FAIL m2-chan-map: output map %llu != dst_size %llu\n",
		       (unsigned long long)out_n,
		       (unsigned long long)ane_dst_size(nn, 0));
		failures++;
	}
	/* The fixture binds two inputs and one output: the third input
	 * position and the second output must refuse. Every negative
	 * case runs so a regression in a late guard is not masked by an
	 * early refusal. */
	rc = (ane_chan_map(nn, 0, 2, &bad_p, &bad_n) != -EINVAL) +
	     (ane_chan_map(nn, 1, 1, &bad_p, &bad_n) != -EINVAL) +
	     (ane_chan_map(nn, 2, 0, &bad_p, &bad_n) != -EINVAL) +
	     (ane_chan_map(nn, 0, 0, NULL, &bad_n) != -EINVAL) +
	     (ane_chan_map(nn, 0, 0, &bad_p, NULL) != -EINVAL) +
	     (ane_chan_map(NULL, 0, 0, &bad_p, &bad_n) != -EINVAL);
	if (rc) {
		printf("FAIL m2-chan-map: %d bad dir/index/NULL case(s) "
		       "did not return -EINVAL\n", rc);
		failures++;
	}
	golden = in_n ? malloc(in_n) : NULL;
	echo = out_n ? malloc(out_n) : NULL;
	if (!golden || !echo) {
		printf("FAIL m2-chan-map: malloc\n");
		failures++;
	} else {
		for (i = 0; i < in_n; i++) {
			golden[i] = (uint8_t)(i * 31u + 7u);
		}
		/* Input direction: ane_send's copy lands in the map. */
		ane_send(nn, golden, 0);
		if (memcmp(in_p, golden, in_n)) {
			printf("FAIL m2-chan-map: input map does not show "
			       "ane_send bytes\n");
			failures++;
		}
		/* Output direction: map bytes are ane_read's source. */
		memset(out_p, 0xa5, out_n);
		memset(echo, 0, out_n);
		ane_read(nn, echo, 0);
		for (i = 0; i < out_n; i++) {
			if (echo[i] != 0xa5) {
				printf("FAIL m2-chan-map: ane_read did "
				       "not return map bytes\n");
				failures++;
				break;
			}
		}
	}
	free(golden);
	free(echo);
	ane_free(nn);
	printf("  [%s] ABI 2: ane_chan_map zero-copy io surfaces\n",
	       failures == before ? "ok" : "FAIL");
}

static void run_open_error_prog_release(const char *path)
{
	int before = failures;
	int shared_fd;
	struct ane_nn *nn;
	struct ane_nn *nn2;
	uint32_t h, expected_id;

	abi_major = ANE_ABI_M2_MAJOR;
	fake_lookup_enotty = 0;
	fake_release_errno = 0;
	fake_quarantine = 0;
	fake_quarantine_on_lookup = 0;

	/* 1. Fresh PROG_LOAD followed by PROC_CREATE failure must release
	 * the newly loaded prog_id so the firmware slot is not pinned. */
	fake_nprogs = 0;
	fake_release_calls = 0;
	fake_last_release_id = 0;
	fail_next_proc_create = 1;
	expected_id = next_prog_id + 1;
	nn = ane_init(path);
	if (nn) {
		printf("FAIL open-err-release(proc-create): init succeeded\n");
		failures++;
		ane_free(nn);
	}
	if (fake_release_calls != 1 || fake_last_release_id != expected_id) {
		printf("FAIL open-err-release(proc-create): calls=%u id=%u "
		       "want calls=1 id=%u\n",
		       fake_release_calls, fake_last_release_id, expected_id);
		failures++;
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL open-err-release(proc-create): BO %u "
			       "leaked\n", h);
			failures++;
			live[h] = 0;
		}
	}

	/* 2. PROG_LOOKUP hit (cached from step 1) followed by IO BO mmap
	 * failure must release the looked-up prog_id. */
	fake_release_calls = 0;
	fake_last_release_id = 0;
	mmap_countdown = 1;
	nn = ane_init(path);
	if (nn) {
		printf("FAIL open-err-release(lookup-mmap): init succeeded\n");
		failures++;
		ane_free(nn);
	}
	if (mmap_countdown != 0) {
		printf("FAIL open-err-release(lookup-mmap): mmap not hit\n");
		failures++;
		mmap_countdown = 0;
	}
	if (fake_release_calls != 1 || fake_last_release_id != expected_id) {
		printf("FAIL open-err-release(lookup-mmap): calls=%u id=%u "
		       "want calls=1 id=%u\n",
		       fake_release_calls, fake_last_release_id, expected_id);
		failures++;
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL open-err-release(lookup-mmap): BO %u "
			       "leaked\n", h);
			failures++;
			live[h] = 0;
		}
	}

	/* 3. PROG_LOAD failure itself acquired no prog_id and must NOT issue
	 * PROG_RELEASE. */
	fake_nprogs = 0;
	fake_release_calls = 0;
	fake_last_release_id = 0;
	fail_next_prog_load = 1;
	nn = ane_init(path);
	if (nn) {
		printf("FAIL open-err-release(prog-load): init succeeded\n");
		failures++;
		ane_free(nn);
	}
	if (fake_release_calls != 0) {
		printf("FAIL open-err-release(prog-load): unexpected "
		       "PROG_RELEASE (%u calls)\n", fake_release_calls);
		failures++;
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL open-err-release(prog-load): BO %u "
			       "leaked\n", h);
			failures++;
			live[h] = 0;
		}
	}

	/* 4. Shared fd: a live sibling already holds prog_id. A second open
	 * hitting PROG_LOOKUP and failing PROC_CREATE must NOT drop the
	 * sibling's sole kernel fd->progs reference and must NOT close the
	 * caller-lent shared_fd. */
	fake_nprogs = 0;
	fake_release_calls = 0;
	fake_last_release_id = 0;
	shared_fd = open(FAKE_NODE, O_RDWR | O_CLOEXEC);
	if (shared_fd < 0) {
		printf("FAIL open-err-release(shared-sibling): open failed\n");
		failures++;
	} else {
		expected_id = next_prog_id + 1;
		nn = __ane_init_on(path, shared_fd);
		if (!nn) {
			printf("FAIL open-err-release(shared-sibling): "
			       "first init failed\n");
			failures++;
		} else {
			fail_next_proc_create = 1;
			nn2 = __ane_init_on(path, shared_fd);
			if (nn2) {
				printf("FAIL open-err-release(shared-sibling): "
				       "second init succeeded\n");
				failures++;
				ane_free(nn2);
			}
			if (!fake_fd_p(shared_fd)) {
				printf("FAIL open-err-release(shared-sibling): "
				       "failed open closed shared_fd\n");
				failures++;
			}
			if (fake_release_calls != 0) {
				printf("FAIL open-err-release(shared-sibling): "
				       "dropped sibling ref (%u calls)\n",
				       fake_release_calls);
				failures++;
			}
			if (ane_exec(nn) != 0) {
				printf("FAIL open-err-release(shared-sibling): "
				       "live sibling exec failed\n");
				failures++;
			}
			ane_free(nn);
			if (fake_release_calls != 1 ||
			    fake_last_release_id != expected_id) {
				printf("FAIL open-err-release(shared-sibling): "
				       "after sibling close calls=%u id=%u "
				       "want calls=1 id=%u\n",
				       fake_release_calls,
				       fake_last_release_id, expected_id);
				failures++;
			}
		}
		close(shared_fd);
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL open-err-release(shared-sibling): BO %u "
			       "leaked\n", h);
			failures++;
			live[h] = 0;
		}
	}

	/* 5. Shared fd: two live siblings share prog_id; closing the first
	 * must keep the kernel ref alive until the last sibling closes. */
	fake_release_calls = 0;
	fake_last_release_id = 0;
	shared_fd = open(FAKE_NODE, O_RDWR | O_CLOEXEC);
	if (shared_fd < 0) {
		printf("FAIL open-err-release(shared-close): open failed\n");
		failures++;
	} else {
		nn = __ane_init_on(path, shared_fd);
		nn2 = __ane_init_on(path, shared_fd);
		if (!nn || !nn2) {
			printf("FAIL open-err-release(shared-close): "
			       "init failed\n");
			failures++;
			if (nn2) {
				ane_free(nn2);
			}
			if (nn) {
				ane_free(nn);
			}
		} else {
			ane_free(nn2);
			if (fake_release_calls != 0) {
				printf("FAIL open-err-release(shared-close): "
				       "released while sibling alive (%u)\n",
				       fake_release_calls);
				failures++;
			}
			if (ane_exec(nn) != 0) {
				printf("FAIL open-err-release(shared-close): "
				       "surviving sibling exec failed\n");
				failures++;
			}
			ane_free(nn);
			if (fake_release_calls != 1 ||
			    fake_last_release_id != expected_id) {
				printf("FAIL open-err-release(shared-close): "
				       "final close calls=%u id=%u want 1/%u\n",
				       fake_release_calls,
				       fake_last_release_id, expected_id);
				failures++;
			}
		}
		close(shared_fd);
	}
	for (h = 1; h <= next_handle; h++) {
		if (live[h]) {
			printf("FAIL open-err-release(shared-close): BO %u "
			       "leaked\n", h);
			failures++;
			live[h] = 0;
		}
	}

	printf("  [%s] ABI 2: PROG_RELEASE on ane_m2_open error paths\n",
	       failures == before ? "ok" : "FAIL");
}

static void run_m2_bo_sizing_stderr_and_counts(const char *path)
{
	int before = failures;
	uint64_t out = 0;
	struct ane_nn *nn = NULL;
	FILE *orig_stderr = stderr;
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	struct ane_m2_port_spec ports[4];
	uint8_t bad_buf[64];
	uint32_t h = 0;
	uint32_t before_handle;
	void *p1 = NULL;
	uint64_t b1 = 0;
	uint32_t i;

	/* 1. Checked ABI-2 BO guard arithmetic (default 0x4000 guard). */
	unsetenv("ANE_M2_GUARD");
	if (ane_m2_bo_size(UINT64_MAX - 0x4000ull, &out) != 0 ||
	    out != UINT64_MAX) {
		printf("FAIL m2-bo-size: max representable sum failed\n");
		failures++;
	}
	if (ane_m2_bo_size(UINT64_MAX - 0x3fffull, &out) != -EOVERFLOW) {
		printf("FAIL m2-bo-size: first overflowing sum not refused\n");
		failures++;
	}

	/* 2. program_build must never mutate process-global stderr, on either
	 * success or failure. */
	memset(bad_buf, 0, sizeof(bad_buf));
	memset(&model, 0, sizeof(model));
	memset(&secs, 0, sizeof(secs));
	if (ane_m2_program_build(bad_buf, sizeof(bad_buf), &model, &secs) == 0 ||
	    stderr != orig_stderr) {
		printf("FAIL m2-stderr: bad build mutated stderr or succeeded\n");
		failures++;
	}

	/* 3. Overflowing or malformed ANE_M2_GUARD must fail BEFORE BO_INIT. */
	abi_major = ANE_ABI_M2_MAJOR;
	mmap_countdown = 0;
	next_handle = 0;
	memset(live, 0, sizeof(live));
	nn = ane_init(path);
	if (!nn) {
		printf("FAIL m2-bo-size: ane_init failed\n");
		failures++;
	} else {
		before_handle = next_handle;
		setenv("ANE_M2_GUARD", "0xffffffffffffc000", 1);
		if (ane_bo_create(nn, 0x8000ull, &h) != -EOVERFLOW ||
		    next_handle != before_handle) {
			printf("FAIL m2-bo-size: wrapping guard issued BO_INIT\n");
			failures++;
		}
		setenv("ANE_M2_GUARD", "123xyz", 1);
		if (ane_bo_create(nn, 0x4000ull, &h) != -EINVAL ||
		    next_handle != before_handle) {
			printf("FAIL m2-bo-size: malformed guard issued BO_INIT\n");
			failures++;
		}
		setenv("ANE_M2_GUARD", "-16", 1);
		if (ane_bo_create(nn, 0x4000ull, &h) != -EINVAL ||
		    next_handle != before_handle) {
			printf("FAIL m2-bo-size: negative guard issued BO_INIT\n");
			failures++;
		}
		unsetenv("ANE_M2_GUARD");

		/* Also verify ane_m2_open refuses wrapping guard before BO_INIT. */
		setenv("ANE_M2_GUARD", "0xffffffffffffc000", 1);
		if (ane_init(path) != NULL || next_handle != before_handle) {
			printf("FAIL m2-bo-size: ane_init with wrapping guard issued BO_INIT\n");
			failures++;
		}
		unsetenv("ANE_M2_GUARD");

		if (stderr != orig_stderr) {
			printf("FAIL m2-stderr: ane_init mutated stderr\n");
			failures++;
		}
		ane_free(nn);
		nn = NULL;
	}

	/* 4. Explicit two-output port table must report ane_dst_count(nn) == 2
	 * and expose both outputs via ane_dst_size and ane_chan_map. */
	{
		FILE *fp = fopen(path, "rb");
		uint8_t *fbuf = NULL;
		long fsz = 0;

		if (fp && fseek(fp, 0, SEEK_END) == 0) {
			fsz = ftell(fp);
			rewind(fp);
			if (fsz > 0) {
				fbuf = malloc((size_t)fsz);
				if (fbuf &&
				    fread(fbuf, 1, (size_t)fsz, fp) !=
					    (size_t)fsz) {
					free(fbuf);
					fbuf = NULL;
				}
			}
		}
		if (fp) {
			fclose(fp);
		}
		if (!fbuf ||
		    ane_m2_program_build(fbuf, (uint64_t)fsz, &model, &secs) !=
			    0) {
			printf("FAIL m2-dst-count: could not inspect fixture\n");
			failures++;
		} else {
			uint32_t max_slot = 0;
			uint32_t max_bid = 0;
			uint32_t nports = 0;

			if (stderr != orig_stderr) {
				printf("FAIL m2-stderr: valid build mutated stderr\n");
				failures++;
			}
			for (i = 0; i < model.io_count && nports < 3; i++) {
				if (model.io[i].dir > 1) {
					continue;
				}
				ports[nports].dir = model.io[i].dir;
				ports[nports].buffer_id = model.io[i].buffer_id;
				ports[nports].bar_slot = 0;
				for (uint32_t r = 0; r < model.call_ref_count[0];
				     r++) {
					if (model.call_refs[0][r].tag ==
					    model.io[i].buffer_id) {
						ports[nports].bar_slot =
							model.call_refs[0][r]
								.slot;
					}
					if (model.call_refs[0][r].slot >
					    max_slot) {
						max_slot =
							model.call_refs[0][r]
								.slot;
					}
				}
				if (model.io[i].buffer_id > max_bid) {
					max_bid = model.io[i].buffer_id;
				}
				ports[nports].tile_bytes = model.io[i].size;
				nports++;
			}
			/* Append a second output port. */
			ports[nports].dir = 1;
			ports[nports].buffer_id = max_bid + 1;
			ports[nports].bar_slot = max_slot + 1;
			ports[nports].tile_bytes = 0x4000ull;
			nports++;
			ane_m2_sections_free(&secs);

			nn = ane_m2_init_ports(path, ports, nports, 0);
			if (!nn) {
				printf("FAIL m2-dst-count: ane_m2_init_ports failed\n");
				failures++;
			} else {
				if (ane_src_count(nn) != 2u ||
				    ane_dst_count(nn) != 2u) {
					printf("FAIL m2-dst-count: got src=%u dst=%u want 2/2\n",
					       ane_src_count(nn),
					       ane_dst_count(nn));
					failures++;
				}
				if (ane_dst_size(nn, 1) != 0x4000ull ||
				    ane_chan_map(nn, 1, 1, &p1, &b1) != 0 ||
				    !p1 || b1 != 0x4000ull) {
					printf("FAIL m2-dst-count: second output size/map failed\n");
					failures++;
				}
				ane_free(nn);
			}
		}
		free(fbuf);
	}

	for (uint32_t bh = 1; bh <= next_handle; bh++) {
		if (live[bh]) {
			printf("FAIL m2-bo-sizing: BO %u leaked\n", bh);
			failures++;
			live[bh] = 0;
		}
	}

	printf("  [%s] ABI 2: checked BO sizing, stderr invariance, and multi-output counts\n",
	       failures == before ? "ok" : "FAIL");
}

static void run_io_export_fd(const char *path)
{
	const int before = failures;
	const int abis[] = { ANE_ABI_MAJOR, ANE_ABI_M2_MAJOR };
	struct ane_nn *nn;
	uint32_t want;
	int fd, flags;

	for (unsigned i = 0; i < sizeof(abis) / sizeof(abis[0]); i++) {
		abi_major = abis[i];
		mmap_countdown = 0;
		fake_prime_calls = 0;
		nn = ane_init(path);
		check(nn != NULL, "io export fixture init");
		if (!nn)
			continue;
		for (uint32_t dir = 0; dir < 2; dir++) {
			check(ane_io_handle(nn, dir, 0, &want) == 0, "resolve port handle");
			fd = ane_io_export_fd(nn, dir, 0);
			check(fd >= 0, "export logical port");
			if (fd < 0)
				continue;
			flags = fcntl(fd, F_GETFD);
			check(flags >= 0 && (flags & FD_CLOEXEC), "own a CLOEXEC fd");
			check(fake_last_prime_handle == want && fake_last_prime_flags == DRM_CLOEXEC,
			      "PRIME exports the logical port with CLOEXEC");
			close(fd);
		}
		check(ane_io_export_fd(nn, 2, 0) == -EINVAL && fake_prime_calls == 2,
		      "invalid port does not reach PRIME");
		fake_prime_unsupported = 1;
		check(ane_io_export_fd(nn, 1, 0) == -ENOSYS, "preserve kernel export error");
		fake_prime_unsupported = 0;
		ane_free(nn);
	}
	printf("  [%s] ane_io_export_fd logical-port DMA-BUF export\n",
	       failures == before ? "ok" : "FAIL");
}

int main(int argc, char **argv)
{
	const char *dir = argc > 1 ? argv[1] : "../fixtures/h14-anec";
	char path[512];

	/* One stream, so libane's expected mmap errors print in order, above the
	 * scenario that injected them, under any log collector (CI keeps stdout
	 * and stderr apart and merges them out of order). */
	setvbuf(stdout, NULL, _IOLBF, 0);
	dup2(STDOUT_FILENO, STDERR_FILENO);
	snprintf(path, sizeof(path), "%s/add/program-0.anec", dir);
	run_case("ABI 2: load, exec and free", ANE_ABI_M2_MAJOR, path, 0);
	run_case("ABI 2: first BO mmap fails", ANE_ABI_M2_MAJOR, path, 1);
	run_case("ABI 2: third BO mmap fails", ANE_ABI_M2_MAJOR, path, 3);
	run_case("ABI 1: load, submit and free (direct)", ANE_ABI_MAJOR, path, 0);
	run_case("ABI 1: third BO mmap fails (direct)", ANE_ABI_MAJOR, path, 3);
	run_case("ABI 1: load, submit and free (staged)", ANE_ABI_MAJOR, path, 0);
	run_case("ABI 1: third BO mmap fails (staged)", ANE_ABI_MAJOR, path, 3);
	run_ab(path);
	run_short_file(path, 64, 0);
	run_short_file(path, 64, 1);
	run_short_file(path, (1 << 20), 0);
	for (int staged = 0; staged < 2; staged++) {
		run_bad_header(path, "size past the chans[0] tile", 1, 0, staged);
		run_bad_header(path, "no chans[0] tile", 0, 0, staged);
		run_bad_header(path, "td_size past size", 0, 0x100000, staged);
	}
	run_section_release(path);
	run_sec_order(path);
	run_prog_lookup(path);
	run_exec_batch(path);
	run_v1_submit_batch(path);
	run_v1_resident_peers(path);
	run_prog_release_compat(path);
	run_m2_chan_map(path);
	run_open_error_prog_release(path);
	run_m2_bo_sizing_stderr_and_counts(path);
	run_io_export_fd(path);
	printf(failures ? "IOCTL-CHECK FAIL\n" : "IOCTL-CHECK PASS\n");
	return failures != 0;
}
