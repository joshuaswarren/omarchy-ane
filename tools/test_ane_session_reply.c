// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// test_ane_session_reply.c — host test for the ane-session hot-path
// allocation and reply-flush diet. The real ane_session_main runs over a
// command file against a fake DRM node whose EXEC is a deterministic
// fake device: every output tile byte is a function of every input tile
// byte (padding included), so the CALL reply payload can be checked
// byte for byte against a host model.
//
// Checks (fixture prog "add", one 32 KiB input and one 32 KiB output bound
// at position 0 via LOADIDX ... 0 0):
//
//  1. wire bit-exactness: each CALL's out_tile payload bytes equal the host
//     model of the fake device applied to the exact input bytes sent;
//  2. one reply flush per command: with the 1 MiB stdio buffer a reply that
//     fits is one fflush — and therefore one write() — so a session of
//     L LOADIDX + N CALL + QUIT answers with exactly N+2 stdout flushes
//     (the old header-flush-plus-payload-flush path answered 2N+2);
//  3. steady-state CALL allocates nothing: with a resident STATE registered,
//     the scratch and wire buffers are cached on the name, so the CALLs
//     after the first perform zero malloc/calloc/realloc calls (the old
//     path malloc'd and freed the scratch on every CALL);
//  4. lower-bound width guards: the bound tiles are nonzero and exactly
//     the port-table sizes, the state run stays inside its tile
//     (run_bytes > 0, off + run_bytes <= tile), and the reply stream is
//     measured by file position, never by string content (payloads are
//     binary and can hold NULs).
//
// Any argument serves the real session protocol on stdin/stdout over the
// fake node (the ABBA bench drives this mode from Python).
*/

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

#define FAKE_NODE "/dev/accel/accel0"
#define MAX_BO 4096

static int fake_fd = -1;
static int failures;
static void *bo_map[MAX_BO];
static unsigned n_execs;
static uint64_t dev_in_n[16];	/* surface sizes of the EXEC input BOs */
static unsigned dev_nin;	/* how many the last EXEC bound */

/* instrumentation: armed only while the session main runs */
static int armed;
static unsigned n_flush;		/* fflush(stdout) calls */
static unsigned n_callok;	/* CALL replies seen (via the OK CALL line) */
static unsigned n_alloc;		/* malloc/calloc/realloc while armed past CALL 1 */

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

/* ---- fake DRM node ---- */

int __real_open(const char *path, int flags, ...);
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
	void *m;

	if (fd != fake_fd) {
		return __real_mmap(addr, len, prot, flags, fd, off);
	}
	m = __real_mmap(NULL, len, prot, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (m != MAP_FAILED && (uint64_t)off >> 32 < MAX_BO) {
		bo_map[(uint64_t)off >> 32] = m;
	}
	return m;
}

/* ---- the fake device: out byte = f(all input bytes), padding included ---- */

static uint64_t fnv(uint64_t h, const uint8_t *b, uint64_t n)
{
	uint64_t i;

	for (i = 0; i < n; i++) {
		h = (h ^ b[i]) * 0x100000001b3ull;
	}
	return h;
}

static void device_f(const uint8_t *const *in, const uint64_t *in_n,
		     unsigned nin, uint8_t *const *out, const uint64_t *out_n,
		     unsigned nout)
{
	uint64_t h = 0xcbf29ce484222325ull;
	unsigned i;
	uint64_t b;

	for (i = 0; i < nin; i++) {
		h = fnv(h, in[i], in_n[i]);
	}
	for (i = 0; i < nout; i++) {
		for (b = 0; b < out_n[i]; b++) {
			out[i][b] = (uint8_t)((h >> ((b * 7) & 31)) ^
					      (b * 131) ^ (i * 17) ^ 0xa5);
			if (!(b & 7)) {
				h = h * 6364136223846793005ull +
				    1442695040888963407ull;
			}
		}
	}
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

		if (!a->size) {
			errno = EINVAL;
			return -1;
		}
		a->handle = ++next_handle;
		a->offset = (uint64_t)next_handle << 32;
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
	case DRM_IOCTL_ANE_EXEC: {
		struct drm_ane_exec *a = arg;
		struct drm_ane_exec_io *io = (void *)(uintptr_t)a->io_ptr;
		const uint8_t *in[16];
		uint8_t *out[16];
		uint64_t in_n[16], out_n[16];
		unsigned nin = 0, nout = 0, i;

		n_execs++;
		dev_nin = 0;
		for (i = 0; i < a->count && dev_nin < 16; i++) {
			if (io[i].type == 0) {
				dev_in_n[dev_nin++] = io[i].size;
			}
		}
		for (i = 0; i < a->count; i++) {
			uint8_t *m = bo_map[io[i].bo_handle];

			if (io[i].type == 0) {
				in[nin] = m;
				in_n[nin++] = io[i].size;
			} else {
				out[nout] = m;
				out_n[nout++] = io[i].size;
			}
		}
		device_f(in, in_n, nin, out, out_n, nout);
		return 0;
	}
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
	errno = EINVAL;
	return -1;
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
	if (ret < 0 && errno == 0) {
		errno = EINVAL;
	}
	return ret;
}

/* ---- instrumentation wraps: glibc stdio bypasses PLT write, so the
 * syscall count is taken at the stdio layer: with the 1 MiB buffer, one
 * fflush of a sub-buffer reply is exactly one write(). ---- */

int __real_fflush(void *stream);
int __wrap_fflush(void *stream)
{
	if (armed && stream == stdout) {
		n_flush++;
	}
	return __real_fflush(stream);
}

int __real_vprintf(const char *fmt, va_list ap);
int __wrap_vprintf(const char *fmt, va_list ap)
{
	/* The OK CALL header is printed with vprintf (which the compiler
	 * may rewrite to vfprintf(stdout, ...)); count CALL replies so the
	 * alloc counter arms only after the first CALL (the scratch and wire
	 * caches warm on call 1). */
	if (armed && !strncmp(fmt, "OK CALL ", 8)) {
		n_callok++;
	}
	return __real_vprintf(fmt, ap);
}

int __real_vfprintf(void *s, const char *fmt, va_list ap);
int __wrap_vfprintf(void *s, const char *fmt, va_list ap)
{
	if (armed && s == stdout && !strncmp(fmt, "OK CALL ", 8)) {
		n_callok++;
	}
	return __real_vfprintf(s, fmt, ap);
}

void *__real_malloc(size_t n);
void *__wrap_malloc(size_t n)
{
	if (armed && n_callok >= 1) {
		n_alloc++;
	}
	return __real_malloc(n);
}

void *__real_calloc(size_t a, size_t b);
void *__wrap_calloc(size_t a, size_t b)
{
	if (armed && n_callok >= 1) {
		n_alloc++;
	}
	return __real_calloc(a, b);
}

void *__real_realloc(void *p, size_t n);
void *__wrap_realloc(void *p, size_t n)
{
	if (armed && n_callok >= 1) {
		n_alloc++;
	}
	return __real_realloc(p, n);
}

/* ---- the test driver ---- */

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
	armed = 1;
	n_flush = n_callok = n_alloc = 0;
	rc = ane_session_main(3, argv);
	armed = 0;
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
	if (fread(*out_p, 1, (size_t)out_len, fp) != (size_t)out_len) {
		out_len = 0;
	}
	(*out_p)[out_len] = 0;
	fclose(fp);
	*out_len_p = out_len;
	return rc;
}

/* Host model of the fake device for one input tile -> one output tile.
 * The device hashes the whole input BO surface (tile plus guard padding,
 * which the anonymous mmap leaves zero); the model pads the same way. */
static void host_model(const uint8_t *in, uint64_t in_n, uint8_t *out,
		       uint64_t out_n)
{
	const uint8_t *inp[16];
	uint64_t inpn[16];
	uint8_t *outp[1];
	uint64_t outpn[1];
	uint8_t *full[16];
	unsigned i, nin = dev_nin ? dev_nin : 1;

	/* The device hashes every bound input BO. The wire wrote only the
	 * first one's tile; the rest of that surface and any further input
	 * BOs are zero from the anonymous mmap, so the model pads the same
	 * way. */
	for (i = 0; i < nin; i++) {
		uint64_t surf = dev_nin ? dev_in_n[i] : in_n;

		full[i] = calloc((size_t)surf, 1);
		if (i == 0) {
			memcpy(full[i], in, (size_t)in_n);
		}
		inp[i] = full[i];
		inpn[i] = surf;
	}
	outp[0] = out;
	outpn[0] = out_n;
	device_f(inp, inpn, nin, outp, outpn, 1);
	for (i = 0; i < nin; i++) {
		free(full[i]);
	}
}

int main(int argc, char **argv)
{
	char cmdpath[] = "/tmp/test_srep_cmds-XXXXXX";
	char outpath[] = "/tmp/test_srep_out-XXXXXX";
	char lockpath[] = "/tmp/test_srep_lock-XXXXXX";
	const char *anec = "../fixtures/h14-anec/add/program-0.anec";
	const unsigned ncalls = 8;
	uint64_t in_tile = 0, out_tile = 0;
	char *out = NULL;
	char *cmds;
	size_t clen;
	long out_len = 0;
	int rc, fd, i;
	struct ane_nn *probe;

	/* Any argument: serve the real session protocol on stdin/stdout
	 * over the fake node (the ABBA bench drives this mode). */
	if (argc > 1) {
		return ane_session_main(argc, argv);
	}

	{
		char *tmp[3] = { cmdpath, outpath, lockpath };

		for (i = 0; i < 3; i++) {
			fd = mkstemp(tmp[i]);
			if (fd < 0) {
				printf("FAIL session-reply: cannot create a temp file\n");
				return 1;
			}
			close(fd);
		}
	}

	/* Pin the wire sizes from the device-derived table, the same values
	 * cmd_loadidx reads. Lower-bound width guards: both tiles must be
	 * nonzero and equal, and the reply must fit the 1 MiB stdio buffer
	 * so one fflush is exactly one write(). */
	probe = __ane_init(anec, 0);
	check(probe != NULL, "probe: __ane_init bound the fixture");
	if (!probe) {
		return 1;
	}
	in_tile = __ane_src_size(probe, 0);
	out_tile = __ane_dst_size(probe, 0);
	ane_free(probe);
	check(in_tile > 0 && in_tile == 32768,
	      "probe: input tile is the port-table 32 KiB, nonzero");
	check(out_tile > 0 && out_tile == 32768,
	      "probe: output tile is the port-table 32 KiB, nonzero");
	check(in_tile + out_tile + 64 < (1u << 20),
	      "probe: a CALL reply fits the 1 MiB stdio buffer (one write)");

	/* Scenario 1: LOADIDX + N CALLs + QUIT. Every CALL's payload must equal
	 * the host model byte for byte, and the session must answer with
	 * exactly N+2 stdout flushes (one per reply). */
	clen = strlen(anec) + 64 + ncalls * (in_tile + 16) + 16;
	cmds = malloc(clen);
	{
		char *p = cmds;
		unsigned k;

		p += sprintf(p, "LOADIDX a %s 0 0\n", anec);
		for (k = 0; k < ncalls; k++) {
			p += sprintf(p, "CALL a\n");
			for (i = 0; i < (int)in_tile; i++) {
				*p++ = (char)((k * 131 + i * 7) & 0xff);
			}
		}
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 1: session exit 0");
	check(n_execs == ncalls, "scenario 1: one EXEC per CALL");
	check(n_flush == ncalls + 2,
	      "scenario 1: exactly one stdout flush per reply (N CALLs + LOADIDX + QUIT)");
	{
		/* Walk the reply stream by position: "OK LOADIDX ...\n", then
		 * per CALL "OK CALL a <us>\n" + out_tile raw bytes, then
		 * "OK QUIT\n". Payloads are binary (may hold NULs). */
		char *p = out;
		char *nl = strchr(p, '\n');
		unsigned k;
		int bad = 0, count_ok = 0;
		uint8_t *expect = malloc((size_t)out_tile);

		check(nl != NULL && !strncmp(p, "OK LOADIDX", 10),
		      "scenario 1: reply starts with OK LOADIDX");
		p = nl + 1;
		for (k = 0; k < ncalls; k++) {
			char *cnl;
			uint8_t *inbuf = malloc((size_t)in_tile);
			unsigned j;

			cnl = strchr(p, '\n');
			if (!cnl || strncmp(p, "OK CALL a ", 10)) {
				bad = 1;
				free(inbuf);
				break;
			}
			count_ok++;
			for (j = 0; j < (unsigned)in_tile; j++) {
				inbuf[j] = (uint8_t)((k * 131 + j * 7) & 0xff);
			}
			host_model(inbuf, in_tile, expect, out_tile);
			if (memcmp(cnl + 1, expect, (size_t)out_tile)) {
				bad = 1;
			}
			p = cnl + 1 + out_tile;
			free(inbuf);
		}
		check(count_ok == ncalls && !bad,
		      "scenario 1: every CALL payload bit-exact vs the host model (0 mismatches)");
		check(p && !strcmp(p, "OK QUIT\n") &&
		      (long)(p - out) + (long)strlen("OK QUIT\n") == out_len,
		      "scenario 1: reply stream ends exactly after OK QUIT");
		free(expect);
	}
	free(out);
	free(cmds);
	out = NULL;
	n_execs = 0;
	dev_nin = 0;

	/* Scenario 2: LOADIDX + STATE + N CALLs + QUIT. The state leaves both
	 * wire ports (the tiles are carried device-side), so each CALL is a
	 * header-only reply — and after the first CALL warms the name's
	 * scratch cache, no allocation may happen while the remaining CALLs
	 * run. */
	clen = strlen(anec) + 128 + ncalls * 16 + 16;
	cmds = malloc(clen);
	{
		char *p = cmds;
		uint64_t off0 = 0;
		unsigned k;

		p += sprintf(p, "LOADIDX a %s 0 0\n", anec);
		/* STATE a <in_idx 0> <out_idx 0> <run_bytes 512> <nruns 1>
		 * followed by nruns raw u64 offsets. Width guard: the run
		 * must stay inside the tile. */
		check(512 > 0 && 512 <= in_tile && 0 + 512 <= in_tile,
		      "scenario 2: state run within the tile bounds");
		/* The offsets ride the stream as raw u64s right after the
		 * command line — no extra text token on the line. */
		p += sprintf(p, "STATE a 0 0 512 1\n");
		memcpy(p, &off0, sizeof(off0));
		p += sizeof(off0);
		for (k = 0; k < ncalls; k++) {
			p += sprintf(p, "CALL a\n");
		}
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 2: session exit 0");
	check(n_execs == ncalls, "scenario 2: one EXEC per CALL");
	check(n_callok == ncalls,
	      "scenario 2: every CALL answered OK (header-only reply)");
	check(n_flush == ncalls + 3,
	      "scenario 2: one flush per reply (N CALLs + LOADIDX + STATE + QUIT)");
	check(n_alloc == 0,
	      "scenario 2: zero allocations while steady-state CALLs run (cached scratch/wire)");
	free(out);
	free(cmds);

	if (!failures) {
		printf("PASS session-reply\n");
	}
	return failures ? 1 : 0;
}
