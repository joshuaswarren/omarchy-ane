// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// test_ane_session_idx.c — host test for the ane-session LOADIDX path:
// the M1-family index load must do the device work once per canonical
// (anec, ins, outs) key, a second LOADIDX of the same key must do none
// (the FNV-keyed cache covers idx keys too), and CALL must wire
// position-0 input/output tiles end to end against the fake node.
//
// Mutation: a LOADIDX that re-inits on every call (session_key_find
// bypassed for idx keys) fails the BO_INIT counts; a CALL that sends
// the wrong byte count fails short-input.
*/

/* ane_cpu_affinity.h (via ane-session.c) needs _GNU_SOURCE before any libc include */
#define _GNU_SOURCE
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
#include <sys/types.h>
#include <unistd.h>

#include <ane_accel.h>

#define ANE_SESSION_TEST
#include "ane-session.c"

/* ---- fake DRM node: counts BO_INITs and EXECs, answers the ioctls ---- */

#define FAKE_NODE "/dev/accel/accel0"

static int fake_fd = -1;
static unsigned n_bo_inits;
static unsigned n_execs;
static unsigned n_file_maps;
static int failures;

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

int __real_open(const char *path, int flags, ...);
int __real_ioctl(int fd, unsigned long request, ...);
void *__real_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off);

static int refuse(const char *what, unsigned long request)
{
	fprintf(stderr, "FAIL fake: %s refused (req=%#lx)\n", what, request);
	failures++;
	errno = EINVAL;
	return -1;
}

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
		fake_fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);
		return fake_fd;
	}
	if (!strncmp(path, "/dev/accel/", strlen("/dev/accel/"))) {
		errno = ENOENT;
		return -1;
	}
	return __real_open(path, flags, mode);
}

void *__wrap_mmap(void *addr, size_t len, int prot, int flags, int fd,
		  off_t off)
{
	if (fd != fake_fd) {
		n_file_maps += fd >= 0;
		return __real_mmap(addr, len, prot, flags, fd, off);
	}
	return __real_mmap(NULL, len, prot, MAP_PRIVATE | MAP_ANONYMOUS, -1,
			   0);
}

static int fake_ioctl(int fd, unsigned long request, void *arg)
{
	if (fd != fake_fd) {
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
		v->version_major = ANE_ABI_M2_MAJOR;
		v->version_minor = 0;
		v->version_patchlevel = 0;
		return 0;
	}
	case DRM_IOCTL_ANE_BO_INIT: {
		struct drm_ane_bo_init *a = arg;
		static uint32_t next_handle;

		if (!a->size)
			return refuse("BO_INIT size 0", request);
		a->handle = ++next_handle;
		a->offset = (uint64_t)next_handle << 32;
		n_bo_inits++;
		return 0;
	}
	case DRM_IOCTL_ANE_BO_FREE:
		return 0;
	case DRM_IOCTL_ANE_PROG_LOAD:
		((struct drm_ane_prog_load *)arg)->prog_id_out = 1;
		return 0;
	case DRM_IOCTL_ANE_PROC_CREATE:
		((struct drm_ane_proc_create *)arg)->proc_id_out = 1;
		return 0;
	case DRM_IOCTL_ANE_EXEC:
		n_execs++;
		return 0;
	case DRM_IOCTL_ANE_PROG_LOOKUP:
		((struct drm_ane_prog_lookup *)arg)->found_out = 0;
		((struct drm_ane_prog_lookup *)arg)->prog_id_out = 0;
		return 0;
	case DRM_IOCTL_ANE_PROG_RELEASE:
		return 0;
	case ANE_V3_GET_CAPS_IOCTL:
		errno = ENOTTY;
		return -1;
	}
	return refuse("unknown ioctl", request);
}

int __wrap_ioctl(int fd, unsigned long request, ...)
{
	va_list ap;
	void *arg;
	int ret;

	va_start(ap, request);
	arg = va_arg(ap, void *);
	va_end(ap);
	ret = fake_ioctl(fd, request, arg);
	if (ret < 0 && errno == 0)
		errno = EINVAL;
	return ret;
}

/* ---- the test ---- */

static unsigned count_sub(const char *hay, const char *needle)
{
	unsigned n = 0;
	const char *p = hay;

	while ((p = strstr(p, needle))) {
		n++;
		p++;
	}
	return n;
}

static int run_session(const char *lockpath, const char *cmds,
		       size_t cmds_len, const char *cmdpath,
		       const char *outpath, char **out_p, long *out_len_p)
{
	char *argv[3];
	int save_in = dup(0);
	int save_out = dup(1);
	int rc;
	FILE *fp = fopen(cmdpath, "w");
	long out_len;

	if (!fp) {
		*out_p = NULL;
		return -1;
	}
	fwrite(cmds, 1, cmds_len, fp);
	fclose(fp);
	fp = fopen(outpath, "w");
	fclose(fp);
	if (freopen(cmdpath, "r", stdin) != stdin ||
	    freopen(outpath, "w", stdout) != stdout) {
		*out_p = NULL;
		return -1;
	}
	argv[0] = (char *)"ane-session";
	argv[1] = (char *)"--lock";
	argv[2] = (char *)lockpath;
	/* The last session closed its node: that fd number may now be a file's. */
	fake_fd = -1;
	rc = ane_session_main(3, argv);
	fflush(stdout);
	dup2(save_out, 1);
	dup2(save_in, 0);
	close(save_out);
	close(save_in);
	fp = fopen(outpath, "rb");
	fseek(fp, 0, SEEK_END);
	out_len = ftell(fp);
	fseek(fp, 0, SEEK_SET);
	*out_p = malloc((size_t)out_len + 1);
	if (fread(*out_p, 1, (size_t)out_len, fp) != (size_t)out_len)
		out_len = 0;
	(*out_p)[out_len] = 0;
	fclose(fp);
	*out_len_p = out_len;
	return rc;
}

int main(void)
{
	char cmdpath[] = "/tmp/test_sidx_cmds-XXXXXX";
	char outpath[] = "/tmp/test_sidx_out-XXXXXX";
	char lockpath[] = "/tmp/test_sidx_lock-XXXXXX";
	const char *anec = "../fixtures/h14-anec/add/program-0.anec";
	uint64_t in_tile = 0, out_tile = 0;
	unsigned probe_inits = 0;
	char *out = NULL;
	char *cmds;
	size_t clen;
	int rc;
	int fd;
	long out_len = 0;
	struct ane_nn *probe;
	{
		char *tmp[3] = { cmdpath, outpath, lockpath };
		int i;

		for (i = 0; i < 3; i++) {
			fd = mkstemp(tmp[i]);
			if (fd < 0) {
				printf("FAIL session-idx: cannot create a temp file\n");
				return 1;
			}
			close(fd);
		}
	}

	/* Wire sizes for position 0 come from the device-derived table,
	 * the same values cmd_loadidx reads; a direct init pins them
	 * without hardcoding the fixture's tiles. */
	probe = __ane_init(anec, 0);
	check(probe != NULL, "probe: __ane_init bound the fixture");
	if (!probe) {
		return 1;
	}
	in_tile = __ane_src_size(probe, 0);
	out_tile = __ane_dst_size(probe, 0);
	ane_free(probe);
	check(in_tile > 0, "probe: src position 0 has a tile");
	check(out_tile > 0, "probe: dst position 0 has a tile");
	probe_inits = n_bo_inits;
	n_bo_inits = 0;
	n_execs = 0;

	/* Scenario 1: LOADIDX twice under two names (one program's
	 * device work -- the content key dedups), FREE + LOADIDX of the
	 * same key adds none, CALL runs one exec and wires out_tile
	 * bytes back. */
	clen = 3 * strlen(anec) + 512 + in_tile + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0 0\n", anec);
		p += sprintf(p, "LOADIDX b %s 0 0\n", anec);
		p += sprintf(p, "FREE a\n");
		p += sprintf(p, "LOADIDX c %s 0 0\n", anec);
		p += sprintf(p, "CALL b\n");
		for (k = 0; k < (int)in_tile; k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 1: session exit 0");
	check(count_sub(out, "OK LOADIDX") == 3,
	      "scenario 1: three LOADIDXs answered OK");
	check(count_sub(out, "OK LOADIDX a 1 1") == 1,
	      "scenario 1: LOADIDX a reports 1 in / 1 out");
	check(count_sub(out, "OK CALL b") == 1,
	      "scenario 1: CALL b answered OK");
	check(!count_sub(out, "ERR"), "scenario 1: no ERR replies");
	check(n_execs == 1,
	      "scenario 1: exactly one ANE_EXEC across the session");
	check(n_bo_inits == probe_inits,
	      "scenario 1: one program's worth of BO_INITs for the deduped idx key");
	/* The CALL reply is "OK CALL b <us>\n" then out_tile raw bytes
	 * (binary, can hold NULs), then the "OK QUIT\n" line. Measure by
	 * file position, never by string content. */
	{
		char *call_line = strstr(out, "OK CALL b ");
		long payload_start = -1;

		if (call_line) {
			char *nl = strchr(call_line, '\n');

			if (nl) {
				payload_start = nl + 1 - out;
			}
		}
		check(payload_start >= 0 &&
			      out_len - payload_start ==
				      (long)out_tile + (long)strlen("OK QUIT\n"),
		      "scenario 1: CALL b wires exactly out_tile bytes");
	}
	free(out);
	free(cmds);

	/* Scenario 2: a bind position the program does not expose is
	 * refused no-input-channel; like every refused command it fails
	 * the session. The idx path must init before it can know any
	 * channel's size, so the refusal does transient device work. */
	clen = strlen(anec) + 64;
	cmds = malloc(clen);
	snprintf(cmds, clen, "LOADIDX bad %s 99 0\nQUIT\n", anec);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 2: session exit 1 (failed LOADIDX)");
	check(count_sub(out, "no-input-channel 99") == 1,
	      "scenario 2: position 99 refused no-input-channel");
	free(out);
	free(cmds);

	/* Scenario 3: the cache key is the file's content. A byte-identical
	 * copy at another path shares the loaded program; a copy with one
	 * byte changed, in the middle or at the very end, does not. */
	{
		char same[] = "/tmp/test_sidx_same-XXXXXX";
		char mid[] = "/tmp/test_sidx_mid-XXXXXX";
		char last[] = "/tmp/test_sidx_last-XXXXXX";
		char *copies[3] = { same, mid, last };
		void *img = NULL;
		uint64_t size = 0;
		unsigned loader_maps;
		int i;

		check(!read_file_all(anec, &img, &size) && size,
		      "scenario 3: read the fixture");
		for (i = 0; i < 3 && img; i++) {
			uint8_t *b = img;
			FILE *fp;

			fd = mkstemp(copies[i]);
			fp = fd < 0 ? NULL : fdopen(fd, "wb");
			check(fp != NULL, "scenario 3: created a copy");
			if (!fp) {
				return 1;
			}
			if (i) {
				b[i == 1 ? size / 2 : size - 1] ^= 1;
			}
			fwrite(b, 1, (size_t)size, fp);
			if (i) {
				b[i == 1 ? size / 2 : size - 1] ^= 1;
			}
			fclose(fp);
		}
		free(img);

		clen = 4 * (strlen(anec) + 64);
		cmds = malloc(clen);
		/* A key never maps the file: a mapped file cut short by another
		 * process kills the session with SIGBUS. What the loader maps
		 * for the one real load is counted first. */
		n_file_maps = 0;
		snprintf(cmds, clen, "LOADIDX a %s 0 0\nQUIT\n", anec);
		rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
				 &out, &out_len);
		free(out);
		loader_maps = n_file_maps;

		n_bo_inits = 0;
		n_file_maps = 0;
		snprintf(cmds, clen,
			 "LOADIDX a %s 0 0\nLOADIDX b %s 0 0\nQUIT\n", anec,
			 same);
		rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
				 &out, &out_len);
		check(n_file_maps == loader_maps && loader_maps <= 1,
		      "scenario 3: hashing a file does not map it");
		check(rc == 0 && count_sub(out, "OK LOADIDX") == 2,
		      "scenario 3: the original and its copy load");
		check(n_bo_inits == probe_inits,
		      "scenario 3: a byte-identical copy shares the program");
		free(out);

		n_bo_inits = 0;
		snprintf(cmds, clen,
			 "LOADIDX a %s 0 0\nLOADIDX b %s 0 0\n"
			 "LOADIDX c %s 0 0\nQUIT\n", anec, mid, last);
		rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
				 &out, &out_len);
		check(rc == 0 && count_sub(out, "OK LOADIDX") == 3,
		      "scenario 3: three different files load");
		check(n_bo_inits == 3 * probe_inits,
		      "scenario 3: different bytes never share a program");
		free(out);
		free(cmds);
		for (i = 0; i < 3; i++) {
			unlink(copies[i]);
		}
	}

	/* Scenario 4: a file that cannot be read is refused by name, before
	 * any device work. */
	clen = 128;
	cmds = malloc(clen);
	n_bo_inits = 0;
	snprintf(cmds, clen, "LOADIDX gone /nonexistent/p.anec 0 0\nQUIT\n");
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1 && count_sub(out, "ERR LOADIDX gone unreadable") == 1,
	      "scenario 4: a missing file is refused as unreadable");
	check(n_bo_inits == 0, "scenario 4: no device work for it");
	free(out);

	/* An empty file still gets a key, and the loader is what refuses it. */
	snprintf(cmds, clen, "LOADIDX empty /dev/null 0 0\nQUIT\n");
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1 &&
	      count_sub(out, "ERR LOADIDX empty device-open-failed") == 1,
	      "scenario 4: an empty file reaches the loader");
	free(out);
	free(cmds);

	/* Scenario 5: a file longer than one read has the key of all its bytes,
	 * around the 64 KiB piece too. */
	{
		static const size_t sizes[] = { 0, 31, 65535, 65536, 65537,
						131072, 200003 };
		char big[] = "/tmp/test_sidx_big-XXXXXX";
		uint8_t *bytes = malloc(200003);
		uint64_t key = 0;
		size_t i;

		fd = mkstemp(big);
		check(fd >= 0 && bytes, "scenario 5: made a file");
		if (fd < 0 || !bytes) {
			return 1;
		}
		for (i = 0; i < 200003; i++) {
			bytes[i] = (uint8_t)(i * 131 + (i >> 8) * 17);
		}
		for (i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
			check(!ftruncate(fd, 0) &&
				      pwrite(fd, bytes, sizes[i], 0) ==
					      (ssize_t)sizes[i],
			      "scenario 5: wrote the file");
			check(!file_key(big, &key) &&
				      key == ane_xxh64(bytes, sizes[i]),
			      "scenario 5: the key covers the whole file");
		}
		close(fd);
		unlink(big);
		free(bytes);
	}

	if (!failures) {
		printf("PASS session-idx\n");
	}
	return failures ? 1 : 0;
}
