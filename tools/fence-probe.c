/* fence-probe: is DRM_ANE_SUBMIT_SYNC fenced submission asynchronous on this
 * driver? Submits one job with an out-fence and polls the fence immediately
 * after the ioctl returns. POLLIN already set => completion is synchronous
 * (the ABI-1 completion contract) and pipelining cannot overlap host work.
 * Scratch probe, not part of the build. */
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include "ane.h"

/* mirrors ane/src/uapi/drm/ane_accel.h; not exported by libane/ane.h */
#ifndef ANE_SUBMIT_SYNC_OUT_FENCE
#define ANE_SUBMIT_SYNC_OUT_FENCE (1u << 0)
#endif

static double now_ms(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

int main(int argc, char **argv)
{
	struct ane_nn *nn;
	int fd = -1, ret, pr;
	struct pollfd p;
	double t0, t1;

	if (argc < 2) {
		fprintf(stderr, "usage: fence-probe prog.anec\n");
		return 1;
	}
	nn = ane_init(argv[1]);
	if (!nn) {
		fprintf(stderr, "ane_init failed: %s\n", strerror(errno));
		return 1;
	}
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "warm exec failed\n");
		return 1;
	}

	t0 = now_ms();
	ret = ane_exec_sync(nn, ANE_SUBMIT_SYNC_OUT_FENCE, -1, &fd);
	t1 = now_ms();
	if (ret < 0) {
		printf("submit_sync: FAILED errno=%d (%s)\n", errno,
		       strerror(errno));
		return 2;
	}
	p.fd = fd;
	p.events = POLLIN;
	p.revents = 0;
	pr = poll(&p, 1, 0);
	printf("submit_sync: ok out_fence_fd=%d ioctl %.3f ms\n", fd, t1 - t0);
	printf("immediate poll=%d POLLIN=%d -> completion %s\n", pr,
	       (p.revents & POLLIN) ? 1 : 0,
	       (p.revents & POLLIN) ? "ALREADY SIGNALED (synchronous)"
				    : "pending (async)");

	t0 = now_ms();
	if (ane_exec(nn) < 0) {
		fprintf(stderr, "plain exec failed\n");
		return 1;
	}
	t1 = now_ms();
	printf("plain ane_exec: %.3f ms\n", t1 - t0);
	return 0;
}
