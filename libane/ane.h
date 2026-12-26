// SPDX-License-Identifier: MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#ifndef __ANE_H__
#define __ANE_H__

#if defined(__cplusplus)
extern "C" {
#endif

/*
// Asahi Neural Engine (ANE) Userspace Library
//
// USAGE:

	Simply drop "ane.h" with libane.a (generated from ane.c).

	#include "ane.h" // only requires <stdint.h>

	int main(void)
	{
		struct ane_nn *nn = ane_init("model.anec"); // init network from anec format
		if (!nn) {
			printf("failed to load model\n");
			return -1;
		}

		void *input0 = malloc(ane_src_size(nn, 0)); // get size of 0th index input
		ane_send(nn, input0, 0); // send 0th index input to device
		ane_send(nn, input1, 1); // send 1st index input to device

		if (ane_exec(nn) < 0) { // call exec after sending all inputs
			printf("execution failed\n");
		}

		ane_read(nn, output0, 0); // receive 0th index output from device

		ane_free(nn); // inverse of ane_init()
		return 0;
	}

	Compiles with gcc or g++:

	gcc -I/usr/include/libane main.c /usr/lib/libane.a  # or -lane

*/

#include <stdint.h>

#define TILE_COUNT 0x20

struct anec {
	const uint64_t size;
	const uint32_t td_size;
	const uint32_t td_count;
	const uint64_t tsk_size;
	const uint64_t krn_size;
	const uint32_t src_count;
	const uint32_t dst_count;
	const uint32_t tiles[TILE_COUNT];
	/* The ANEC header nchw[] fields are zero in every Parakeet
	 * island ANEC the encoder emits -- the H14 compiler oracle
	 * tables under research/oracles/h14/ record them per-island
	 * instead. The host-side check tool needs the proven surface
	 * layout, so the header still loads zero and the host
	 * populates this field via ane_set_oracle_nchw() before
	 * running --check. Not const so the helper can write it. */
	uint64_t nchw[TILE_COUNT][6];
} __attribute__((__packed__, aligned(1)));

struct ane_bo {
	void *map; /* mmap-ed CPU virtual address */
	uint64_t size; /* size of mmap region */
	uint32_t handle; /* drm gem handle */
	uint64_t offset; /* drm gem fake offset for mmap */
};

/* Which tile channel carries each input and each output role. The ANEC header
 * never states it; ane_bind.h reads it out of the task stream. */
struct ane_bind {
	uint8_t src[TILE_COUNT];
	uint8_t dst[TILE_COUNT];
};

struct ane_nn {
	int fd; /* file descriptor to accel node (index dev_id) */
	int fd_shared; /* 1 = fd lent by the caller (__ane_init_on /
			* ane_m2_init_ports_on): freed by the caller, not
			* here. Programs on one fd share a GEM handle
			* namespace, which is what lets ane_exec_map borrow
			* one program's BO into another's submit. */
	void *data; /* anec content loaded from path */
	struct anec anec; /* anec header loaded from path */
	struct ane_bo chans[TILE_COUNT]; /* mmap-ed tile channels */
	struct ane_bo btsp_chan; /* mmap-ed bootstrap channel */
	struct ane_bind bind; /* role-to-channel map, per the task stream */
	uint32_t tile_shift; /* log2 of the tile-count unit (see __ane_init_shift);
			      * H13 island containers use 0xE (0x4000-B units),
			      * whole-program containers from the hwxv2
			      * converter use 0x9 (512-B units). */
	void *m2; /* ABI-2 (T6021) backend state; NULL on ABI 1/3. */
	void *v3; /* ABI-3 (in-tree H15/H16/H17) backend state; NULL on ABI 1/2. */
	void *h18; /* ABI-0 (ane_h18 resident-call, T8152) backend state; NULL
		    * on ABI 1/2/3. Its __ane_* index-path ops adapt the
		    * resident ioctls: positions map to the ANEP io table's
		    * dir==0 (src) and dir==1 (dst) records in order. */
	/* ABI 1: BO handles of linked peer programs, named in the tile slots
	 * this program does not use on every submit (ane_resident_link). */
	uint32_t resident[TILE_COUNT];
	uint32_t nresident;
};

/* #define LIBANE_CONFIG_NO_ERR */
/* #define LIBANE_CONFIG_NO_INDEX_CHECK */
/* #define LIBANE_CONFIG_NO_STATIC_ASSERT */
/* #define LIBANE_CONFIG_STRICT_BIND */ /* refuse a positional channel map */

#ifndef LIBANE_CONFIG_NO_STATIC_ASSERT
#ifdef __cplusplus
#ifndef _Static_assert
#define _Static_assert static_assert
#endif /* _Static_assert */
#endif /* __cplusplus */
#define LIBANE_STATIC_ASSERT(test_for_true) \
	_Static_assert((test_for_true), "(" #test_for_true ") failed")
#else
#define LIBANE_STATIC_ASSERT(test_for_true) \
	do {                                \
	} while (0)
#endif /* LIBANE_CONFIG_NO_STATIC_ASSERT */

struct ane_nn *__ane_init(const char *path, int dev_id);
struct ane_nn *__ane_init_on(const char *path, int fd);
#define ane_init(path) (__ane_init(path, 0))

/*
 * The T6021-family chip table: one row per chip dev_id this libane
 * enumerates, with the (DRM version major, GET_CAPS chip_family) the node
 * must report. T8122 is the base M3 (ABI 3, family 15); T6041 (M4 Max)
 * and T8132 (M4, MacBook Air 13-inch, measured 2026-12-12) are H16
 * (ABI 3, family 16); T6050 (M5 Max, measured 2026-11-22) and T8142 (M5)
 * are H17 (ABI 3, family 17); T8140 (A18 Pro, MacBook Neo, measured
 * 2026-12-12) is H17 too; T8112 (M2, MacBook Air 15, measured
 * 2026-12-12) is H14 — its aurora node reports ABI 2 and answers
 * GET_CAPS with chip_family 14; T6000 (M1 Pro) and T8103 (13-inch M1)
 * are H13 — their aurora nodes report ABI 1 and answer GET_CAPS with
 * chip_family 13 (measured 2026-12-12).
 */
#define ANE_DEV_ID_T6000 0x6000
#define ANE_DEV_ID_T8103 0x8103
#define ANE_DEV_ID_T8112 0x8112
#define ANE_DEV_ID_T6021 0x6021
#define ANE_DEV_ID_T6041 0x6041
#define ANE_DEV_ID_T8132 0x8132
#define ANE_DEV_ID_T8122 0x8122
#define ANE_DEV_ID_T6050 0x6050
#define ANE_DEV_ID_T8142 0x8142
#define ANE_DEV_ID_T8140 0x8140

struct ane_dev_info {
	int abi_major;        /* DRM_IOCTL_VERSION major of the open node */
	uint32_t chip_family; /* GET_CAPS chip_family; 0 when the node does not answer GET_CAPS */
	int fd;               /* open accel node; the caller owns and closes it */
};

/* Enumerate by accelerator index (0..MAX_ANE_DEVICES-1). 0 fills info. */
int ane_device_info(int dev_id, struct ane_dev_info *info);

/* Enumerate a chip from the table: walk the accel nodes and return the one
 * whose version major and GET_CAPS family match the chip's row. -ENODEV
 * when no node matches. */
int ane_device_info_by_chip(uint32_t chip, struct ane_dev_info *info);

void __ane_free(struct ane_nn *nn);
#define ane_free(nn) (__ane_free(nn))

int ane_exec(struct ane_nn *nn);
/* Synchronous exec using caller-owned host staging buffers on ABI 3
 * (H15-H17 copy submit) and H18 resident CALL_MULTI_IO. Arrays contain one
 * buffer per source/destination in __ane_send/__ane_read order and each
 * buffer spans its full surface. They must stay live until return.
 * One caller may stage the next request in disjoint buffers while this
 * thread runs the current request; do not concurrently execute on nn.
 * This does not change the default mmap/in-place or send/read modes.
 * Returns -EOPNOTSUPP for backends/packs without bidirectional staged IO. */
int ane_exec_staged(struct ane_nn *nn, void *const *inputs,
		    void *const *outputs);
/* A borrow pair for ane_exec_map: redirect the program's port at
 * direction `dir` (0 = input, 1 = output), dir-position `pos`, to a
 * foreign BO handle (taken through ane_io_handle or ane_bo_create).
 * Every ABI binds buffer handles per call, so the port reads or
 * writes whatever that BO last held -- a producer's output tile or a
 * shared input tile on dir 0, a private spill buffer on dir 1 -- with
 * no host copy on the edge and no change to either loaded program. */
struct ane_borrow {
	uint32_t dir;
	uint32_t pos;
	uint32_t bo_handle;
};
int ane_io_handle(struct ane_nn *nn, uint32_t dir, uint32_t pos,
		  uint32_t *handle);
int ane_exec_map(struct ane_nn *nn, const struct ane_borrow *borrows,
		 uint32_t nborrows);

/* Export the BO bound to (dir, pos) through DRM PRIME. Returns an owned
 * CLOEXEC DMA-BUF fd or negative errno. Requires logical-port handles and
 * kernel PRIME export. Finish producer writes before a GPU imports the BO. */
int ane_io_export_fd(struct ane_nn *nn, uint32_t dir, uint32_t pos);

/* A bare BO in nn's GEM handle namespace, no CPU mapping: for exec_map
 * borrows only -- a buffer the device reads/writes but the host never
 * touches. The caller owns the handle; destroy frees it. */
int ane_bo_create(struct ane_nn *nn, uint64_t size, uint32_t *handle);
void ane_bo_destroy(struct ane_nn *nn, uint32_t handle);
int ane_exec_sync(struct ane_nn *nn, uint32_t flags, int in_fence_fd,
		  int *out_fence_fd);
/* Zero-copy access to the device-mapped DMA channel for one io index.
 * dir 0 = input (src bind), 1 = output (dst bind). On success *out_ptr
 * is the mapped surface and *out_bytes its size; write inputs through
 * *out_ptr and read outputs from it without the __ane_send/__ane_read
 * host copies. The pointer stays valid for the nn's lifetime. Returns
 * 0, -EINVAL on a bad dir/index, or -EOPNOTSUPP on backends that do
 * not expose mapped surfaces. */
int ane_chan_map(struct ane_nn *nn, int dir, uint32_t idx, void **out_ptr,
		 uint64_t *out_bytes);
/* ABI 1 (M1 family, in-tree driver): keep a peer program's buffers in the
 * DART across this program's jobs. The driver puts into the DART only the
 * buffers a job names and takes every other buffer out, so a loop that
 * alternates between programs remaps the whole buffer set on every call
 * (about 55 us for a small program, 85 us for a 200 us one, on a 13-inch M1
 * -- the same loop repeating one program pays 8 us). A linked submit also
 * names the peer's buffers, in tile slots this program's descriptors do not
 * use, so the DART set stays put while the loop runs. Results are bit for
 * bit the same; the job can then also reach the peer's buffers, which the
 * process owns anyway (same fd).
 *
 * Link in both directions (or use ane_resident_group). Returns 0, -EINVAL
 * (self, or a peer on another fd: handles are per file), -EOPNOTSUPP (not
 * ABI 1) or -ENOSPC when the peer's buffers do not fit the free slots (links
 * made earlier stay). Free a peer only after ane_resident_clear on every
 * program that links it: a freed peer leaves a stale handle, the driver
 * refuses the job with -EINVAL, and libane does not retry (the driver cannot
 * say whether an -EINVAL came before the engine started, and a job must never
 * run twice). A handle the job already names, such as an exec_map borrow of a
 * peer's output, is not named a second time. */
int ane_resident_link(struct ane_nn *nn, const struct ane_nn *peer);
void ane_resident_clear(struct ane_nn *nn);
/* Link every ordered pair of nns[0..n). 0 when all fit, -ENOSPC when some
 * did not (the ones that did stay linked), else the first hard error. */
int ane_resident_group(struct ane_nn *const *nns, uint32_t n);
int ane_exec_batch(struct ane_nn *nn, uint32_t batch);
/* n independent calls in one driver round trip (t6021 EXEC_LIST, or
 * SUBMIT_BATCH on the M1 ABI-1 surface). Every nn must be opened on
 * the same fd; borrows[k]/nborrows[k] are element k's handle
 * overrides (either array may be NULL). Returns 0, -ENOTTY or -EINVAL
 * when the driver lacks the ioctl, -EOPNOTSUPP for elements of a
 * backend without a list path, or a negative errno. */
int ane_exec_list(struct ane_nn **nns,
		  const struct ane_borrow *const *borrows,
		  const uint32_t *nborrows, uint32_t n);
int ane_exec_loop(struct ane_nn *nn, uint32_t iterations,
		  uint32_t state_src_idx, uint32_t state_dst_idx);
uint64_t ane_kernel_capacity(struct ane_nn *nn);
int ane_bind_kernel(struct ane_nn *nn, const void *from, uint64_t size);

#define to_anec(nn)	  (&nn->anec)
#define ane_src_count(nn) (to_anec(nn)->src_count)
#define ane_dst_count(nn) (to_anec(nn)->dst_count)

#define _LIBANE_SF(func, nn, idx, ...)                  \
	({                                              \
		LIBANE_STATIC_ASSERT(idx < TILE_COUNT); \
		func(nn, ##__VA_ARGS__, idx);           \
	})

uint64_t __ane_src_size(struct ane_nn *nn, const uint32_t idx);
uint64_t __ane_dst_size(struct ane_nn *nn, const uint32_t idx);
#define ane_src_size(nn, idx) _LIBANE_SF(__ane_src_size, nn, idx)
#define ane_dst_size(nn, idx) _LIBANE_SF(__ane_dst_size, nn, idx)

void __ane_send(struct ane_nn *nn, void *from, const uint32_t idx);
void __ane_read(struct ane_nn *nn, void *to, const uint32_t idx);
#define ane_send(nn, from, idx) _LIBANE_SF(__ane_send, nn, idx, from)
#define ane_read(nn, to, idx)	_LIBANE_SF(__ane_read, nn, idx, to)

/* Load an anec with an explicit tile-count unit. tile_shift is log2 of the
 * byte unit the ANEC header's tiles[] counts are denominated in; pass 0xE for
 * H13 island containers, 0x9 for whole-program containers from the hwxv2
 * converter. Out-of-range shifts are refused. */
struct ane_nn *__ane_init_shift(const char *path, int dev_id,
				uint32_t tile_shift);
int __ane_tile_send(struct ane_nn *nn, void *from, const uint32_t idx);
int __ane_tile_read(struct ane_nn *nn, void *to, const uint32_t idx);
#define ane_tile_send(nn, from, idx) _LIBANE_SF(__ane_tile_send, nn, idx, from)
#define ane_tile_read(nn, to, idx)   _LIBANE_SF(__ane_tile_read, nn, idx, to)

void ane_tile(void *data, void *tile, const uint64_t N, const uint64_t C,
	      const uint64_t H, const uint64_t W, const uint64_t P,
	      const uint64_t R);
/* Populate the nchw shadow for one channel. Used by --check OP in
 * ane-run.c to attach the proven oracle layout to an island ANEC
 * whose encoder wrote zero in the header's nchw fields. */
void ane_set_oracle_nchw(struct ane_nn *nn, uint32_t ch,
			 const uint64_t nchw[6]);
void ane_untile(void *data, void *tile, const uint64_t N, const uint64_t C,
		const uint64_t H, const uint64_t W, const uint64_t P,
		const uint64_t R);

/* Cross-instance surface sharing (GEM dmabuf): export a channel's backing
 * buffer as a dmabuf fd (caller closes it), and replace a channel's GEM
 * handle with one imported from a dmabuf fd so a second ane_nn can read or
 * write the same memory with no copy. Replacing an INPUT channel turns a
 * second instance into a zero-copy consumer of the first instance's output;
 * restoring the saved handle returns to private operation. */
int ane_chan_export_fd(struct ane_nn *nn, int bdx);
int ane_chan_import_fd(struct ane_nn *nn, int bdx, int dmabuf_fd);
#if defined(__cplusplus)
}
#endif

#endif /* __ANE_H__ */
