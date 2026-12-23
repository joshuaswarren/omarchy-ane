// SPDX-License-Identifier: GPL-2.0-only OR MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#ifndef __ANE_H__
#define __ANE_H__

#include <linux/atomic.h>
#include <linux/list.h>
#include <linux/mutex.h>
#include <linux/pm_qos.h>
#include <linux/sysfs.h>
#include <linux/workqueue.h>

#include <drm/drm_device.h>
#include <drm/drm_mm.h>

#include "ane_stats.h"

/* Quoted so this tree's copy wins over any stray one in the kernel
 * headers; the kernel include path is searched before ccflags. */
#include "uapi/drm/ane_accel.h"

struct device_node;

struct ane_device {
	struct drm_device drm;
	struct device *dev;

	struct device **pd_dev;
	struct device_link **pd_link;
	int pd_count;

	void __iomem *engine;

	/* The ane SET block (m1n1 ANE.ps_map): pmgr power-state words for
	 * this engine, mapped at probe on every SoC. Read-only, always:
	 * pmgr reads give recovery its ACTUAL evidence, while direct SET
	 * writes are firmware-locked and external-abort the SoC (T6001
	 * netconsole-named 2026-09-16; T8103 same mechanism). */
	phys_addr_t ps_base;
	void __iomem *ps;

	struct drm_mm mm;
	struct iommu_domain *domain;
	unsigned long shift;
	struct ane_dart {
		void __iomem *regs;
		int irq;
		u32 sid;
		bool masked;
	} darts[3];
	int dart_count;

	int irq;
	struct mutex iommu_lock;
	struct mutex engine_lock;

	/*
	 * Latest event-count overflow (line << 31 | count) and last event INFO
	 * word popped. Written under engine_lock by ane_tm_collect_events and
	 * read by the wedge report, so each engine reports its own.
	 */
	u32 last_overflow;
	u32 last_info;
	struct list_head bo_list;

	/*
	 * Wedge-preserved BO ranges, tied to their still-inserted drm_mm
	 * nodes (see ane_reclaim_preserved). Registered under engine_lock.
	 */
	struct list_head preserved_list;

	/*
	 * ANE address-space accounting, mirroring the drm_mm range:
	 * space_held_bytes tracks live mappings (inserted in
	 * ane_iommu_map_pages, released in ane_iommu_unmap_pages);
	 * space_preserved_bytes tracks wedge-preserved nodes
	 * (ane_preserve_bo moves bytes between the two, ane_reclaim_preserved
	 * releases them). Readers take no lock (sysfs), hence atomic64.
	 * space_total_bytes is the drm_mm range size, fixed at init.
	 */
	atomic64_t space_held_bytes;
	atomic64_t space_preserved_bytes;
	u64 space_total_bytes;

	bool removed;

	/*
	 * Set under engine_lock once a task manager timeout leaves the queue
	 * state unknown and DMA possibly still active. A wedged engine refuses
	 * new work while recovery (ane_tm_recover) power-cycles it; the
	 * preserve-until-reboot behaviour applies only when that reset fails.
	 */
	atomic_t wedged;
	bool scratch_retained;

	/*
	 * Set under engine_lock for the duration of a recovery power cycle,
	 * so runtime suspend may gate an engine that the reset itself is
	 * quiescing.
	 */
	bool recovering;

	/*
	 * Full power-off recovery (ane_tm_recover). The partition cycle
	 * gates only the ANE's own set domains: their parents and the root
	 * ane_sys domain stay up, because ane_sys also powers the DARTs and
	 * the DARTs are runtime-PM suppliers of the still-active ANE. The
	 * task-manager file survives that cycle with the dead task's error
	 * latched (TM_STATUS 0, Grandpa T8103 2026-11-02; TQ_EN 0x3000 on
	 * T6001 2026-09-16). It clears only when the whole hierarchy powers
	 * off, which is what every autosuspend does.
	 *
	 * quiesced: set under engine_lock once a recovery cycle has gated
	 * the engine after the wedge, so in-flight DMA is stopped. Only
	 * then may runtime suspend gate a wedged engine.
	 * por_pending: set by that runtime suspend; the next recovery
	 * call, made with the device resumed and re-armed, checks the
	 * task manager instead of cycling the partitions again.
	 */
	bool quiesced;
	bool por_pending;

	/*
	 * Unattended stage-2 recovery: ane_tm_recover only runs where a
	 * client calls in, so a quiesced wedge with no callers would keep
	 * its preserved mappings' IOVA and pages pinned for the module
	 * lifetime. This work retries after the autosuspend window has had
	 * room to power the engine fully off, and re-queues while that
	 * power-off has not happened yet (por_pending still clear), bounded
	 * by recover_tries so a suspend that never completes cannot spin it.
	 */
	struct delayed_work recover_work;
	unsigned int recover_tries;

	/*
	 * TM_STATUS sampled right after the first tm_enable at probe: the
	 * engine's fresh, idle-state signature. Recovery accepts a reset
	 * whose post-cycle status matches it, since the register reset
	 * value is not documented.
	 */
	u32 tm_status_fresh;
	bool tm_status_known;

	/*
	 * SoC descriptor fact: the set0/base islands hold the tm/tq
	 * register file in retention through any genpd power cycle
	 * (T6001 bisect evidence 2026-09-16: TQ_EN still reads 0x3000
	 * after a 2 s gate), so recovery must drain retained task-manager
	 * state itself instead of expecting a power-on reset to clear it.
	 * False on T8103. It was believed to get a full POR of the file from
	 * the cycle; Grandpa 2026-11-02 showed it does not (see quiesced).
	 */
	bool tm_retention;

	/*
	 * Engine-busy CPU cluster boost (ane_boost.c): min-frequency QoS on
	 * every cpufreq policy while a submit runs and until boost_idle_ms
	 * after the last one completes: on T8103 bandwidth-bound programs
	 * run ~2x slower while schedutil parks the idle clusters low.
	 */
	struct ane_boost {
		struct mutex lock;
		struct delayed_work off;
		struct freq_qos_request *legs;
		int nlegs;
		int held;
		unsigned long last_end;
		bool busy;
		bool on;
	} boost;

	/*
	 * ANE clock level (ane_dvfs.c): pmgr DVFS block and PMP PTD window, mapped only when
	 * the DT names them (reg-names "dvfs" and "ptd"); NULL otherwise.
	 */
	struct ane_dvfs {
		void __iomem *dvfs;
		void __iomem *ptd;
		bool active;
		unsigned int level;
		unsigned int ack_timeouts;
		unsigned int ps_req_id;
		u32 level_reg;
		const char *state;
		/* The locked writer of the PS-REQ word, when pmp-report exports apple_pmp_report_set_request (symbol_get at init); NULL otherwise. */
		const struct device_node *report_np;
		int (*set_request)(const struct device_node *report_np, unsigned int id, bool enable, bool no_ack);
	} dvfs;

	/*
	 * The TQ base-address words this driver last wrote (ane_tm.c, tq_bar_cache): with the cache on, a word is
	 * written again only when the next job needs another value. valid is cleared wherever the queue file may
	 * have changed behind the driver. Written under engine_lock; the tq_bar file reads the counts without it.
	 */
	struct ane_tq_bar {
		u32 val[ANE_TILE_COUNT];
		int qid;
		bool valid;
		u64 written;
		u64 skipped;
		u64 skipped_nonzero;
		u64 verified;
		u64 verified_nonzero;
		u64 mismatch;
	} tq_bar;

	/*
	 * ane_stats producer (out-of-tree coreglass producer contract).
	 * Counters and ring are preallocated at probe and read-only over
	 * sysfs/debugfs. The `stats` module parameter governs creation
	 * and the hot-path branch; see ane_stats.h for the union-rule
	 * contract. tmst is the raw TM timestamp ane_tm.c reads today
	 * (unknown unit: file header labels it as a raw tick).
	 */
	struct ane_stats_counters stats_ctrs;
	struct ane_stats_ring stats_ring;
	struct ane_stats_ring_entry *stats_slots;
	uint32_t stats_ring_n;
	struct dentry *stats_debugfs;
};

struct ane_request {
	int qid;
	u32 nid;
	u32 td_size;
	u32 td_count;
	u32 btsp_iova;
	u32 bar[ANE_TILE_COUNT];
};

/*
 * Reclaim wedge-preserved BO ranges (unmap, release nodes and pages).
 * Only legal once DMA is provably quiescent: after a successful
 * recovery power cycle, or at driver remove. Callers hold engine_lock.
 */
void ane_reclaim_preserved(struct ane_device *ane);

int ane_boost_init(struct ane_device *ane);
void ane_boost_exit(struct ane_device *ane);
void ane_boost_begin(struct ane_device *ane);
void ane_boost_end(struct ane_device *ane);

int ane_dvfs_init(struct ane_device *ane);
void ane_dvfs_exit(struct ane_device *ane);
void ane_dvfs_up(struct ane_device *ane);
void ane_dvfs_down(struct ane_device *ane);

#define ANE_DART_MAX 3
#define ANE_DART_SCRATCH_MAX 16

struct ane_dart_scratch {
	u64 iova;
	struct page *page;
	struct drm_mm_node *node;
};

int ane_dart_init(struct ane_device *ane);
void ane_dart_mask(struct ane_device *ane);
void ane_dart_unmask(struct ane_device *ane);
bool ane_dart_faulted(struct ane_device *ane, u64 *iova, u32 *status);
int ane_dart_drain_fault(struct ane_device *ane, u64 fault_iova,
			 struct ane_dart_scratch *scratch, int *pages);
void ane_dart_release_scratch(struct ane_device *ane,
			      struct ane_dart_scratch *scratch, int pages);

#endif /* __ANE_H__ */
