// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// test_ane_session_plan.c — host test for the ane-session PLAN path:
// an emitted ANCP chain-plan image (ane_chain_plan.c's emitter, the
// same bytes tools/ane_chain_plan.py writes) wires every edge the
// plan binds as a LINK borrow -- an internal producer->consumer slot
// links dir "out" (the producer's reply drops the output, the
// consumer's CALL sends nothing for it), a value read by several
// later steps links its second and later consumers dir "in" on the
// first consumer's input, and emitted slots stay off the link wire
// so their bytes still answer to the host.
//
// Mutation: a PLAN that links an emitted producer makes its reply
// answer no payload and fails the emitted-tile check; a missing
// consumer-side borrow wires input bytes the scenario sends none of;
// a bad image or an unloaded program name must refuse without
// recording a half-wired edge.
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

#define ANE_SESSION_TEST
#include "ane-session.c"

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


/* Emit the descriptor's ANCP image to <path>; the session reads it
 * back the way a caller of tools/ane_chain_plan.py -o would hand it
 * over. */
static int write_plan(const char *path, const struct ancp_plan *plan)
{
	uint8_t *img = malloc(ANCP_SIZE);
	FILE *fp;
	int rc = -1;

	if (!img || ancp_emit_image(plan, img)) {
		free(img);
		return -1;
	}
	fp = fopen(path, "wb");
	if (fp) {
		rc = fwrite(img, 1, ANCP_SIZE, fp) == ANCP_SIZE ? 0 : -1;
		fclose(fp);
	}
	free(img);
	return rc;
}

int main(void)
{
	char cmdpath[] = "/tmp/test_splan_cmds-XXXXXX";
	char outpath[] = "/tmp/test_splan_out-XXXXXX";
	char lockpath[] = "/tmp/test_splan_lock-XXXXXX";
	char planpath[] = "/tmp/test_splan_plan-XXXXXX";
	const char *add = "../fixtures/h14-anec/add/program-0.anec";
	uint64_t a_in = 0, a_out = 0;
	unsigned probe_inits = 0;
	char *out = NULL;
	char *cmds;
	size_t clen;
	int rc;
	int fd;
	long out_len = 0;
	struct ane_nn *probe;
	{
		char *tmp[4] = { cmdpath, outpath, lockpath, planpath };
		int i;

		for (i = 0; i < 4; i++) {
			fd = mkstemp(tmp[i]);
			if (fd < 0) {
				printf("FAIL session-plan: cannot create a temp file\n");
				return 1;
			}
			close(fd);
		}
	}

	/* Probe the fixture's tiles the same way the session reads them
	 * -- nothing is hardcoded. */
	probe = __ane_init(add, 0);
	check(probe != NULL, "probe: __ane_init bound add");
	if (!probe) {
		return 1;
	}
	a_in = __ane_src_size(probe, 0);
	a_out = __ane_dst_size(probe, 0);
	ane_free(probe);
	check(a_in > 0 && a_out > 0,
	      "probe: the fixture exposes dir-0 tiles");
	probe_inits = n_bo_inits;
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 1: names a and b on one cached add program. The plan
	 * is x@5,w@6 -> a -> mid@4 -> b (with w also feeding b's input
	 * 6) -> out@4 emitted. PLAN must record two borrows: b's input
	 * 0 on a's output 0 (dir "out", the mid edge), and b's input 1
	 * on a's input 1 (dir "in", the w broadcast). CALL a wires both
	 * inputs and answers nothing; CALL b wires no input and answers
	 * its emitted tile. */
	{
		struct ancp_program progs[2] = {
			{ "a", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "b", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_step steps[2] = {
			{ 0, 0, 0, 3 },
			{ 1, 0, 3, 3 },
		};
		struct ancp_slot slots[4] = {
			{ 0x00000, 0x8000, 0, 0, 1, "x" },
			{ 0x08000, 0x8000, 0, 1, 1, "w" },
			{ 0x10000, 0x8000, 0, 1, 1, "mid" },
			{ 0x18000, 0x8000, 1, 1, 1, "out" },
		};
		struct ancp_binding binds[6] = {
			{ 0, 0, 0, 0 },
			{ 1, 0, 1, 0 },
			{ 0, 1, 2, 0 },
			{ 0, 0, 2, 1 },
			{ 1, 0, 1, 1 },
			{ 0, 1, 3, 1 },
		};
		struct ancp_handle bank1[4] = {
			{ 1, 0x00000, 0x8000 },
			{ 2, 0x08000, 0x8000 },
			{ 3, 0x10000, 0x8000 },
			{ 4, 0x18000, 0x8000 },
		};
		struct ancp_handle bank2[1] = {
			{ 0x100, 0x18000, 0x8000 },
		};
		uint32_t iset[4] = { 0, 1, 2, ANCP_SLOT_FREE };
		uint32_t oset[4] = { ANCP_SLOT_FREE, ANCP_SLOT_FREE, 0, 1 };
		struct ancp_plan plan = {
			0x400000000ull, 0x20000ull,
			progs, 2, steps, 2, slots, 4, binds, 6,
			bank1, 4, bank2, 1, iset, oset,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 1: plan image written");
	}
	clen = 4 * strlen(add) + strlen(planpath) +
	       512 + 2 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0,1 0\n", add);
		p += sprintf(p, "PLAN %s\n", planpath);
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
	{
		char want[80];

		snprintf(want, sizeof(want), "OK PLAN %s 2", planpath);
		check(count_sub(out, out_len, want) == 1,
		      "scenario 1: PLAN recorded two borrows");
	}
	check(!count_sub(out, out_len, "ERR"), "scenario 1: no ERR replies");
	check(n_execs == 2,
	      "scenario 1: two ANE_EXECs across the session");
	check(call_payload_bytes(out, out_len, "a") == 0,
	      "scenario 1: CALL a wires no payload (mid edge carried)");
	check(call_payload_bytes(out, out_len, "b") == (long)a_out,
	      "scenario 1: CALL b answers the emitted tile");
	check(n_bo_inits == probe_inits + 1,
	      "scenario 1: PLAN inits one private BO (the dir=out mid edge)");
	check(n_bo_frees == n_bo_inits,
	      "scenario 1: every BO freed exactly once at QUIT");
	free(out);
	free(cmds);
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 2: a three-step plan where the produced value v is
	 * emitted AND consumed twice. Emission changes no borrow: the
	 * host reads v's bytes through its bank2 handle, so both
	 * consumers still link onto a's output. The broadcast input w
	 * (read by all three steps) links its second and third
	 * consumers onto a's input -- four borrows total. */
	{
		struct ancp_program progs[3] = {
			{ "a", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "b", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "c", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_step steps[3] = {
			{ 0, 0, 0, 3 },
			{ 1, 0, 3, 3 },
			{ 2, 0, 6, 3 },
		};
		struct ancp_slot slots[5] = {
			{ 0x00000, 0x8000, 0, 0, 1, "x" },
			{ 0x08000, 0x8000, 0, 2, 1, "w" },
			{ 0x10000, 0x8000, 0, 2, 1, "v" },
			{ 0x18000, 0x8000, 1, 2, 1, "o1" },
			{ 0x20000, 0x8000, 2, 2, 1, "o2" },
		};
		struct ancp_binding binds[9] = {
			{ 0, 0, 0, 0 },
			{ 1, 0, 1, 0 },
			{ 0, 1, 2, 0 },
			{ 0, 0, 2, 1 },
			{ 1, 0, 1, 1 },
			{ 0, 1, 3, 1 },
			{ 0, 0, 2, 2 },
			{ 1, 0, 1, 2 },
			{ 0, 1, 4, 2 },
		};
		struct ancp_handle bank1[5] = {
			{ 1, 0x00000, 0x8000 },
			{ 2, 0x08000, 0x8000 },
			{ 3, 0x10000, 0x8000 },
			{ 4, 0x18000, 0x8000 },
			{ 5, 0x20000, 0x8000 },
		};
		struct ancp_handle bank2[3] = {
			{ 0x100, 0x10000, 0x8000 },
			{ 0x101, 0x18000, 0x8000 },
			{ 0x102, 0x20000, 0x8000 },
		};
		uint32_t iset[5] = { 0, 1, 2, ANCP_SLOT_FREE,
				   ANCP_SLOT_FREE };
		uint32_t oset[5] = { ANCP_SLOT_FREE, ANCP_SLOT_FREE, 0,
				   1, 2 };
		struct ancp_plan plan = {
			0x400000000ull, 0x28000ull,
			progs, 3, steps, 3, slots, 5, binds, 9,
			bank1, 5, bank2, 3, iset, oset,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 2: plan image written");
	}
	clen = 6 * strlen(add) + strlen(planpath) +
	       512 + 2 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX c %s 0,1 0\n", add);
		p += sprintf(p, "PLAN %s\n", planpath);
		p += sprintf(p, "CALL a\n");
		for (k = 0; k < (int)(2 * a_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL b\n");
		p += sprintf(p, "CALL c\n");
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 2: session exit 0");
	{
		char want[80];

		snprintf(want, sizeof(want), "OK PLAN %s 4", planpath);
		check(count_sub(out, out_len, want) == 1,
		      "scenario 2: PLAN recorded four borrows");
	}
	check(!count_sub(out, out_len, "ERR"), "scenario 2: no ERR replies");
	check(n_execs == 3,
	      "scenario 2: three ANE_EXECs across the session");
	check(call_payload_bytes(out, out_len, "a") == 0,
	      "scenario 2: CALL a wires nothing (v carried, host "
	      "reads it through bank2)");
	check(call_payload_bytes(out, out_len, "b") == (long)a_out,
	      "scenario 2: CALL b answers its emitted tile");
	check(call_payload_bytes(out, out_len, "c") == (long)a_out,
	      "scenario 2: CALL c answers its emitted tile");
	check(n_bo_frees == n_bo_inits,
	      "scenario 2: every BO freed exactly once at QUIT");
	free(out);
	free(cmds);
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 3: a file that is not a plan image is refused
	 * bad-image and marks the session failed. */
	clen = strlen(planpath) + 128;
	cmds = malloc(clen);
	{
		FILE *fp = fopen(planpath, "wb");

		fputs("not a plan", fp);
		fclose(fp);
	}
	snprintf(cmds, clen, "PLAN %s\nQUIT\n", planpath);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 3: session exit 1 (bad image)");
	check(count_sub(out, out_len, "bad-image") == 1,
	      "scenario 3: non-plan file refused bad-image");
	free(out);
	free(cmds);

	/* Scenario 4: a plan whose program name was never LOADed is
	 * refused not-loaded. */
	{
		struct ancp_program progs[1] = {
			{ "ghost", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_plan plan = {
			0x400000000ull, 0x8000ull,
			progs, 1, NULL, 0, NULL, 0, NULL, 0,
			NULL, 0, NULL, 0, NULL, NULL,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 4: plan image written");
	}
	clen = strlen(planpath) + 128;
	cmds = malloc(clen);
	snprintf(cmds, clen, "PLAN %s\nQUIT\n", planpath);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 4: session exit 1 (not loaded)");
	check(count_sub(out, out_len, "ERR PLAN ghost not-loaded") == 1,
	      "scenario 4: unloaded program refused not-loaded");
	free(out);
	free(cmds);

	/* Scenario 5: a binding whose surface matches no port buffer_id
	 * is refused bad-surface -- and records nothing (a refusal must
	 * never leave a half-wired plan). */
	{
		struct ancp_program progs[1] = {
			{ "a", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_step steps[1] = {
			{ 0, 0, 0, 1 },
		};
		struct ancp_slot slots[1] = {
			{ 0x00000, 0x8000, 0, 0, 1, "x" },
		};
		struct ancp_binding binds[1] = {
			{ 99, 0, 0, 0 },
		};
		struct ancp_handle bank1[1] = {
			{ 1, 0x00000, 0x8000 },
		};
		uint32_t iset[1] = { 0 };
		uint32_t oset[1] = { ANCP_SLOT_FREE };
		struct ancp_plan plan = {
			0x400000000ull, 0x8000ull,
			progs, 1, steps, 1, slots, 1, binds, 1,
			bank1, 1, NULL, 0, iset, oset,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 5: plan image written");
	}
	clen = 2 * strlen(add) + strlen(planpath) + 128;
	cmds = malloc(clen);
	snprintf(cmds, clen, "LOADIDX a %s 0,1 0\nPLAN %s\nQUIT\n",
		 add, planpath);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 5: session exit 1 (bad surface)");
	check(count_sub(out, out_len, "ERR PLAN a bad-surface") == 1,
	      "scenario 5: unknown surface refused bad-surface");
	free(out);
	free(cmds);

	/* Scenario 6: one packed slot carries two live ranges -- a
	 * produces m1 (read by b at step 1), then c produces m2 into
	 * the same slot (read by d at step 3). Each consumer must
	 * borrow the producer of its own range: b links onto a's
	 * output, d onto c's. The broadcast input w links b, c and d
	 * onto a's input -- five borrows. The mis-wire to watch:
	 * b must not borrow c's later output; CALL a answers no tile
	 * because m1 is carried. */
	{
		struct ancp_program progs[4] = {
			{ "a", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "b", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "c", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "d", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_step steps[4] = {
			{ 0, 0, 0, 3 },
			{ 1, 0, 3, 3 },
			{ 2, 0, 6, 3 },
			{ 3, 0, 9, 3 },
		};
		struct ancp_slot slots[6] = {
			{ 0x00000, 0x8000, 0, 0, 1, "x" },
			{ 0x08000, 0x8000, 0, 3, 1, "w" },
			{ 0x10000, 0x8000, 0, 3, 2, "m1" },
			{ 0x18000, 0x8000, 1, 1, 1, "j1" },
			{ 0x20000, 0x8000, 2, 2, 1, "r" },
			{ 0x28000, 0x8000, 3, 3, 1, "out" },
		};
		struct ancp_binding binds[12] = {
			{ 0, 0, 0, 0 },
			{ 1, 0, 1, 0 },
			{ 0, 1, 2, 0 },
			{ 0, 0, 2, 1 },
			{ 1, 0, 1, 1 },
			{ 0, 1, 3, 1 },
			{ 0, 0, 4, 2 },
			{ 1, 0, 1, 2 },
			{ 0, 1, 2, 2 },
			{ 0, 0, 2, 3 },
			{ 1, 0, 1, 3 },
			{ 0, 1, 5, 3 },
		};
		struct ancp_handle bank1[6] = {
			{ 1, 0x00000, 0x8000 },
			{ 2, 0x08000, 0x8000 },
			{ 3, 0x10000, 0x8000 },
			{ 4, 0x18000, 0x8000 },
			{ 5, 0x20000, 0x8000 },
			{ 6, 0x28000, 0x8000 },
		};
		struct ancp_handle bank2[1] = {
			{ 0x100, 0x28000, 0x8000 },
		};
		uint32_t iset[6] = { 0, 1, 2, ANCP_SLOT_FREE, 3,
				   ANCP_SLOT_FREE };
		uint32_t oset[6] = { ANCP_SLOT_FREE, ANCP_SLOT_FREE, 0, 1,
				   ANCP_SLOT_FREE, 2 };
		struct ancp_plan plan = {
			0x400000000ull, 0x30000ull,
			progs, 4, steps, 4, slots, 6, binds, 12,
			bank1, 6, bank2, 1, iset, oset,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 6: plan image written");
	}
	clen = 8 * strlen(add) + strlen(planpath) +
	       512 + 3 * a_in + 1;
	cmds = malloc(clen);
	{
		char *p = cmds;
		int k;

		p += sprintf(p, "LOADIDX a %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX b %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX c %s 0,1 0\n", add);
		p += sprintf(p, "LOADIDX d %s 0,1 0\n", add);
		p += sprintf(p, "PLAN %s\n", planpath);
		p += sprintf(p, "CALL a\n");
		for (k = 0; k < (int)(2 * a_in); k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL b\n");
		p += sprintf(p, "CALL c\n");
		for (k = 0; k < (int)a_in; k++) {
			*p++ = (char)(k & 0x5a);
		}
		p += sprintf(p, "CALL d\n");
		p += sprintf(p, "QUIT\n");
		clen = (size_t)(p - cmds);
	}
	rc = run_session(lockpath, cmds, clen, cmdpath, outpath, &out,
			 &out_len);
	check(rc == 0, "scenario 6: session exit 0");
	{
		char want[80];

		snprintf(want, sizeof(want), "OK PLAN %s 5", planpath);
		check(count_sub(out, out_len, want) == 1,
		      "scenario 6: PLAN recorded five borrows");
	}
	check(!count_sub(out, out_len, "ERR"), "scenario 6: no ERR replies");
	check(n_execs == 4,
	      "scenario 6: four ANE_EXECs across the session");
	check(call_payload_bytes(out, out_len, "a") == 0,
	      "scenario 6: CALL a wires nothing -- b borrowed a's "
	      "output, not c's later value in the same slot");
	check(call_payload_bytes(out, out_len, "c") == 0,
	      "scenario 6: CALL c wires nothing (m2 carried by d)");
	check(call_payload_bytes(out, out_len, "b") == (long)a_out,
	      "scenario 6: CALL b answers its unborrowed tile");
	check(call_payload_bytes(out, out_len, "d") == (long)a_out,
	      "scenario 6: CALL d answers the emitted tile");
	check(n_bo_frees == n_bo_inits,
	      "scenario 6: every BO freed exactly once at QUIT");
	free(out);
	free(cmds);
	n_bo_inits = 0;
	n_bo_frees = 0;
	n_execs = 0;

	/* Scenario 7: a plan that runs one program at two steps is
	 * refused re-used -- borrows live on the session_prog and
	 * apply to every CALL of that name, so the two steps' edges
	 * could not be told apart. */
	{
		struct ancp_program progs[2] = {
			{ "a", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
			{ "b", 0, 0, 0x30000000ull, 0x400000ull,
			  0x8000ull, 0x8000ull },
		};
		struct ancp_step steps[3] = {
			{ 0, 0, 0, 3 },
			{ 1, 0, 3, 3 },
			{ 0, 0, 6, 3 },
		};
		struct ancp_slot slots[4] = {
			{ 0x00000, 0x8000, 0, 0, 1, "x" },
			{ 0x08000, 0x8000, 0, 0, 1, "w" },
			{ 0x10000, 0x8000, 0, 2, 2, "m1" },
			{ 0x18000, 0x8000, 1, 2, 1, "out" },
		};
		struct ancp_binding binds[9] = {
			{ 0, 0, 0, 0 },
			{ 1, 0, 1, 0 },
			{ 0, 1, 2, 0 },
			{ 0, 0, 2, 1 },
			{ 1, 0, 1, 1 },
			{ 0, 1, 3, 1 },
			{ 0, 0, 2, 2 },
			{ 1, 0, 1, 2 },
			{ 0, 1, 3, 2 },
		};
		struct ancp_handle bank1[4] = {
			{ 1, 0x00000, 0x8000 },
			{ 2, 0x08000, 0x8000 },
			{ 3, 0x10000, 0x8000 },
			{ 4, 0x18000, 0x8000 },
		};
		uint32_t iset[4] = { 0, 1, 2, ANCP_SLOT_FREE };
		uint32_t oset[4] = { ANCP_SLOT_FREE, ANCP_SLOT_FREE, 0, 1 };
		struct ancp_plan plan = {
			0x400000000ull, 0x20000ull,
			progs, 2, steps, 3, slots, 4, binds, 9,
			bank1, 4, NULL, 0, iset, oset,
		};

		check(write_plan(planpath, &plan) == 0,
		      "scenario 7: plan image written");
	}
	clen = 4 * strlen(add) + strlen(planpath) + 128;
	cmds = malloc(clen);
	snprintf(cmds, clen,
		 "LOADIDX a %s 0,1 0\nLOADIDX b %s 0,1 0\nPLAN %s\nQUIT\n",
		 add, add, planpath);
	rc = run_session(lockpath, cmds, strlen(cmds), cmdpath, outpath,
			 &out, &out_len);
	check(rc == 1, "scenario 7: session exit 1 (re-used program)");
	check(count_sub(out, out_len, "ERR PLAN a re-used") == 1,
	      "scenario 7: repeated program refused re-used");
	free(out);
	free(cmds);

	if (!failures) {
		printf("PASS session-plan\n");
	}
	return failures ? 1 : 0;
}
