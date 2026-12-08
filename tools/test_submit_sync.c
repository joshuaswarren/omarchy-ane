// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
 * Host-only ABI-1 minor-1 wire-format contract test (no device needed).
 *
 * Pins the driver-side UAPI against the numbers aurora-lily's Rust side
 * computes (src/ane.rs): the SUBMIT_SYNC ioctl number (DRM_IOWR over
 * DRM_COMMAND_BASE + 0x0b with our struct size), the struct layout of
 * drm_ane_submit_sync (lily's repr(C) DrmAneSubmitSync), and the
 * ANE_SUBMIT_SYNC_OUT_FENCE flag bit (1 << 0). A mismatch in any of
 * these makes lily's supports_v1_dmabuf_sync probe or its fenced
 * submit fail against a healthy driver, so the contract is worth
 * pinning on both sides.
 *
 * usage: test_submit_sync   (exit 0 = pass)
 */

#define _GNU_SOURCE
#include <drm/drm.h>
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>

#include <ane_accel.h>

static int failures = 0;

#define CHECK(cond, what)                                                  \
	do {                                                               \
		if (!(cond)) {                                             \
			printf("FAIL: %s\n", what);                        \
			failures++;                                        \
		}                                                          \
	} while (0)

/* lily: fn drm_ioc(dir: u32, nr: u64, size: usize) -> u64 =
 * (dir << 30) | (size << 16) | ((0x64'u32' type 'd') << 8) | nr, per
 * drm.h's _IOC encoding; DRM_COMMAND_BASE = 0x40. */
static uint64_t lily_drm_ioc(uint32_t dir, uint64_t nr, uint64_t size)
{
	return ((uint64_t)dir << 30) | (size << 16) | ((uint64_t)'d' << 8) | nr;
}

int main(void)
{
	/* Layout: drm_ane_submit embedded first, then flags/in/out/pad.
	 * lily: DrmAneSubmitSync { submit: DrmAneSubmit, flags, in_fence_fd,
	 * out_fence_fd: i32, pad } — repr(C), 64-bit Linux. */
	CHECK(sizeof(struct drm_ane_submit) == 152, "drm_ane_submit is 152 B");
	CHECK(sizeof(struct drm_ane_submit_sync) == 168,
	      "drm_ane_submit_sync is 168 B");
	CHECK(offsetof(struct drm_ane_submit_sync, submit) == 0,
	      "submit embedded at offset 0");
	CHECK(offsetof(struct drm_ane_submit_sync, flags) == 152,
	      "flags at offset 152");
	CHECK(offsetof(struct drm_ane_submit_sync, in_fence_fd) == 156,
	      "in_fence_fd at offset 156");
	CHECK(offsetof(struct drm_ane_submit_sync, out_fence_fd) == 160,
	      "out_fence_fd at offset 160");
	CHECK(offsetof(struct drm_ane_submit_sync, pad) == 164,
	      "pad at offset 164");

	/* The ioctl number both sides must compute. */
	{
		uint64_t expect =
			lily_drm_ioc(3 /* IOC_RW: _IOC_READ|_IOC_WRITE */,
				     DRM_COMMAND_BASE + DRM_ANE_SUBMIT_SYNC,
				     sizeof(struct drm_ane_submit_sync));
		CHECK(DRM_IOCTL_ANE_SUBMIT_SYNC == (unsigned long)expect,
		      "DRM_IOCTL_ANE_SUBMIT_SYNC matches lily's drm_ioc number");
	}

	/* Flag bit: lily's DRM_ANE_SUBMIT_SYNC_OUT_FENCE = 1 << 0. */
	CHECK(ANE_SUBMIT_SYNC_OUT_FENCE == (1u << 0),
	      "OUT_FENCE is flag bit 0");

	if (failures) {
		printf("test_submit_sync: %d failure%s\n", failures,
		       failures == 1 ? "" : "s");
		return 1;
	}
	printf("test_submit_sync: all contract checks passed\n");
	return 0;
}
