/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/* userspace-sim stub: the ioctl numbering the shim needs */
#ifndef _SIM_DRM_H
#define _SIM_DRM_H
#include <asm-generic/ioctl.h>
#define DRM_IOCTL_BASE		'd'
#define DRM_IOWR(nr, type)	_IOWR(DRM_IOCTL_BASE, nr, type)
#define DRM_COMMAND_BASE	0x40
#endif
