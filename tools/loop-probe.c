/* loop-probe: per-job cost of ane_exec_loop (state-swap loop) vs repeated
 * ane_exec, plus the device-busy counter delta for each. Scratch probe, not
 * part of the build. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "ane.h"

#define STATS "/sys/bus/platform/devices/26bc04000.ane/ane_stats"

static double now_ms(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static void read_stats(unsigned long long *busy, unsigned long long *jobs)
{
	FILE *f = fopen(STATS, "r");
	char key[32];
	unsigned long long v;

	*busy = 0;
	*jobs = 0;
	if (!f)
		return;
	while (fscanf(f, "%31s %llu", key, &v) == 2) {
		if (!strcmp(key, "busy_ns"))
			*busy = v;
		else if (!strcmp(key, "jobs"))
			*jobs = v;
	}
	fclose(f);
}

int main(int argc, char **argv)
{
	struct ane_nn *nn;
	unsigned long long b0, j0, b1, j1;
	double t0, t1;
	uint32_t hops = 64;
	int ret;

	if (argc < 2) {
		fprintf(stderr, "usage: loop-probe prog.anec [hops]\n");
		return 1;
	}
	if (argc > 2)
		hops = (uint32_t)strtoul(argv[2], NULL, 10);
	nn = ane_init(argv[1]);
	if (!nn) {
		fprintf(stderr, "ane_init failed: %s\n", strerror(errno));
		return 1;
	}
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "warm exec failed\n");
		return 1;
	}

	read_stats(&b0, &j0);
	t0 = now_ms();
	for (uint32_t i = 0; i < hops; i++) {
		if (ane_exec(nn) < 0) {
			fprintf(stderr, "exec %u failed\n", i);
			return 1;
		}
	}
	t1 = now_ms();
	read_stats(&b1, &j1);
	printf("exec x%u: %.3f ms/job wall | jobs +%llu busy +%llu ns -> %.3f ms/job busy\n",
	       hops, (t1 - t0) / hops, j1 - j0, b1 - b0,
	       (j1 > j0) ? (double)(b1 - b0) / (double)(j1 - j0) / 1e6 : 0.0);

	read_stats(&b0, &j0);
	t0 = now_ms();
	ret = ane_exec_loop(nn, hops, 0, 0);
	t1 = now_ms();
	read_stats(&b1, &j1);
	if (ret < 0) {
		printf("exec_loop: FAILED ret=%d errno=%d (%s)\n", ret, errno,
		       strerror(errno));
		return 2;
	}
	printf("exec_loop(%u): %.3f ms/job wall | jobs +%llu busy +%llu ns -> %.3f ms/job busy\n",
	       hops, (t1 - t0) / hops, j1 - j0, b1 - b0,
	       (j1 > j0) ? (double)(b1 - b0) / (double)(j1 - j0) / 1e6 : 0.0);
	return 0;
}
