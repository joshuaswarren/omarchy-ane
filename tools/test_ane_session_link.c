// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// test_ane_session_link.c — host test for the ane-session LINK path:
// a consumer's input port borrows the producer's output BO, the linked
// ports leave the CALL wire in both directions (the producer's CALL
// answers no payload for the carried output, the consumer's CALL reads
// none for the carried input), and every BO_INIT is matched by exactly
// one BO_FREE across the session (the borrowed slot frees with its
// owner, once).
//
// Mutation: a consumer that still sends a linked input fails the
// short-input check; a free path that releases a borrowed slot fails
// the BO_FREE count; a CALL that reads a linked output back wires
// bytes the reply no longer carries.
*/

#define _GNU_SOURCE /* ane_cpu_affinity.h (via ane-session.c) needs it before any libc include */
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

/* Deterministic realloc failure injection for testing link_edge() OOM paths. */
static int fail_realloc_at = -1;
static int realloc_calls;

static void *test_realloc(void *ptr, size_t size)
{
	if (fail_realloc_at >= 0 && realloc_calls++ == fail_realloc_at) {
		return NULL;
	}
	return realloc(ptr, size);
}

#define realloc test_realloc
#define ANE_SESSION_TEST
#include "ane-session.c"
#undef realloc

/* ---- fake DRM node: counts BO_INITs/BO_FREEs/EXECs ---- */

#define FAKE_NODE "/dev/accel/accel0"

/* Every open of the fake node gets its own fd; a LINK session holds
 * two loaded programs at once, so the fake must answer ioctls on all
 * of them, not just the most recent open. */
static int fake_fds[16];
static unsigned n_fake_fds;
static unsigned n_bo_inits;
static unsigned n_bo_frees;
static unsigned n_execs;
static unsigned n_submits;		/* plain SUBMIT ioctls */
static unsigned n_batches;		/* SUBMIT_BATCH ioctls */
static uint32_t batch_counts[8];	/* member count of each of the first 8 */
static uint32_t last_bo_handle;
static uint32_t exec_handles[8][ANE_TILE_COUNT];
static int failures;

static int is_fake_fd(int fd)
{
	unsigned i;

	for (i = 0; i < n_fake_fds; i++) {
		if (fake_fds[i] == fd) {
			return 1;
		}
	}
	return 0;
}

static void check(int cond, const char *what)
{
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", what);
		failures++;
	}
}

/* A list call the test makes libane refuse before anything is posted,
 * as it does for a backend mix; -1 refuses none. */
static int fail_list_at = -1;
static int list_calls;

int __real_ane_exec_list(struct ane_nn **nns,
			 const struct ane_borrow *const *borrows,
			 const uint32_t *nborrows, uint32_t n);

int __wrap_ane_exec_list(struct ane_nn **nns,
			 const struct ane_borrow *const *borrows,
			 const uint32_t *nborrows, uint32_t n)
{
	if (list_calls++ == fail_list_at) {
		return -EOPNOTSUPP;
	}
	return __real_ane_exec_list(nns, borrows, nborrows, n);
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
		int fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);

		if (fd >= 0 && n_fake_fds < 16) {
			fake_fds[n_fake_fds++] = fd;
		}
		return fd;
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
	if (!is_fake_fd(fd)) {
		return __real_mmap(addr, len, prot, flags, fd, off);
	}
	return __real_mmap(NULL, len, prot, MAP_PRIVATE | MAP_ANONYMOUS, -1,
			   0);
}

static int fake_ioctl(int fd, unsigned long request, void *arg)
{
	if (!is_fake_fd(fd)) {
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
		v->version_major = ANE_ABI_MAJOR;	/* jw16 (t6001) reports ABI 1 */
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
		last_bo_handle = a->handle;
		n_bo_inits++;
		return 0;
	}
	case DRM_IOCTL_ANE_BO_FREE:
		n_bo_frees++;
		return 0;
	case DRM_IOCTL_ANE_PROG_LOAD:
		((struct drm_ane_prog_load *)arg)->prog_id_out = 1;
		return 0;
	case DRM_IOCTL_ANE_PROC_CREATE:
		((struct drm_ane_proc_create *)arg)->proc_id_out = 1;
		return 0;
	case DRM_IOCTL_ANE_SUBMIT:
		if (n_execs < 8) {
			struct drm_ane_submit *a = arg;

			memcpy(exec_handles[n_execs], a->handles,
			       sizeof(exec_handles[n_execs]));
		}
		n_execs++;
		n_submits++;
		return 0;
	case DRM_IOCTL_ANE_SUBMIT_BATCH: {
		struct drm_ane_submit_batch *b = arg;
		struct drm_ane_submit *subs =
			(void *)(uintptr_t)b->submits_ptr;
		uint32_t i;

		if (!b->count || b->count > DRM_ANE_SUBMIT_BATCH_MAX ||
		    !subs)
			return refuse("SUBMIT_BATCH bad array", request);
		if (n_batches < 8) {
			batch_counts[n_batches] = b->count;
		}
		n_batches++;
		for (i = 0; i < b->count; i++) {
			if (n_execs < 8) {
				memcpy(exec_handles[n_execs],
				       subs[i].handles,
				       sizeof(exec_handles[n_execs]));
			}
			n_execs++;
		}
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

static int handles_contain(unsigned exec, uint32_t handle)
{
	unsigned i;

	for (i = 0; i < ANE_TILE_COUNT; i++) {
		if (exec_handles[exec][i] == handle) {
			return 1;
		}
	}
	return 0;
}

static unsigned count_sub(const char *hay, long hay_len, const char *needle)
{
	unsigned n = 0;
	const char *p, *end = hay + hay_len;
	size_t nl = strlen(needle);

	for (p = hay; p + nl <= end; p++) {
		if (!memcmp(p, needle, nl)) {
			n++;
		}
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
	n_fake_fds = 0;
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

/* Byte count the CALL reply wires after its "OK CALL <name> ...\n"
 * line, up to the next reply line. The fake's BO maps are anonymous
 * zero pages, so a payload is all NULs and the first "OK" after the
 * line is always the next reply, never payload content. */
static long call_payload_bytes(const char *out, long out_len,
			       const char *name)
{
	char want[64];
	const char *line = NULL, *nl = NULL;
	const char *p, *end = out + out_len;
	size_t wlen;

	snprintf(want, sizeof(want), "OK CALL %s ", name);
	wlen = strlen(want);
	for (p = out; p + wlen < end; p++) {
		if (!memcmp(p, want, wlen)) {
			line = p;
			break;
		}
	}
	if (!line) {
		return -1;
	}
	for (nl = line + wlen; nl < end; nl++) {
		if (*nl == '\n') {
			break;
		}
	}
	if (nl == end) {
		return -1;
	}
	for (p = nl + 1; p + 1 < end; p++) {
		if (p[0] == 'O' && p[1] == 'K') {
			return p - (nl + 1);
		}
	}
	return -1;
}

/* Byte count wired after the first "OK <verb> " reply line, up to the
 * next reply; same zero-page argument as call_payload_bytes. */
static long chain_payload_bytes(const char *out, long out_len,
				const char *verb)
{
	const char *line = NULL, *nl, *p, *end = out + out_len;
	size_t vlen = strlen(verb);

	for (p = out; p + vlen < end; p++) {
		if (!memcmp(p, verb, vlen)) {
			line = p;
			break;
		}
	}
	if (!line) {
		return -1;
	}
	for (nl = line + vlen; nl < end && *nl != '\n'; nl++) {
	}
	for (p = nl; p + 1 < end; p++) {
		if (p[0] == 'O' && p[1] == 'K') {
			return p - nl - 1;
		}
	}
	return -1;
}

/* LONG_N copies of one fixture, each with its last byte changed, so
 * every copy has its own content key and its own program. */
#define LONG_N 36

static int long_fixtures(const char *src, char paths[LONG_N][40])
{
	FILE *fp = fopen(src, "rb");
	uint8_t *buf;
	long len;
	int k;

	if (!fp) {
		return -1;
	}
	fseek(fp, 0, SEEK_END);
	len = ftell(fp);
	fseek(fp, 0, SEEK_SET);
	buf = malloc((size_t)len);
	if (len < 1 || !buf || fread(buf, 1, (size_t)len, fp) != (size_t)len) {
		fclose(fp);
		free(buf);
		return -1;
	}
	fclose(fp);
	for (k = 0; k < LONG_N; k++) {
		int fd;

		strcpy(paths[k], "/tmp/test_slnk_prog-XXXXXX");
		fd = mkstemp(paths[k]);
		buf[len - 1] ^= (uint8_t)(k + 1);
		if (fd < 0 || write(fd, buf, (size_t)len) != len) {
			free(buf);
			return -1;
		}
		buf[len - 1] ^= (uint8_t)(k + 1);
		close(fd);
	}
	free(buf);
	return 0;
}

/* With `load`, "LOADIDX p<k> ..." for the first n copies; then
 * "<verb> p0 ... p<n-1>\n". */
static char *long_chain_cmds(char *p, char paths[LONG_N][40], int n,
			     int load, const char *verb)
{
	int k;

	for (k = 0; load && k < n; k++) {
		p += sprintf(p, "LOADIDX p%d %s 0 0\n", k, paths[k]);
	}
	p += sprintf(p, "%s", verb);
	for (k = 0; k < n; k++) {
		p += sprintf(p, " p%d", k);
	}
	*p++ = '\n';
	return p;
}

int main(void)
{
	char cmdpath[] = "/tmp/test_slnk_cmds-XXXXXX";
	char outpath[] = "/tmp/test_slnk_out-XXXXXX";
	char lockpath[] = "/tmp/test_slnk_lock-XXXXXX";
	const char *add = "../fixtures/h14-anec/add/program-0.anec";
	const char *mul = "../fixtures/h14-anec/mul-scalar/program-0.anec";
	uint64_t a_in = 0, a_out = 0, m_in = 0, m_out = 0;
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
				printf("FAIL session-link: cannot create a temp file\n");
				return 1;
			}
			close(fd);
		}
	}

	/* Probe both fixtures' dir-0 tiles, the same values the session
	 * reads, so nothing is hardcoded. The link needs a's output
	 * tile == b's input tile. */
	probe = __ane_init(add, 0);
	check(probe != NULL, "probe: __ane_init bound add");
	if (!probe) {
		return 1;
	}
	a_in = __ane_src_size(probe, 0);
	a_out = __ane_dst_size(probe, 0);
	ane_free(probe);
	probe = __ane_init(mul, 0);
	check(probe != NULL, "probe: __ane_init bound mul-scalar");
	if (!probe) {
		return 1;
	}
	m_in = __ane_src_size(probe, 0);
	m_out = __ane_dst_size(probe, 0);
	ane_free(probe);
	check(a_in > 0 && a_out > 0 && m_in > 0 && m_out > 0,
	      "probe: both fixtures expose dir-0 tiles");
	check(a_out == m_in,
	      "probe: add output tile == mul-scalar input tile");
	if (a_out != m_in) {
		fprintf(stderr, "add out %llu vs mul in %llu\n",
			(unsigned long long)a_out, (unsigned long long)m_in);
		return 1;
	}
	probe_inits = n_bo_inits;
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 1: a = add(ins 0,1 / out 0), b = mul-scalar(in 0 /
	 * out 0), LINK b's input 0 to a's output 0. CALL a wires both
	 * input tiles and answers no payload (its output is carried);
	 * CALL b wires no input and answers its output tile. Every
	 * BO_INIT is matched by one BO_FREE at QUIT -- the borrowed
	 * slot is released once, by its owner. */
	clen = 3 * (strlen(add) + strlen(mul)) + 512 + 2 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0 0\n", mul);
		p += sprintf(p, "LINK b 0 a out 0\n");
		p += sprintf(p, "CALL a\n");
		for (k = 0; k < (int)(2 * a_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL b\n");
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 1: session exit 0");
	check(count_sub(out, out_len, "OK LINK b 0") == 1,
	      "scenario 1: LINK answered OK");
	check(!count_sub(out, out_len, "ERR"), "scenario 1: no ERR replies");
	check(n_execs == 2,
	      "scenario 1: two ANE_EXECs across the session");
	check(call_payload_bytes(out, out_len, "a") == 0,
	      "scenario 1: CALL a wires no payload (output carried)");
	check(call_payload_bytes(out, out_len, "b") == (long)m_out,
	      "scenario 1: CALL b wires exactly its output tile");
	/* The dir-out link gives a's output a private BO (the ctx's own
	 * out BO could be a sibling's on a shared key): a's exec binds
	 * it as the output and b's exec binds it as the input. */
	check(n_bo_inits == probe_inits + 1,
	      "scenario 1: LINK inits exactly the private output BO");
	check(handles_contain(0, last_bo_handle),
	      "scenario 1: producer exec binds the private output BO");
	check(handles_contain(1, last_bo_handle),
	      "scenario 1: consumer exec binds the private output BO");
	check(n_bo_frees == n_bo_inits,
	      "scenario 1: every BO freed exactly once at QUIT");
	free(out);
	free(cmds);
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 2: the same dir-0 edge through dir "in" shares a's
	 * input 0 with b -- a still wires its inputs, b wires none. */
	clen = 3 * (strlen(add) + strlen(mul)) + 512 + 2 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0 0\n", mul);
		p += sprintf(p, "LINK b 0 a in 0\n");
		p += sprintf(p, "CALL a\n");
		for (k = 0; k < (int)(2 * a_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL b\n");
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 2: session exit 0");
	check(count_sub(out, out_len, "OK LINK b 0") == 1,
	      "scenario 2: dir-in LINK answered OK");
	check(!count_sub(out, out_len, "ERR"), "scenario 2: no ERR replies");
	check(call_payload_bytes(out, out_len, "a") == (long)a_out,
	      "scenario 2: dir-in share keeps a's output on the wire");
	check(call_payload_bytes(out, out_len, "b") == (long)m_out,
	      "scenario 2: CALL b wires exactly its output tile");
	free(out);
	free(cmds);
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 3: two names on one cached key carry independent
	 * borrow tables -- LINK answers OK for a self-edge (the borrow
	 * is per name and applied per CALL, never mutating the shared
	 * program). */
	clen = 3 * strlen(add) + 256;
	cmds = malloc(clen);
	snprintf(cmds, clen,
		 "LOADIDX x %s 0,1 0\nLOADIDX y %s 0,1 0\n"
		 "LINK x 0 x out 0\nQUIT\n",
		 add, add);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 0, "scenario 3: session exit 0 (shared-key LINK)");
	check(count_sub(out, out_len, "OK LINK x 0") == 1,
	      "scenario 3: LINK on a shared key answered OK");
	free(out);
	free(cmds);

	/* Scenario 4: a direction that is not in/out is refused. */
	clen = 2 * strlen(add) + 128;
	cmds = malloc(clen);
	snprintf(cmds, clen, "LOADIDX a %s 0,1 0\nLINK a 0 a side 0\nQUIT\n",
		 add);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 4: session exit 1 (bad dir)");
	check(count_sub(out, out_len, "bad-dir") == 1,
	      "scenario 4: non-in/out direction refused bad-dir");
	free(out);
	free(cmds);

	/* Scenario 5: CHAIN a b runs both calls in one round-trip --
	 * the payload is a's two input tiles (b's input is carried),
	 * the reply is exactly b's output tile. */
	clen = 3 * (strlen(add) + strlen(mul)) + 512 + 2 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0 0\n", mul);
		p += sprintf(p, "LINK b 0 a out 0\n");
		p += sprintf(p, "CHAIN a b\n");
		for (k = 0; k < (int)(2 * a_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 5: session exit 0 (CHAIN)");
	check(count_sub(out, out_len, "OK CHAIN ") == 1,
	      "scenario 5: CHAIN answered OK");
	check(!count_sub(out, out_len, "ERR"), "scenario 5: no ERR replies");
	check(n_execs == 2, "scenario 5: two execs inside the chain");
	/* Bytes between the OK CHAIN newline and the next reply are the
	 * concatenated wire outputs: a wires none (its output is
	 * carried), b wires its output tile. */
	check(chain_payload_bytes(out, out_len, "OK CHAIN ") == (long)m_out,
	      "scenario 5: CHAIN wires exactly b's output tile");
	free(out);
	free(cmds);
	n_execs = 0;

	/* Scenario 6: a chain naming a program that is not loaded
	 * refuses before device work and kills the session -- the
	 * payload length is unknowable. */
	clen = 2 * strlen(add) + 128;
	cmds = malloc(clen);
	snprintf(cmds, clen, "LOADIDX a %s 0,1 0\nCHAIN a ghost\nQUIT\n",
		 add);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 6: session exit 1 (chain not-loaded)");
	check(count_sub(out, out_len, "not-loaded") == 1,
	      "scenario 6: chain member not-loaded refused");
	free(out);
	free(cmds);

	/* Scenario 7: a chain of more than ANE_SESSION_MAX_PROGS names
	 * (repeats count) refuses before device work and kills the
	 * session -- it must not write past the fixed progs array. */
	clen = strlen(add) + 2 * (ANE_SESSION_MAX_PROGS + 1) + 128;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\nCHAIN", add);
		for (k = 0; k <= ANE_SESSION_MAX_PROGS; k++) {
			p += sprintf(p, " a");
		}
		p += sprintf(p, "\nQUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 7: session exit 1 (chain too-many)");
	check(count_sub(out, out_len, "ERR CHAIN too-many") == 1,
	      "scenario 7: over-long chain refused too-many");
	check(n_execs == 0, "scenario 7: no execs inside the refused chain");
	free(out);
	free(cmds);

	/* Scenario 8: FREEing a producer while a consumer still borrows its
	 * private output BO must be refused (`linked`) so the consumer cannot
	 * later submit a freed GEM handle; freeing the consumer first lets the
	 * producer FREE cleanly. */
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;
	clen = 2 * (strlen(add) + strlen(mul)) + 256;
	cmds = malloc(clen);
	snprintf(cmds, clen,
		 "LOADIDX a %s 0,1 0\nLOADIDX b %s 0 0\n"
		 "LINK b 0 a out 0\nFREE a\nQUIT\n",
		 add, mul);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 8a: session exit 1 (FREE linked producer)");
	check(count_sub(out, out_len, "ERR FREE a linked") == 1,
	      "scenario 8a: FREE of linked producer refused linked");
	check(n_bo_frees == n_bo_inits,
	      "scenario 8a: every BO freed once at QUIT");
	free(out);
	free(cmds);

	n_bo_inits = 0;
	n_bo_frees = 0;
	clen = 2 * (strlen(add) + strlen(mul)) + 256;
	cmds = malloc(clen);
	snprintf(cmds, clen,
		 "LOADIDX a %s 0,1 0\nLOADIDX b %s 0 0\n"
		 "LINK b 0 a out 0\nFREE b\nFREE a\nQUIT\n",
		 add, mul);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 0, "scenario 8b: FREE consumer then producer exits 0");
	check(count_sub(out, out_len, "OK FREE b") == 1 &&
	      count_sub(out, out_len, "OK FREE a") == 1,
	      "scenario 8b: both FREEs answered OK");
	check(n_bo_frees == n_bo_inits,
	      "scenario 8b: every BO freed once");
	free(out);
	free(cmds);

	/* Scenario 9: realloc failure mid-link_edge() must never double-free
	 * previously grown link arrays or leak BOs. First LINK establishes
	 * existing link_in/link_handle/link_in_tile allocations; second LINK
	 * triggers realloc failure on each successive realloc call (cons
	 * link_handle after link_in succeeded, and src link_out_tile after
	 * link_out succeeded). */
	{
		int fail_step;
		unsigned n_err_links = 0;

		clen = 3 * (strlen(add) + strlen(mul)) + 256;
		cmds = malloc(clen);
		snprintf(cmds, clen,
			 "LOADIDX p1 %s 0 0\nLOADIDX p2 %s 0 0\n"
			 "LOADIDX c %s 0,1 0\n"
			 "LINK c 0 p1 out 0\nLINK c 1 p2 out 0\nQUIT\n",
			 mul, mul, add);
		/* Inject OOM across every realloc in LOADIDX and both LINKs
		 * (including every realloc inside the second LINK where
		 * cons->link_* already hold live allocations). */
		for (fail_step = 0; fail_step <= 16; fail_step++) {
			n_bo_inits = 0;
			n_bo_frees = 0;
			realloc_calls = 0;
			fail_realloc_at = fail_step;
			rc = run_session(lockpath, cmds, strlen(cmds), cmdpath,
					 outpath, &out, &out_len);
			fail_realloc_at = -1;
			check(n_bo_frees == n_bo_inits,
			      "scenario 9: every BO freed once under realloc OOM");
			if (rc == 1) {
				check(count_sub(out, out_len, "ERR ") >= 1,
				      "scenario 9: OOM session answered ERR");
				n_err_links += count_sub(out, out_len,
							 "ERR LINK c ");
			}
			free(out);
		}
		check(n_err_links >= 5,
		      "scenario 9: exercised >=5 realloc OOM paths in LINK");
		free(cmds);
	}

	/* Scenario 10: LOADIDX with a non-identity input order (`1,0`) must
	 * map LINK's CSV port positions through `buffer_id` for both
	 * ane_io_handle() (dir=in source) and ane_exec_map() borrows
	 * (consumer input), rather than addressing hardware channel 0. */
	{
		const char *mul2 = "../fixtures/h14-anec/mul/program-0.anec";
		char *p;
		uint32_t a_ch5, a_ch6, priv_out;

		n_bo_inits = 0;
		n_bo_frees = 0;
		n_execs = 0;
		memset(exec_handles, 0, sizeof(exec_handles));
		clen = strlen(add) + 2 * strlen(mul2) + 512 + 6 * a_in + 1;
		cmds = malloc(clen);
		p = cmds;
		/* Distinct anec binaries ensure a and b/c do not share a
		 * cached session_key, so their default input BOs differ. */
		p += sprintf(p, "LOADIDX a %s 1,0 0\n", add);
		p += sprintf(p, "LOADIDX b %s 1,0 0\n", mul2);
		p += sprintf(p, "LOADIDX c %s 1,0 0\n", mul2);
		p += sprintf(p, "CALL a\n");
		memset(p, 0x11, (size_t)(2 * a_in));
		p += 2 * a_in;
		p += sprintf(p, "LINK b 0 a in 0\n");
		p += sprintf(p, "CALL b\n");
		memset(p, 0x22, (size_t)a_in);
		p += a_in;
		p += sprintf(p, "LINK c 0 a out 0\n");
		p += sprintf(p, "CALL a\n");
		memset(p, 0x33, (size_t)(2 * a_in));
		p += 2 * a_in;
		p += sprintf(p, "CALL c\n");
		memset(p, 0x44, (size_t)a_in);
		p += a_in;
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
		rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
				 &out_len);
		check(rc == 0,
		      "scenario 10: LOADIDX 1,0 + LINK session exits 0");
		check(!count_sub(out, out_len, "ERR"),
		      "scenario 10: no ERR replies");
		check(n_execs == 4, "scenario 10: four execs");
		/* H14 add fixture binds src 0 -> tile slot 5 and src 1 -> slot 6
		 * (dst 0 -> slot 4). With `1,0`, CSV pos 0 is src 1 (slot 6). */
		a_ch5 = exec_handles[0][5];
		a_ch6 = exec_handles[0][6];
		check(a_ch5 != 0 && a_ch6 != 0 && a_ch5 != a_ch6,
		      "scenario 10: a has distinct src handles on slots 5 and 6");
		check(exec_handles[1][6] == a_ch6,
		      "scenario 10: LINK b 0 a in 0 borrows a's slot 6 onto b's slot 6");
		check(exec_handles[1][5] != a_ch5 && exec_handles[1][5] != a_ch6,
		      "scenario 10: b's unlinked CSV pos 1 (slot 5) keeps its own BO");
		priv_out = exec_handles[2][4];
		check(priv_out != 0,
		      "scenario 10: a's linked output uses a private BO on slot 4");
		check(exec_handles[3][6] == priv_out,
		      "scenario 10: LINK c 0 a out 0 lands on c's CSV pos 0 (slot 6)");
		check(exec_handles[3][5] != priv_out,
		      "scenario 10: c's unlinked CSV pos 1 (slot 5) untouched");
		check(n_bo_frees == n_bo_inits,
		      "scenario 10: every BO freed once");
		free(out);
		free(cmds);
	}

	/* Scenario 11: a chain longer than one list posts as consecutive
	 * lists of at most ANE_SESSION_LIST_MAX members, not as one SUBMIT
	 * per member (20 members: 16 + 4), and CHAINR takes the same path.
	 * Mutation: the old `n <= ANE_SESSION_LIST_MAX` gate posts 20
	 * SUBMITs and no batch. */
	{
		char paths[LONG_N][40];
		char *p;
		int k;

		check(!long_fixtures(mul, paths),
		      "scenario 11: fixture copies written");
		clen = LONG_N * (64 + 8 + (size_t)m_in) * 2 + 512;
		cmds = malloc(clen);
		n_execs = n_submits = n_batches = 0;
		list_calls = 0;
		p = long_chain_cmds(cmds, paths, 20, 1, "CHAIN");
		for (k = 0; k < (int)(20 * m_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p = long_chain_cmds(p, paths, 20, 0, "CHAINR");
		p += sprintf(p, "QUIT\n");
		rc = run_session(lockpath, cmds, (size_t)(p - cmds), cmdpath,
				 outpath, &out, &out_len);
		check(rc == 0, "scenario 11: session exit 0 (20-member CHAIN)");
		check(!count_sub(out, out_len, "ERR"),
		      "scenario 11: no ERR replies");
		check(count_sub(out, out_len, "OK CHAIN ") == 1 &&
		      count_sub(out, out_len, "OK CHAINR ") == 1,
		      "scenario 11: CHAIN and CHAINR answered OK");
		check(n_execs == 40, "scenario 11: 20 execs per chain pass");
		check(n_submits == 0,
		      "scenario 11: no member posted as a single SUBMIT");
		check(n_batches == 4 && batch_counts[0] == 16 &&
		      batch_counts[1] == 4 && batch_counts[2] == 16 &&
		      batch_counts[3] == 4,
		      "scenario 11: each pass is a list of 16 and a list of 4");
		check(chain_payload_bytes(out, out_len, "OK CHAIN ") ==
		      (long)(20 * m_out) &&
		      chain_payload_bytes(out, out_len, "OK CHAINR ") ==
		      (long)(20 * m_out),
		      "scenario 11: each pass wires all 20 output tiles");
		free(out);

		/* Scenario 12: the second of three lists is refused before
		 * anything is posted (36 members: 16 listed, 20 serial). The
		 * refused list's wire inputs are already in the BOs; the
		 * last four members' are still on the stream and must be
		 * read, or the CALL after the chain is never parsed.
		 * Mutation: skipping every wire read after a refusal leaves
		 * 4 input tiles on the stream. */
		n_execs = n_submits = n_batches = 0;
		list_calls = 0;
		fail_list_at = 1;
		p = long_chain_cmds(cmds, paths, LONG_N, 1, "CHAIN");
		for (k = 0; k < (int)(LONG_N * m_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL p0\n");
		for (k = 0; k < (int)m_in; k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "QUIT\n");
		rc = run_session(lockpath, cmds, (size_t)(p - cmds), cmdpath,
				 outpath, &out, &out_len);
		fail_list_at = -1;
		check(rc == 0, "scenario 12: session exit 0 (refused list)");
		check(!count_sub(out, out_len, "ERR"),
		      "scenario 12: no ERR replies");
		check(count_sub(out, out_len, "OK CHAIN ") == 1,
		      "scenario 12: CHAIN answered OK");
		check(n_batches == 1 && batch_counts[0] == 16,
		      "scenario 12: the first list was posted");
		check(n_submits == 20 + 1,
		      "scenario 12: the other 20 members ran serially, then the CALL");
		check(chain_payload_bytes(out, out_len, "OK CHAIN ") ==
		      (long)(LONG_N * m_out),
		      "scenario 12: the chain wires all 36 output tiles");
		check(count_sub(out, out_len, "OK CALL p0 ") == 1,
		      "scenario 12: the CALL after the chain is parsed");
		free(out);
		free(cmds);
		for (k = 0; k < LONG_N; k++) {
			unlink(paths[k]);
		}
	}

	/* Scenario 13: two names on one cached key share one program's
	 * BOs, so they never sit in one list (a list places every input
	 * before any exec). The chain is cut before the repeat instead of
	 * running serially as a whole: x b | y.
	 * Mutation: no cut posts one list of 3, y's input over x's. */
	{
		char *p;
		int k;

		clen = 2 * strlen(add) + strlen(mul) + 512 +
		       4 * (size_t)a_in + (size_t)m_in;
		cmds = malloc(clen);
		n_execs = n_submits = n_batches = 0;
		p = cmds;
		p += sprintf(p, "LOADIDX x %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0 0\n", mul);
		p += sprintf(p, "LOADIDX y %s 0,1 0\n", add);
		p += sprintf(p, "CHAIN x b y\n");
		for (k = 0; k < (int)(4 * a_in + m_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "QUIT\n");
		rc = run_session(lockpath, cmds, (size_t)(p - cmds), cmdpath,
				 outpath, &out, &out_len);
		check(rc == 0, "scenario 13: session exit 0 (repeated key)");
		check(!count_sub(out, out_len, "ERR"),
		      "scenario 13: no ERR replies");
		check(n_execs == 3 && n_submits == 0,
		      "scenario 13: three execs, none as a single SUBMIT");
		check(n_batches == 2 && batch_counts[0] == 2 &&
		      batch_counts[1] == 1,
		      "scenario 13: the list is cut before the repeated key");
		check(chain_payload_bytes(out, out_len, "OK CHAIN ") ==
		      (long)(2 * a_out + m_out),
		      "scenario 13: the chain wires all three output tiles");
		free(out);
		free(cmds);
	}

	unlink(cmdpath);
	unlink(outpath);
	unlink(lockpath);

	if (!failures) {
		printf("PASS session-link\n");
	}
	return failures ? 1 : 0;
}
