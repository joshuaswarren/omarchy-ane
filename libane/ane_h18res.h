// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#ifndef __ANE_H18RES_H__
#define __ANE_H18RES_H__

#include <stdint.h>
#include "ane.h"

/*
// ABI-0 backend for the T8152 (M6) ANE, the ane_h18 resident-call module.
//
// ane_h18 registers its accel driver as "ane_h18" with no .major, so the
// node reports DRM version 0.0 and carries no submit ABI. What it does
// register are the resident ioctls (ane/h18/ane_h18_res_uapi.h): RETAIN
// keeps an ANEP pack's program in an engine slot, CALL_ONE / CALL_MULTI_IO
// run it, FREE releases it. This backend adapts that surface to the
// __ane_* index path so ane-run / ane-session drive the node unchanged.
//
// Mapping: the ANEP io table's dir==0 records in order are the src
// positions __ane_send takes, dir==1 records the dst positions __ane_read
// takes. __ane_send stages bytes; ane_exec issues one CALL_MULTI_IO naming
// every non-embedded input surface and every output surface; __ane_read
// copies out of the last exec's staging. Sends persist across execs like
// the M1 channel contents do.
//
// Two kernel rules shape the open path:
// - RETAIN by firmware basename (ioctl 2) is DRM_RENDER_ALLOW, but the
//   pack comes from /lib/firmware as-is, so embedded-input programs stay
//   embedded -- and this module refuses every call on one (the td chain's
//   embedded-io DMA lane is undriven, issue #731). Name-retain is used
//   only for a pack byte-identical to its /lib/firmware basename and free
//   of embedded inputs.
// - RETAIN_MEM (ioctl 5) needs CAP_SYS_ADMIN. It is the path for any pack
//   not staged under /lib/firmware, and for embedded packs (the io table
//   is un-embedded first, the only way this module will call them).
*/

#define ANE_H18RES_MAX_SEC 16
#define ANE_H18RES_MAX_IO 8 /* ANE_H18_RES_MAX_USER_IO */

struct ane_h18res_surface {
	uint32_t id;
	uint64_t size;
	uint8_t embedded; /* dir==0 && dsize>0 at retain time */
};

/* Device state; hangs off nn->h18. */
struct ane_h18res_dev {
	uint64_t handle;
	struct ane_h18res_surface src[ANE_H18RES_MAX_IO];
	struct ane_h18res_surface dst[ANE_H18RES_MAX_IO];
	uint32_t nsrc, ndst;
	void *in_stage[ANE_H18RES_MAX_IO];
	void *out_stage[ANE_H18RES_MAX_IO];
	uint64_t latency_ns, digest; /* last exec */
};

int ane_h18res_open(struct ane_nn *nn, const char *path);
void ane_h18res_close(struct ane_nn *nn);
int ane_h18res_exec(struct ane_nn *nn);
int ane_h18res_exec_staged(struct ane_nn *nn, void *const *inputs,
			   void *const *outputs);
uint64_t ane_h18res_src_size(struct ane_nn *nn, uint32_t idx);
uint64_t ane_h18res_dst_size(struct ane_nn *nn, uint32_t idx);
void ane_h18res_send(struct ane_nn *nn, void *from, uint32_t idx);
void ane_h18res_read(struct ane_nn *nn, void *to, uint32_t idx);

/* Last exec's device-side timing and output digest (CALL_MULTI_IO /
 * CALL_ONE outputs), for receipts and cross-engine parity probes; 0 on a
 * non-h18 nn or before the first exec. */
uint64_t ane_h18res_last_latency_ns(struct ane_nn *nn);
uint64_t ane_h18res_last_digest(struct ane_nn *nn);

#endif /* __ANE_H18RES_H__ */
