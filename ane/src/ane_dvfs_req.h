/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * The ANE's part of the PMP PTD power-state request word (PS-REQ, PTD register 0xf8).
 *
 * The word is shared: its other bits belong to other consumers of the same PMP (display, ISP, video decode, USB4 and, with the AGX vote, bit 9).
 * Die 0 ANE (ANE0) owns bit 10 (index 10 of the PMP soc-device table); on T6002 (M1 Ultra) Die 1 ANE (ANE2) owns bit 43 (index 43 = 0x2b of
 * apple,tunable-soc-device, with apple,tunable-soc-device-ps-group bit 43 set). Each ANE instance looks at its own bit only. An earlier version
 * of the level code required the exact word 0x60003000 and gave up ("ps-req-unexpected") when any other bit was set, which cost the whole ANE
 * clock level whenever the GPU vote or a video decode was active at ANE resume.
 *
 * Pure functions on the word, no kernel calls. ane/test/dvfs_model_test.py compiles ane_dvfs.c with this header against a fake PTD (the bit 9,
 * Die 1 bit 43 and other-bit cases).
 */
#ifndef ANE_DVFS_REQ_H
#define ANE_DVFS_REQ_H

#include <linux/types.h>

#define PS_ANE_SYS_ID		10
#define PS_ANE_SYS		((u64)1 << PS_ANE_SYS_ID)
#define PS_ANE_SYS_DIE1_ID	43
#define PS_ANE_SYS_DIE1		((u64)1 << PS_ANE_SYS_DIE1_ID)

static inline u64 ane_dvfs_req_bit(unsigned int id)
{
	return (u64)1 << id;
}

/* The up sequence may start: this instance's request is not set yet. */
static inline bool ane_dvfs_req_may_up(u64 req, unsigned int id)
{
	return !(req & ane_dvfs_req_bit(id));
}

static inline u64 ane_dvfs_req_up(u64 req, unsigned int id)
{
	return req | ane_dvfs_req_bit(id);
}

static inline u64 ane_dvfs_req_down(u64 req, unsigned int id)
{
	return req & ~ane_dvfs_req_bit(id);
}

/* After the acknowledge: the word reads back with the request set. Other bits may have changed meanwhile and are not this instance's business. */
static inline bool ane_dvfs_req_is_up(u64 req, unsigned int id)
{
	return !!(req & ane_dvfs_req_bit(id));
}

#endif /* ANE_DVFS_REQ_H */
