// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/* libane/ane.c is_ane_device(): a driver must be 'ane' or 'ane_'-prefixed,
   and its DRM ABI major must be one of the known ANE ABIs (1/2/3) or 0,
   which a suffixed bring-up module reports when it declares no submit ABI
   (the ane_h18 resident-call node on T8152 registers no .major). The name
   check runs before the ABI check so a non-ANE node reporting a colliding
   ABI never masquerades as this driver.

   ane.c is a static-inline translation unit; we include it here with the
   variadic ioctl() it calls rebound to a fake that reports a chosen
   (name, ABI) pair - no kernel, no hardware. */

#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <drm.h>

static const char *fake_name;
static int fake_major = 1, fake_minor = 0;

static int fake_ioctl(int fd, unsigned long req, ...)
{
	va_list ap;
	drm_version_t *v;
	unsigned n;
	(void)fd; (void)req;
	va_start(ap, req);
	v = va_arg(ap, drm_version_t *);
	va_end(ap);
	v->version_major = fake_major;
	v->version_minor = fake_minor;
	v->version_patchlevel = 0;
	if (!v->name) {			/* length probe call */
		v->name_len = strlen(fake_name);
		return 0;
	}
	n = v->name_len;
	if (n > strlen(fake_name))
		n = strlen(fake_name);
	memcpy(v->name, fake_name, n);
	v->name_len = n;
	return 0;
}

#define ioctl(fd, req, ...) fake_ioctl(fd, req, ##__VA_ARGS__)

#include "../libane/ane.c"

static int probe(const char *name, int major)
{
	int abi = -1;
	fake_name = name;
	fake_major = major;
	return is_ane_device(0, &abi, NULL) == 0 ? abi : -1;
}

int main(void)
{
	/* accepted names at a valid ABI */
	assert(probe("ane", 1) == 1);
	assert(probe("ane_h18", 3) == 3);
	assert(probe("ane_t6021", 3) == 3);
	/* a suffixed module that declares no ABI is admitted as ABI 0:
	 * the node opens for enumeration and its driver-private ioctls;
	 * the submit paths refuse it later (the M6 t8152 case) */
	assert(probe("ane_h18", 0) == 0);
	assert(probe("ane_t6021", 0) == 0);
	assert(probe("ane", 0) == 0);
	/* an ANE-named node reporting an ABI this libane does not know is
	 * still rejected */
	assert(probe("ane_h18", 4) < 0);
	assert(probe("ane", 9) < 0);
	/* a name that is not an ANE is rejected first, whatever its ABI */
	assert(probe("nvidia", 1) < 0);
	assert(probe("amdgpu", 3) < 0);
	assert(probe("anetool", 3) < 0);	/* 'ane' without '_' must not pass */
	assert(probe("", 1) < 0);
	printf("test_ane_devname: ok\n");
	return 0;
}
