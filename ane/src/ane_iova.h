// SPDX-License-Identifier: GPL-2.0-only OR MIT
/* Copyright 2026 Joshua Warren / mlx-omarchy contributors. */

#ifndef __ANE_IOVA_H__
#define __ANE_IOVA_H__

#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdint.h>
typedef uint32_t u32;
typedef uint64_t u64;
#endif

/* Byte length of npages IOVA pages. A u32 page count shifted in u32
 * wraps at 4 GiB, which sized a BO's drm_mm node far smaller than the
 * range its PTEs then covered; widen before the shift. Also the byte
 * offset of page i inside a BO. */
static inline u64 ane_pages_to_bytes(u32 npages, unsigned long shift)
{
	return (u64)npages << shift;
}

#endif /* __ANE_IOVA_H__ */
