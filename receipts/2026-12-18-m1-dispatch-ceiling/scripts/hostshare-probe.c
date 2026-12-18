/* hostshare-probe: wall and device-busy per job for one program called in a loop, one line per run.
 * Output is read by tools/ane_hostshare.py. Not part of the build; compile in a tree with libane built:
 *   gcc -I libane -I ane/src/uapi/drm -O2 -std=gnu99 -o hostshare-probe hostshare-probe.c libane/libane.a -lm
 * usage: hostshare-probe NAME prog.anec STATS_PATH HOPS RUNS [abi]
 * STATS_PATH is the platform node's ane_stats file (busy_ns, jobs). With "abi" the probe ends by asking the driver
 * for a 2-call batched exec and a fenced exec and prints its answers; on a driver without them these fail with
 * ENOSYS or EINVAL and run nothing. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include "ane.h"

/* ane/src/uapi/drm/ane_accel.h:218; the header needs kernel types libane's own build does not pull in */
#ifndef ANE_SUBMIT_SYNC_OUT_FENCE
#define ANE_SUBMIT_SYNC_OUT_FENCE (1u << 0)
#endif

static double now_us(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e6 + t.tv_nsec / 1e3;
}

static int read_stats(const char *path, unsigned long long *busy, unsigned long long *jobs)
{
	FILE *f = fopen(path, "r");
	char key[32];
	unsigned long long v;
	int seen = 0;

	if (!f)
		return -1;
	while (fscanf(f, "%31s %llu", key, &v) == 2) {
		if (!strcmp(key, "busy_ns")) {
			*busy = v;
			seen |= 1;
		} else if (!strcmp(key, "jobs")) {
			*jobs = v;
			seen |= 2;
		}
	}
	fclose(f);
	return seen == 3 ? 0 : -1;
}

/* The device lock, as tools/ane-session.c does it. The idle guard may hold /var/tmp/ane-run.lock on an inherited fd
 * named by ANE_LOCK_HELD_FD; that fd is trusted only when it is open on the very lock file (same dev and inode), and
 * then nothing more is done (a second flock would wait on the guard's own lock forever). Otherwise this process takes
 * the lock itself and holds it to exit. Never wrap the probe in flock. HOSTSHARE_LOCK_PATH and HOSTSHARE_LOCK_WAIT_S
 * (default 60) exist for the tests. Returns 0, or -1 after a message. */
static int take_lock(void)
{
	const char *path = getenv("HOSTSHARE_LOCK_PATH") ? getenv("HOSTSHARE_LOCK_PATH") : "/var/tmp/ane-run.lock";
	const char *wait_s = getenv("HOSTSHARE_LOCK_WAIT_S");
	const char *env = getenv("ANE_LOCK_HELD_FD");
	struct stat held, lock;
	long tenths = (wait_s ? atol(wait_s) : 60) * 10, t;
	int fd;

	if (env && *env && strspn(env, "0123456789") == strlen(env) && !fstat(atoi(env), &held) && !stat(path, &lock) &&
	    S_ISREG(held.st_mode) && held.st_dev == lock.st_dev && held.st_ino == lock.st_ino)
		return 0;
	fd = open(path, O_RDWR | O_CREAT, 0666);
	if (fd < 0) {
		fprintf(stderr, "cannot open lock %s: %s\n", path, strerror(errno));
		return -1;
	}
	for (t = 0;; t++) {
		if (!flock(fd, LOCK_EX | LOCK_NB))
			return 0;
		if (errno != EWOULDBLOCK || t >= tenths) {
			fprintf(stderr, "lock %s still held after %ld s\n", path, tenths / 10);
			return -1;
		}
		usleep(100000);
	}
}

static int cmp_d(const void *a, const void *b)
{
	double x = *(const double *)a, y = *(const double *)b;

	return (x > y) - (x < y);
}

int main(int argc, char **argv)
{
	struct ane_nn *nn;
	unsigned long long b0 = 0, j0 = 0, b1 = 0, j1 = 0;
	unsigned long hops, runs, r, i;
	double *call;
	int abi = argc > 6 && !strcmp(argv[6], "abi");

	if (argc < 6) {
		fprintf(stderr, "usage: hostshare-probe NAME prog.anec STATS_PATH HOPS RUNS [abi]\n");
		return 2;
	}
	hops = strtoul(argv[4], NULL, 10);
	runs = strtoul(argv[5], NULL, 10);
	if (!hops || !runs) {
		fprintf(stderr, "HOPS and RUNS must be positive\n");
		return 2;
	}
	if (take_lock())
		return 3;
	call = calloc(hops, sizeof(*call));
	nn = ane_init(argv[2]);
	if (!call || !nn) {
		fprintf(stderr, "ane_init failed: %s\n", strerror(errno));
		return 3;
	}
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "warm exec failed\n");
		return 3;
	}
	for (r = 0; r < runs; r++) {
		double t0, t1, tc;

		if (read_stats(argv[3], &b0, &j0)) {
			fprintf(stderr, "cannot read %s\n", argv[3]);
			return 3;
		}
		t0 = now_us();
		for (i = 0; i < hops; i++) {
			tc = now_us();
			if (ane_exec(nn) < 0) {
				fprintf(stderr, "exec %lu failed\n", i);
				return 3;
			}
			call[i] = now_us() - tc;
		}
		t1 = now_us();
		if (read_stats(argv[3], &b1, &j1)) {
			fprintf(stderr, "cannot read %s\n", argv[3]);
			return 3;
		}
		qsort(call, hops, sizeof(*call), cmp_d);
		/* jobs is the counter's delta: the analysis refuses a run where it differs from HOPS */
		printf("RUN fixture=%s hops=%lu jobs=%llu wall_us=%.3f busy_us=%.3f call_med_us=%.3f call_min_us=%.3f\n",
		       argv[1], hops, j1 - j0, (t1 - t0) / hops,
		       j1 > j0 ? (double)(b1 - b0) / 1e3 / (double)(j1 - j0) : 0.0,
		       call[hops / 2], call[0]);
		fflush(stdout);
	}
	if (abi) {
		int fd = -1, ret;

		/* libane reports failure both ways: a -errno return (batch) and errno set with -1 (sync) */
		errno = 0;
		ret = ane_exec_batch(nn, 2);
		printf("ABI batch2 ret=%d errno=%d\n", ret, ret < 0 ? (errno ? errno : -ret) : 0);
		errno = 0;
		ret = ane_exec_sync(nn, ANE_SUBMIT_SYNC_OUT_FENCE, -1, &fd);
		printf("ABI sync_out_fence ret=%d errno=%d\n", ret, ret < 0 ? (errno ? errno : -ret) : 0);
		if (fd >= 0)
			close(fd);
	}
	ane_free(nn);
	free(call);
	return 0;
}
