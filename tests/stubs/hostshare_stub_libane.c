/* Stub libane for tests/test_ane_hostshare_probe.py: each exec sleeps 45 us and adds one job and 36000 ns busy to the
 * file named by STUB_STATS, the way the driver's ane_stats does. Batched and fenced submit fail like the M1 driver. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include "ane.h"

static unsigned long long busy, jobs;

static void flush_stats(void)
{
	FILE *f = fopen(getenv("STUB_STATS"), "w");

	fprintf(f, "busy_ns %llu\njobs %llu\n", busy, jobs);
	fclose(f);
}

struct ane_nn *__ane_init(const char *path, int dev)
{
	(void)dev;
	if (access(path, R_OK))
		return NULL;
	return (struct ane_nn *)calloc(1, 64);
}

int ane_exec(struct ane_nn *nn)
{
	struct timespec ts = {0, 45000};

	(void)nn;
	nanosleep(&ts, NULL);
	busy += 36000;
	jobs++;
	flush_stats();
	return 0;
}

int ane_exec_batch(struct ane_nn *nn, uint32_t batch)
{
	(void)nn;
	(void)batch;
	return -ENOSYS;
}

int ane_exec_sync(struct ane_nn *nn, uint32_t flags, int in_fence_fd, int *out_fence_fd)
{
	(void)nn;
	(void)flags;
	(void)in_fence_fd;
	(void)out_fence_fd;
	errno = EINVAL;
	return -1;
}

void ane_free(struct ane_nn *nn)
{
	free(nn);
}
