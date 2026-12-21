/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
#ifndef _ANE_H18_RES_UAPI_H
#define _ANE_H18_RES_UAPI_H

#ifdef __KERNEL__
#include <drm/drm.h>
#else
/* Userspace libdrm headers are flat: <drm.h> carries DRM_IOWR and
 * DRM_COMMAND_BASE. The <drm/drm.h> path only exists in the kernel tree
 * and on hosts whose libdrm ships a drm/ subdirectory. */
#include <drm.h>
#endif
#include <linux/ioctl.h>
#include <linux/types.h>

#define ANE_H18_RES_ABI_VERSION	1U
#define ANE_H18_RES_IOC_MAGIC	'H'

/*
 * ANE_H18_IOC_CALL_IO: execute one retained resident program with explicit
 * input and output surface payloads on the exclusive 0600 resident debugfs fd.
 *
 * Input fields:
 *   version        : must equal ANE_H18_RES_ABI_VERSION (1).
 *   flags          : 0 or ANE_H18_RES_CALL_F_NODIGEST.
 *   handle         : 64-bit resident handle returned by ASCII "retain".
 *   in_surface_id  : ANEP plain-input surface id (dir == 0, with both ANEP
 *                    data offset and data size equal to 0) of that program.
 *   out_surface_id : ANEP output surface id (dir == 1) of that program.
 *   in_len         : bytes to read from in_ptr (1 .. in_surface.size).
 *                    Writable input tail [in_len .. in_surface.size) is zeroed
 *                    before PROCEDURE_CALL.
 *   out_len        : bytes to write to out_ptr (1 .. out_surface.size).
 *                    Full output surface(s) are zeroed before PROCEDURE_CALL;
 *                    out_len bytes are copied to out_ptr only after matched
 *                    finish.
 *   in_ptr         : userspace pointer to in_len input bytes (non-zero).
 *   out_ptr        : userspace pointer to out_len output buffer (non-zero).
 *   reserved       : must be 0 on input; set to 0 on output.
 *
 * Output buffer and metadata fields are valid only when ioctl returns 0
 * (unspecified on any errno, as copy_to_user may partially copy before EFAULT):
 *   latency_ns     : matched-finish call latency in nanoseconds.
 *   digest         : FNV-1a 64-bit digest over all u32 words of out_surface_id
 *                    (0 when ANE_H18_RES_CALL_F_NODIGEST is set).
 *   output_bytes   : exact bytes copied to out_ptr (always == out_len on 0).
 *
 * Status is reported strictly via syscall errno (0 on success; -EINVAL,
 * -ENOENT, -ESHUTDOWN, -EFAULT, -ENOMEM, -EIO, -ENOTTY).
 */
struct ane_h18_res_call_io {
	__u32 version;
	__u32 flags;
	__u64 handle;
	__u32 in_surface_id;
	__u32 out_surface_id;
	__u32 in_len;
	__u32 out_len;
	__u64 in_ptr;
	__u64 out_ptr;
	__u64 latency_ns;
	__u64 digest;
	__u32 output_bytes;
	__u32 reserved;
};

#define ANE_H18_IOC_CALL_IO	_IOWR(ANE_H18_RES_IOC_MAGIC, 1, struct ane_h18_res_call_io)

/*
 * The same requests are reachable on the /dev/accel/accelN node the module
 * registers under CONFIG_DRM_ACCEL while a keep_alive session is live: DRM
 * driver-private ioctls 0 and 1 carry struct ane_h18_res_call_io and struct
 * ane_h18_res_call_multi_io (ioctl base 'd', command numbers
 * DRM_COMMAND_BASE + 0 and + 1), and ioctls 2..4 below carry retain/call/free.
 * Field semantics are identical; only the ioctl number space differs.
 */

/*
 * ANE_H18_IOC_CALL_MULTI_IO: execute one retained resident program with
 * 1..ANE_H18_RES_MAX_USER_IO explicit writable input surfaces and
 * 1..ANE_H18_RES_MAX_USER_IO explicit output surfaces on the resident fd.
 *
 * Pre-loaded read-only input surfaces (ANEP dir == 0 with nonzero data) stay
 * untouched across calls; scratch surfaces (dir == 2) are zeroed before call.
 * Unused entries in inputs[in_count..] and outputs[out_count..] must be zero.
 * digest is FNV-1a 64-bit over all u32 words of outputs[0].surface_id
 * (0 when ANE_H18_RES_CALL_F_NODIGEST is set). flags takes 0 or
 * ANE_H18_RES_CALL_F_NODIGEST.
 */
#define ANE_H18_RES_MAX_USER_IO	8U

/*
 * call_io / call_multi_io flags. ANE_H18_RES_CALL_F_NODIGEST skips the
 * FNV-1a pass over the output surface: the hash walks every u32 word of
 * the surface through a serial dependent multiply, which costs on the
 * order of a hundred microseconds on a half-megabyte surface - more than
 * the marshal copies it rides with. digest returns 0 and callers that
 * compare output bytes themselves lose nothing; anyone reading digest as
 * a correctness signal keeps flags = 0.
 */
#define ANE_H18_RES_CALL_F_NODIGEST	0x1U

struct ane_h18_res_buf_desc {
	__u32 surface_id;
	__u32 len;
	__u64 ptr;
};

struct ane_h18_res_call_multi_io {
	__u32 version;
	__u32 flags;
	__u64 handle;
	__u32 in_count;
	__u32 out_count;
	struct ane_h18_res_buf_desc inputs[ANE_H18_RES_MAX_USER_IO];
	struct ane_h18_res_buf_desc outputs[ANE_H18_RES_MAX_USER_IO];
	__u64 latency_ns;
	__u64 digest;
	__u32 reserved;
	__u32 pad;
};

#define ANE_H18_IOC_CALL_MULTI_IO	_IOWR(ANE_H18_RES_IOC_MAGIC, 2, struct ane_h18_res_call_multi_io)

/*
 * Accel-node management ioctls (DRM driver-private ioctls 2..4 on
 * /dev/accel/accelN). They carry the same work as the "retain <name>
 * iova_bufs iova_text text_const iova_kern kern_slot", "call <handle>" and
 * "free <handle>" ASCII commands on the debugfs fd, so an accel session is
 * self-sufficient. version must equal ANE_H18_RES_ABI_VERSION (1); flags and
 * reserved must be 0.
 */

/* name is the firmware basename as in "retain"; kern_slot is 0 or 1. */
struct ane_h18_res_retain_req {
	__u32 version;
	__u32 flags;
	__u64 iova_bufs;
	__u64 iova_text;
	__u64 iova_kern;
	__u64 handle;		/* out: 64-bit resident handle */
	__u32 text_const;
	__u32 kern_slot;
	char name[64];
	__u64 reserved[2];
};

/* IOCTL 3: latency_ns and digest are CALL_ONE outputs only. */
struct ane_h18_res_one_req {
	__u32 version;
	__u32 flags;
	__u64 handle;
	__u64 latency_ns;
	__u64 digest;
	__u64 reserved;
};

/*
 * IOCTL 5: retain an ANEP program directly from a userspace memory buffer
 * without staging a file under /lib/firmware. The program's task descriptors
 * choose engine DMA addresses, so the caller needs CAP_SYS_ADMIN (-EPERM
 * otherwise), the same trust as the root-owned firmware path of IOCTL 2.
 */
#define ANE_H18_RES_MAX_PROG_BLOB	(64U * 1024U * 1024U)

struct ane_h18_res_retain_mem_req {
	__u32 version;
	__u32 flags;
	__u64 iova_bufs;
	__u64 iova_text;
	__u64 iova_kern;
	__u64 handle;		/* out: 64-bit resident handle */
	__u32 text_const;
	__u32 kern_slot;
	__u64 prog_ptr;		/* in: userspace pointer to ANEP blob */
	__u64 prog_size;	/* in: ANEP blob byte length */
	__u64 reserved[2];
};

/*
 * IOCTL 6: execute up to ANE_H18_RES_CALLM_MAX retained resident programs
 * in one front-loaded batch - one PROCEDURE_CALL element per handle
 * submitted back to back, then a single finish drain. Same semantics as
 * the debugfs "callm" handle-list verb: programs run with each slot's
 * device-bound surfaces, a mid-burst submit refusal submits only the
 * prefix and reports done < n, and digest is the xor of the per-program
 * FNV-1a output-surface hashes. done counts the programs submitted and
 * finished; handles[done..n) never queued.
 */
#define ANE_H18_RES_CALLM_MAX	16U

struct ane_h18_res_callm_io {
	__u32 version;
	__u32 flags;
	__u32 n;		/* in: 1..ANE_H18_RES_CALLM_MAX */
	__u32 reserved0;
	__u64 handles[ANE_H18_RES_CALLM_MAX];
	__u64 latency_ns;	/* out: submit-to-last-drain ns */
	__u64 digest;		/* out: xor digest over all submitted outputs */
	__u32 done;		/* out: finishes matched (<= n) */
	__u32 reserved1;
};

#define DRM_ANE_H18_ACCEL_CALL_IO	0x00
#define DRM_ANE_H18_ACCEL_CALL_MULTI_IO	0x01
#define DRM_ANE_H18_ACCEL_RETAIN	0x02
#define DRM_ANE_H18_ACCEL_CALL_ONE	0x03
#define DRM_ANE_H18_ACCEL_FREE		0x04
#define DRM_ANE_H18_ACCEL_RETAIN_MEM	0x05
#define DRM_ANE_H18_ACCEL_CALLM		0x06

#define DRM_IOCTL_ANE_H18_ACCEL_CALL_IO \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_CALL_IO, struct ane_h18_res_call_io)
#define DRM_IOCTL_ANE_H18_ACCEL_CALL_MULTI_IO \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_CALL_MULTI_IO, struct ane_h18_res_call_multi_io)
#define DRM_IOCTL_ANE_H18_ACCEL_RETAIN \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_RETAIN, struct ane_h18_res_retain_req)
#define DRM_IOCTL_ANE_H18_ACCEL_CALL_ONE \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_CALL_ONE, struct ane_h18_res_one_req)
#define DRM_IOCTL_ANE_H18_ACCEL_FREE \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_FREE, struct ane_h18_res_one_req)
#define DRM_IOCTL_ANE_H18_ACCEL_RETAIN_MEM \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_RETAIN_MEM, struct ane_h18_res_retain_mem_req)
#define DRM_IOCTL_ANE_H18_ACCEL_CALLM \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_ANE_H18_ACCEL_CALLM, struct ane_h18_res_callm_io)

#endif /* _ANE_H18_RES_UAPI_H */
