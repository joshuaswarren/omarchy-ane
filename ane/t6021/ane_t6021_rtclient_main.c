// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * ane_t6021_rtclient.c — T6021 (H14 / M2) installed ANE driver.
 *
 * One module, two surfaces:
 *   - boot/transport: fenced Linux-context firmware start (fw_start=1
 *     default — the proven add-path config), shared boot/fwload
 *     contract units, then the legacy 13.5 ChMan transport for the
 *     three load-time commands (LOAD_PROGRAM 0x200, CREATE_PROCESS
 *     0x202, PROCEDURE_CALL 0x204) driven through the ioctls in this
 *     file;
 *   - DRM accel: BO_INIT/BO_FREE plus PROG_LOAD/PROC_CREATE/EXEC per
 *     ane/src/uapi/drm/ane_accel.h (ABI 2). Sections ride BOs the
 *     user supplies; one global mutex serializes every firmware
 *     command; completion = the legacy exchange's reply PLUS the
 *     firmware's finish event on the IO_T2H ring. EXEC also returns the
 *     fw's target-to-host slots (the sequencer's per-step drain).
 *
 * Compiled defaults are the load-run.sh parameter list — a bare
 * `insmod ane_t6021.ko` is the proven add-path configuration on
 * boot 3ab812a3 (fw_load=1 fw_start=1 fw_start_dapf=0 legacy_only=1
 * legacy_query=1 scratch3_ack=1 poll_rx=1 ...) — except hello_wait_ms,
 * 1000 in that list and 0 here (see its definition).
 * Remaining parameters are overridable from sysfs for bisection only.
 *
 * Division of labor (receipts/2026-09-22-t6021-rtkit-port):
 *  - CPU start: kernel-context start is the proven-safe route on this
 *    box — m1n1 RTBuddy path is dormant (W5/W6 MGMT session wall) and
 *    the 13.5 (22G74) selene image brings up the legacy ChMan
 *    transport after DONE without RTKit. Boot is fenced in
 *    ane_t6021_boot.c (entry fold, RVBAR skip-or-fold, scratch,
 *    RUN, poll A/B, publish/wake) and audited in
 *    tools/h14_boot_regression.c.
 *  - genpd/pmgr: Runtime PM + the DT power-domains binding owns the
 *    raise; probe verifies ACTUAL on ane_cpu (pmgr window) before
 *    the first engine read (G1 gate). The pre-CPU engine table block
 *    is intentionally NOT written (preboot_table_mode = 2 = SKIP, the
 *    2026-09-20-era live-fault discriminator). macOS-form mpm_off is
 *    skipped: with fw_start_mpm_off=0 (the proven config) the
 *    boot-raised ane_sys_mpm stays on; the boot writes do not depend
 *    on it.
 *  - mailbox: ane_rtclient_validate_chman sees the 'IPC ' surface the
 *    fw published during boot; the three load-time commands travel
 *    the IO ring (channel 1) over ane_rtclient_legacy_exchange. Each
 *    command advances the cursor on the next 64-byte slot — resending
 *    to slot 0 wedges the ring (sequencer rule).
 *  - non-posted MMIO (DT "nonposted-mmio" -> IORESOURCE_MEM_NONPOSTED)
 *    is mandatory throughout the ANE aperture; posted writel froze the
 *    box.
 *  - Firmware alias: the staged copy (own memory, default) or, with the
 *    lab option fw_alias_reserved=1, the iBoot-reserved SEG0/SEGi phys
 *    is aliased at the latched RVBAR entry; the subsequent kernel writes
 *    into the entry region translate through dart-ane0 instead of
 *    faulting.
 */

#include <linux/atomic.h>
#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/firmware.h>
#include <linux/io.h>
#include <linux/iopoll.h>
#include <linux/iommu.h>
#include <linux/jiffies.h>
#include <linux/kref.h>
#include <linux/ktime.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/overflow.h>
#include <linux/platform_device.h>
#include <linux/pm_domain.h>
#include <linux/seq_file.h>
#include <linux/pm_runtime.h>
#include <linux/reset.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/soc/apple/rtkit.h>
#include <linux/types.h>
#include <linux/uaccess.h>
#include <linux/unaligned.h>
#include <linux/util_macros.h>
#include <linux/vmalloc.h>
#include <linux/workqueue.h>

#include <drm/drm_accel.h>
#include <drm/drm_device.h>
#include <drm/drm_drv.h>
#include <drm/drm_file.h>
#include <drm/drm_gem.h>
#include <drm/drm_ioctl.h>
#include <drm/drm_mm.h>
#include <crypto/sha2.h>

#include "ane_t6021.h"
#include "ane_pwgate.h"
#include "ane_t6021_boot.h"
#include "ane_t6021_legtab.h"
#include "ane_t6021_mring.h"
#include "ane_t6021_pool.h"
#include "ane_t6021_progtab.h"

#include "uapi/drm/ane_accel.h" /* quoted so the in-tree UAPI wins */

/* Doorbell (IPI) block, engine + 0x1844000: set +0, pending +0x8000,
 * ack +0xc000 (the vendor driver's aneInterruptHandler reads +0x184c000 and writes
 * +0x1850000 with no SoC branch, receipts/2026-10-01-t8112-ane). */
#define ANE_IPI_OFF			0x1844000

/* CPU_STATUS bits (m1n1 ASCRegs shape) */
#define ANE_ASC_CPU_STATUS_RUNNING	BIT(0)
#define ANE_ASC_CPU_STATUS_STOPPED	BIT(1)

static bool pwgate_open;
module_param(pwgate_open, bool, 0444);
MODULE_PARM_DESC(pwgate_open,
		 "T8112 only: when PWGATE reads exactly 0x30000000, write 0 to it once and wait up to 100 ms for bits 29:28 to clear, as the vendor driver does; otherwise refuse (default 0: never write)");

static bool stop_after_pwgate;
module_param(stop_after_pwgate, bool, 0444);
MODULE_PARM_DESC(stop_after_pwgate,
		 "T8112 only (requires pwgate_open=1): after PWGATE opens and read-only CPU_STATUS/RVBAR reads complete, power down and return -ENODEV without staging firmware, starting the ASC, or attaching RTKit (default 0)");

/* Boot-time module parameters — defaults are the proven add-path
 * parameter list (boot 3ab812a3 / load-run.sh), except fw_alias_reserved,
 * which defaults to own memory (receipts/2026-10-01-t602x-independent,
 * "Boot B"). fw_load, fw_extra_ram and fw_alias_reserved live in
 * ane_t6021_fwload.c and boot_prevent_nap in ane_t6021_boot.c (single
 * registration each). Remaining knobs are overridable from sysfs for
 * bisection only. */
static bool fw_start = true;
module_param(fw_start, bool, 0444);
MODULE_PARM_DESC(fw_start,
		 "Fenced Linux-context firmware start: stage + alias, then the boot sequence; default on (proven add-path config).");

static int fw_start_table_mode = 2;
module_param(fw_start_table_mode, int, 0444);
MODULE_PARM_DESC(fw_start_table_mode,
		 "Pre-CPU engine table block: 0 abort, 1 write, 2 skip (default, proven config).");

static bool fw_start_rtb_mode;
module_param(fw_start_rtb_mode, bool, 0444);
MODULE_PARM_DESC(fw_start_rtb_mode,
		 "RTBuddy/RTKit-app-endpoint select; default off (legacy ChMan transport).");

/* Drive RX by apple_rtkit_poll from a workqueue even though a recv
 * IRQ exists (lab poll_rx=1, the proven add-path value: the raw recv
 * line is unproven, so the worker is what services HELLO/EPMAP). */
static bool poll_rx = true;
module_param(poll_rx, bool, 0444);
MODULE_PARM_DESC(poll_rx,
		 "Drive RX by apple_rtkit_poll from a workqueue (default on, proven config).");

/* STARTEP every fw-announced app endpoint (>= 0x20) after a successful
 * RTKit handshake (lab start_app_eps=1 default). */
static bool start_app_eps = true;
module_param(start_app_eps, bool, 0444);
MODULE_PARM_DESC(start_app_eps,
		 "STARTEP every fw-announced app endpoint after the handshake (default on).");

static bool scratch3_ack = true;
module_param(scratch3_ack, bool, 0444);
MODULE_PARM_DESC(scratch3_ack,
		 "After DONE, write SCRATCH3 = 0x08042006 (vendor call anchor in the private lab store). Default on; 0 withholds.");

static bool legacy_only = true;
module_param(legacy_only, bool, 0444);
MODULE_PARM_DESC(legacy_only,
		 "Use the pinned 13.5 legacy ChMan transport (default on, proven add-path config).");

static bool legacy_query = true;
module_param(legacy_query, bool, 0444);
MODULE_PARM_DESC(legacy_query,
		 "Service bounded startup allocations and CONFIG_GET; default on (proven config).");

/* 0 (default) skips RTKit in legacy mode, so the ANE mailbox never
 * starts. Measured 2026-09-30 (receipts/2026-09-30-t6021-stock-mailbox):
 * the 13.5 firmware sent no HELLO on any recorded boot (-ETIME after
 * 1000 ms), and starting the mailbox enables AIC2 884, a level line
 * that then fired ~700,000 times/s (one CPU of hardirq time). A
 * firmware that speaks RTKit needs hello_wait_ms=1000. */
static unsigned int hello_wait_ms;
module_param(hello_wait_ms, uint, 0444);
MODULE_PARM_DESC(hello_wait_ms,
		 "RTKit HELLO wait in legacy mode; 0 (default) skips RTKit and leaves the mailbox stopped. A firmware that speaks RTKit needs 1000.");

/*
 * Stats module parameter (ane_stats / ane_timeline producer side).
 * Default 1: producer enabled, sysfs/debugfs files exposed, counters
 * update on the hot path. stats=0 makes the hot path one predictable
 * branch and skips file creation entirely.
 *
 * Identical name and shape to ane.ko's stats parameter so a reader
 * always knows which knob the producer exposes, regardless of which
 * kernel-side driver happened to bind on this box.
 */
static bool stats = true;
module_param(stats, bool, 0444);
MODULE_PARM_DESC(stats,
		 "Enable ane_stats sysfs and ane_timeline debugfs (default 1; 0 = hot path is a single predictable branch and no files are created)");

/* Firmware-managed idle (receipts/2026-10-03-t6021-dynpg). 1 sends
 * CSNE_CMD_SET_DYNAMIC_POWERGATE = 1 once, after CONFIG_GET: the selene
 * 13.5 firmware then turns the six compute islands (td, base, set1-4)
 * off between jobs and on for each job. There is no runtime switch,
 * because the firmware's off path powers the islands on. The driver keeps
 * its runtime-PM reference, so genpd never powers on an island that the
 * firmware gated (that trips the firmware's PowerUp ASSERT). With dyn_pg=1,
 * trace_td takes no TD sample: a TM read while the islands are off hangs
 * the SoC, and a PS-word check cannot exclude a firmware gate between the
 * check and the read. */
static bool dyn_pg;
module_param(dyn_pg, bool, 0444);
MODULE_PARM_DESC(dyn_pg,
		 "Firmware dynamic power gating of the compute islands between jobs (selene 13.5 only; default 0: islands held on)");

#define ANE_LEGACY_ALLOCS 8192
#define ANE_LEGACY_BYTES SZ_512M

/* Batched EXEC (drm_ane_exec.pad 2..this): calls posted back-to-back on
 * the channel-1 IO ring, one finish event reaped per call. The IO ring
 * has one 64-byte slot per in-flight command, so a batch cannot exceed
 * ane_t6021_chman_layout[1].size (0x10). */
#define ANE_T6021_CALL_BATCH_MAX 16

struct ane_rtclient {
	struct device *dev;
	void __iomem *engine;
	void __iomem *pmgr;
	const struct ane_t602x_soc *soc;
	struct apple_rtkit *rtk;
	struct reset_control *cpu_rst;
	struct delayed_work poll_work;

	/* fw_start=1 view over the shared boot/fwload contract units. */
	struct ane_t6021 *fw;

	/* A CPU we released is (or may be) running: state HELD — surfaces,
	 * rings, IRQ, power links preserved; no unwind; reboot reclaims
	 * (wedged-pin rule). */
	bool held;

	bool boot_done;

	/* ChMan descriptor table validated against the 'IPC ' surface. */
	bool chman_ok;
	struct ane_legacy_buffer *legacy_buffers;
	struct ane_legacy_buffer *legacy_last;	/* the buffer the last ane_rtclient_legacy_alloc handed out */
	u32 legacy_allocated;		/* high-water mark of the table: slots below it may be free (cpu NULL) */
	size_t legacy_bytes;
	u32 legacy_malloc_cursor;
	struct ane_legtab_free_log free_log;	/* how the last firmware FREE answers logged (ane_t6021_legtab.h) */
	u32 legacy_owner;		/* stamp of the buffers the firmware asks for now (ane_t6021_legtab.h): program id + 1 while a command of that program runs, ANE_LEGTAB_PENDING during a LOAD, else none; set under ane_t6021_fw_lock */
	u32 legacy_cmd_cursor[ANE_T6021_CHMAN_COUNT];
	/* One reusable 16 KiB command buffer for every host command
	 * (CONFIG_GET + the three ioctls). Protocol-legal to reuse: an
	 * exchange returns 0 only after the IO slot flipped back to
	 * host-owned with a zero status (the lab's own completion
	 * predicate), so the firmware has fully consumed the previous
	 * command. The legacy_buffers table stays for fw MALLOC replies,
	 * which the firmware may reference forever (held until reboot). */
	struct ane_legacy_buffer *cmd_buf;
	/* Per-call command buffers for a batched EXEC (drm_ane_exec.pad
	 * 2..ANE_T6021_CALL_BATCH_MAX): one 16 KiB buffer per in-flight
	 * call, allocated lazily and kept until module removal. Each IO
	 * ring slot points at its own buffer, so posting call k+1 never
	 * rewrites a buffer the firmware may still be reading. */
	struct ane_legacy_buffer *batch_cmd[ANE_T6021_CALL_BATCH_MAX];
};

/* Per-open BO ownership (drm_file->driver_priv). Handles live in the
 * fd's list; closing the fd drops its handles (postclose). The
 * coherent buffers themselves live as long as something references
 * them: a user mapping, or the firmware (see ane_t6021_bo_release). */
struct ane_t6021_fd {
	struct list_head bos;
	struct ane_t6021_fdprogs progs;	/* programs this file loaded or looked up, protected by ane_t6021_fw_lock */
};

/* Per-file handle counter and every per-fd list against same-fd concurrent
 * ioctls. A BO whose IOVA reached the firmware (fw_ref) never goes back to
 * the kernel: a program section is held while its program is loaded (and for
 * good if the program's unload fails), an io BO is parked for reuse (see
 * ane_t6021_bo_release). Every other BO frees at its last reference.
 *
 * Per-BO cap raised 2026-09-30: the 256 KiB Qwen-class matvec weights seen
 * by the H14 compiler are bounded by `reduction * columns * 2`, which
 * reaches 20 MiB at (K,N)=(2048,5120). The same cap serves the
 * Qwen4-attention (K,N)=(4096,4096) constant at 32 MiB and any H14
 * softmax/reduction with an 8 MiB table. Total BO bytes across all fds are
 * capped separately (bo_total_max_mb) by an atomic counter, enforced at
 * alloc and released when the memory is really freed. Program sections stay
 * held while their program is loaded, and the 38 Qwen programs alone hold about 2.6 GiB.
 * A cap of 0 refuses every BO_INIT with -ENOSPC; there is no unlimited
 * value. Every BO also needs IOVA below 4 GiB (32-bit DMA mask), so
 * allocations fail with -ENOMEM near that bound whatever the cap.
 * The 16 KiB alignment check is unchanged: every DMA site assumes it. */
#define ANE_T6021_BO_MAX		SZ_1G
#define ANE_T6021_BO_HASH_CHUNK		SZ_1M

struct ane_t6021_bo {
	struct ane_t6021_pool_ent pool;	/* node: fd list while live,
					 * pool list while parked */
	struct ane_t6021_fd *owner;
	u32 handle;
	struct kref refcount;		/* handle + user mappings */
	void *cpu;			/* coherent mapping */
	dma_addr_t dma;
	size_t size;
	bool fw_ref;			/* the firmware received this IOVA */
	bool fw_program;		/* a loaded program keeps this IOVA */
	bool fw_io;			/* an EXEC passed this IOVA as an io buffer */
	u16 prog_refs;			/* loaded programs that use this BO as a section */
	struct device *dev;
};

static DEFINE_MUTEX(ane_t6021_bo_lock);
static u32 ane_t6021_next_handle = 1;
static atomic64_t ane_t6021_bo_total_bytes = ATOMIC64_INIT(0);

static unsigned int bo_total_max_mb = 12288;
module_param(bo_total_max_mb, uint, 0444);
MODULE_PARM_DESC(bo_total_max_mb,
		 "Cap on the BO bytes held at one time, in MiB (default 12288)");

static int ane_t6021_bo_total_get(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%lld\n",
			  (long long)atomic64_read(&ane_t6021_bo_total_bytes));
}

static int ane_t6021_bo_total_set(const char *val,
				  const struct kernel_param *kp)
{
	return -EPERM;
}

static const struct kernel_param_ops ane_t6021_bo_total_ops = {
	.set = ane_t6021_bo_total_set,
	.get = ane_t6021_bo_total_get,
};
module_param_cb(bo_total_bytes, &ane_t6021_bo_total_ops, NULL, 0444);
MODULE_PARM_DESC(bo_total_bytes,
		 "Read only: the BO bytes counted against bo_total_max_mb now");

/* Mark the device quarantined: a timed-out command left the firmware
 * queue state unknown. The only safe next step is to refuse further
 * ioctls until a reboot reclaims the surfaces (wedged-pin rule). */
static atomic_t ane_t6021_quarantined = ATOMIC_INIT(0);

/* Parked BOs: their last user is gone, the IOVA stays mapped and the
 * bytes stay counted. An io BO parks uncharged (the firmware may write
 * it again); a freed duplicate section BO of at least bo_pool_min_kb
 * parks under the bo_pool_max_mb budget, so a repeated load gets the
 * SAME dma range back instead of churning the dma32 window into
 * fragments no 224 MiB section fits (measured on the M2, 2026-10-09:
 * after configure passes a 222,980,416-byte BO_INIT failed in every
 * process at bo_total 2.76 GB). BO_INIT of the same page-aligned size
 * takes one, so held memory stays at the peak instead of growing with
 * every process. */
static struct ane_t6021_pool ane_t6021_bo_pool = {
	.list = LIST_HEAD_INIT(ane_t6021_bo_pool.list),
	.lock = __SPIN_LOCK_UNLOCKED(ane_t6021_bo_pool.lock),
	.sec_bytes = ATOMIC64_INIT(0),
	.max_mb = 512,
	.min_kb = 2048,
};
static unsigned int bo_pool_max_mb = 512;
static unsigned int bo_pool_min_kb = 2048;

/* Real free of one evicted park: the memory leaves the pool and the
 * counter (a parked BO's bytes stay counted until here). */
static void ane_t6021_pool_release_ent(struct ane_t6021_pool_ent *ent)
{
	struct ane_t6021_bo *bo = container_of(ent, struct ane_t6021_bo,
					       pool);

	atomic64_sub(PAGE_ALIGN(bo->size), &ane_t6021_bo_total_bytes);
	dma_free_coherent(bo->dev, bo->size, bo->cpu, bo->dma);
	kfree(bo);
}

static int ane_t6021_bo_pool_max_mb_set(const char *val,
					const struct kernel_param *kp)
{
	struct ane_t6021_pool_ent *e;
	int ret;

	ret = param_set_uint(val, kp);
	if (ret)
		return ret;
	ane_t6021_bo_pool.max_mb = bo_pool_max_mb;
	/* Budget off means the pool drains now: every budgeted park is
	 * freed for real. Uncharged io parks stay (the firmware may
	 * write them again). */
	if (!bo_pool_max_mb) {
		while ((e = ane_t6021_pool_evict_oldest(&ane_t6021_bo_pool)) !=
		       NULL)
			ane_t6021_pool_release_ent(e);
	}
	return 0;
}

static const struct kernel_param_ops ane_t6021_bo_pool_max_mb_ops = {
	.set = ane_t6021_bo_pool_max_mb_set,
	.get = param_get_uint,
};
module_param_cb(bo_pool_max_mb, &ane_t6021_bo_pool_max_mb_ops,
		&bo_pool_max_mb, 0644);
MODULE_PARM_DESC(bo_pool_max_mb,
		 "Budget for parked section BOs in MiB; 0 disables section parking and drains it (default 512). The budget counts BYTES; the dma32 window is spent in power-of-two size classes, so 512 MiB of budget is not 512 MiB of window");

module_param(bo_pool_min_kb, uint, 0444);
MODULE_PARM_DESC(bo_pool_min_kb,
		 "Smallest freed section BO that is parked instead of freed, in KiB (default 2048)");

static int ane_t6021_bo_pool_bytes_get(char *buf,
				       const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%lld\n",
			  ane_t6021_pool_sec_bytes(&ane_t6021_bo_pool));
}

static const struct kernel_param_ops ane_t6021_bo_pool_bytes_ops = {
	.get = ane_t6021_bo_pool_bytes_get,
};
module_param_cb(bo_pool_bytes, &ane_t6021_bo_pool_bytes_ops, NULL, 0444);
MODULE_PARM_DESC(bo_pool_bytes,
		 "Read only: section bytes parked under the bo_pool_max_mb budget now");

/* Final put: the last handle or mapping is gone. The firmware never sees
 * a freed IOVA (lab rule), so a fw_ref BO is never freed: a program
 * section stays held, because a cached firmware program keeps reading
 * it; an io BO goes to the pool, unless a quarantined firmware may still
 * write it. A non-fw_ref BO is a duplicate the firmware never read: the
 * big ones park so a later same-size BO_INIT reuses their range, the
 * rest free here. */
static void ane_t6021_bo_release(struct kref *ref)
{
	struct ane_t6021_bo *bo = container_of(ref, struct ane_t6021_bo,
					       refcount);

	if (!bo->fw_ref) {
		/* Safe to park while quarantined: the firmware never
		 * received this IOVA. Parked BOs are only handed out
		 * once the quarantine is lifted (see the take side). */
		if (!ane_t6021_pool_park(&ane_t6021_bo_pool, &bo->pool,
					 bo->size,
					 ane_t6021_pool_release_ent))
			return;
		atomic64_sub(PAGE_ALIGN(bo->size), &ane_t6021_bo_total_bytes);
		dma_free_coherent(bo->dev, bo->size, bo->cpu, bo->dma);
		kfree(bo);
	} else if (bo->fw_program || atomic_read(&ane_t6021_quarantined)) {
		kfree(bo);
	} else {
		ane_t6021_pool_park_uncharged(&ane_t6021_bo_pool,
					      &bo->pool, bo->size);
	}
}

/* A user mapping holds its BO's memory until it is torn down: open
 * (fork, mremap split) takes a reference, close drops it. A BO the
 * user freed while mapped stays allocated until the last mapping
 * goes away. */
static void ane_t6021_vm_open(struct vm_area_struct *vma)
{
	kref_get(&((struct ane_t6021_bo *)vma->vm_private_data)->refcount);
}

static void ane_t6021_vm_close(struct vm_area_struct *vma)
{
	kref_put(&((struct ane_t6021_bo *)vma->vm_private_data)->refcount,
		 ane_t6021_bo_release);
}

static const struct vm_operations_struct ane_t6021_vm_ops = {
	.open = ane_t6021_vm_open,
	.close = ane_t6021_vm_close,
};

/* Serializes every firmware command (LOAD/CREATE/CALL) so the
 * cursor-on-next-64-byte-slot rule and the PMGR/TM gate cannot race. */
static DEFINE_MUTEX(ane_t6021_fw_lock);

/* Forward declaration (defined below). */
static int ane_rtclient_legacy_exchange(struct ane_rtclient *ane,
				       struct ane_legacy_buffer *command,
				       size_t length, u16 opcode,
				       unsigned int channel,
				       unsigned int timeout_ms);

/* ---- boot-contract helpers (shared with boot.c / fwload.c) ---- */

static int ane_rtclient_legacy_alloc(struct ane_rtclient *ane, u64 size)
{
	struct ane_legacy_buffer *buffer;
	int slot;

	if (!size || !IS_ALIGNED(size, SZ_16K) || size > SZ_2M ||
	    size > ANE_LEGACY_BYTES - ane->legacy_bytes)
		return -E2BIG;
	slot = ane_legtab_pick(ane->legacy_buffers, ane->legacy_allocated, ANE_LEGACY_ALLOCS);
	if (slot < 0)
		return -E2BIG;
	buffer = &ane->legacy_buffers[slot];
	buffer->cpu = dma_alloc_coherent(ane->dev, size, &buffer->dma,
					 GFP_KERNEL);
	if (!buffer->cpu)
		return -ENOMEM;
	if (!IS_ALIGNED(buffer->dma, SZ_16K) ||
	    (ane->fw && !ane_t6021_fw_alias_iova_ok(ane->fw, buffer->dma, size))) {
		dma_free_coherent(ane->dev, size, buffer->cpu, buffer->dma);
		buffer->cpu = NULL;
		return -ERANGE;
	}
	memset(buffer->cpu, 0, size);
	buffer->size = size;
	buffer->owner = ane->legacy_owner;
	ane->legacy_bytes += size;
	if ((u32)slot == ane->legacy_allocated)
		ane->legacy_allocated++;
	ane->legacy_last = buffer;
	return 0;
}

/* Validate the chman table the fw published in the 'IPC ' surface. */
static void ane_rtclient_validate_chman(struct ane_rtclient *ane)
{
	struct ane_t6021 *a = ane->fw;
	const struct ane_t6021_chman_desc *t;
	unsigned int i, bad;

	if (!a || !a->boot_ipc) {
		dev_info(ane->dev,
			 "chman: no host IPC surface — table not validated\n");
		return;
	}
	if (a->boot_ipc_size < ANE_T6021_CHMAN_TOTAL) {
		dev_warn(ane->dev,
			 "chman: IPC surface %#llx bytes < fw layout %#x — table not validated\n",
			 a->boot_ipc_size, ANE_T6021_CHMAN_TOTAL);
		return;
	}

	dma_rmb();
	t = a->boot_ipc;
	bad = ane_t6021_chman_check(t, a->boot_ipc_iova);
	for (i = 0; i < ANE_T6021_CHMAN_COUNT; i++) {
		const struct ane_t6021_chman_desc *d = &t[i];
		const struct ane_t6021_chman_static *s = &ane_t6021_chman_layout[i];

		dev_dbg(ane->dev,
			"chman[%u]: name=\"%.*s\" type=%u bit=%u size=%#llx %s (static: %s/%u/%u/%#llx/ipc+%#x)\n",
			i, ANE_T6021_CHMAN_NAME_LEN, d->name, d->type, d->bit,
			d->size,
			(bad & BIT(i)) ? "MISMATCH" : "OK",
			s->name, s->type, s->bit, s->size, s->off);
	}

	ane->chman_ok = !bad;
	dev_info(ane->dev, "chman: table %s (mismatch mask %#x)\n",
		 bad ? "NOT VALIDATED" : "VALIDATED", bad);
}

/* Answer the entry of the firmware's SHAREDMALLOC ring at *cursor, if it posted one. Returns 1 when an entry was answered (the cursor moved on), 0
 * when there is none, a negative errno for an entry that is not a request (the ring is not what we think) or an allocation that failed.
 * A MALLOC gets a fresh buffer. A FREE or UNREMAP (header = the IOVA the firmware gives back, see ane_t6021_mring.h) gets the answer the firmware
 * waits for without a timeout while it holds its shared-memory lock: body zero, header 1, doorbell bit 5. Ignoring it would wedge the firmware's
 * program manager with the command already acknowledged. The buffer the firmware gave back is matched to its legacy table entry and freed after the answer is out (see ane_t6021_legtab.h). */
static int ane_rtclient_malloc_service(struct ane_rtclient *ane, unsigned int *cursor)
{
	struct ane_t6021 *a = ane->fw;
	u64 *slot = (u64 *)((u8 *)a->boot_ipc + ane_t6021_chman_layout[5].off) + *cursor * 8;
	void __iomem *ipi = ane->engine + ANE_IPI_OFF;
	u64 hdr = READ_ONCE(slot[0]), size, mode;
	struct ane_legacy_buffer *buf;
	int freed;

	if (hdr & 1)
		return 0;
	dma_rmb();
	size = READ_ONCE(slot[1]);
	mode = READ_ONCE(slot[2]);
	switch (ane_t6021_mring_classify(hdr, size, mode)) {
	case ANE_T6021_MRING_MALLOC:
		if (ane_rtclient_legacy_alloc(ane, size))
			return -ENOMEM;
		buf = ane->legacy_last;
		WRITE_ONCE(slot[1], 0);
		WRITE_ONCE(slot[2], (u32)(buf - ane->legacy_buffers) + 1);
		dma_wmb();
		WRITE_ONCE(slot[0], buf->dma | 1);
		break;
	case ANE_T6021_MRING_FREE:
		WRITE_ONCE(slot[1], 0);
		WRITE_ONCE(slot[2], 0);
		dma_wmb();
		WRITE_ONCE(slot[0], 1);
		dma_wmb();
		writel(BIT(5), ipi);
		/* The firmware unmapped it before it asked, so the buffer can go back to the kernel now that the answer is out. The command buffer is never matched. */
		{
			const struct ane_legacy_buffer *keep[1 + ANE_T6021_CALL_BATCH_MAX];
			u32 keeps = 0, i;

			/* A firmware FREE must never match a buffer the driver itself uses: the single-call command buffer
			 * and every live batch command buffer. */
			keep[keeps++] = ane->cmd_buf;
			for (i = 0; i < ANE_T6021_CALL_BATCH_MAX; i++)
				if (ane->batch_cmd[i])
					keep[keeps++] = ane->batch_cmd[i];
			freed = ane_legtab_find(ane->legacy_buffers, ane->legacy_allocated, hdr, keep, keeps);
		}
		if (freed >= 0) {
			struct ane_legacy_buffer *fb = &ane->legacy_buffers[freed];

			dma_free_coherent(ane->dev, fb->size, fb->cpu, fb->dma);
			ane->legacy_bytes -= fb->size;
			memset(fb, 0, sizeof(*fb));
		}
		/* Info level only when the answer says something new (ane_t6021_legtab.h); the routine answer logs at debug. */
		if (ane_legtab_free_log_info(&ane->free_log, ktime_to_us(ktime_get()), hdr, ane->legacy_allocated, freed))
			dev_info(ane->dev, "fw returned iova %#llx, answered, %s (legacy table: %u slots high water, %zu bytes)\n", hdr,
				 freed >= 0 ? "buffer released" : "no table entry", ane->legacy_allocated, ane->legacy_bytes);
		else
			dev_dbg(ane->dev, "fw returned iova %#llx, answered, %s (legacy table: %u slots high water, %zu bytes)\n", hdr,
				freed >= 0 ? "buffer released" : "no table entry", ane->legacy_allocated, ane->legacy_bytes);
		*cursor = (*cursor + 1) % ane_t6021_chman_layout[5].size;
		return 1;
	case ANE_T6021_MRING_IDLE:
	case ANE_T6021_MRING_ANSWERED:
		return 0;
	default:
		dev_info(ane->dev, "malloc ring slot %u not a request: %#llx %#llx %#llx\n", *cursor, hdr, size, mode);
		return -EOPNOTSUPP;
	}
	dma_wmb();
	writel(BIT(5), ipi);
	*cursor = (*cursor + 1) % ane_t6021_chman_layout[5].size;
	return 1;
}

static int ane_rtclient_wait_serve(void *ctx)
{
	struct ane_rtclient *ane = ctx;

	return ane_rtclient_malloc_service(ane, &ane->legacy_malloc_cursor);
}

static u64 ane_rtclient_wait_now_us(void *ctx)
{
	return ktime_to_us(ktime_get());
}

static void ane_rtclient_wait_pause(void *ctx)
{
	usleep_range(50, 100);
}

static const struct ane_legtab_wait_ops ane_rtclient_wait_ops = {
	.serve = ane_rtclient_wait_serve,
	.now_us = ane_rtclient_wait_now_us,
	.pause = ane_rtclient_wait_pause,
};

/* After TERMINATE_PROCESS (0x203) and DESTROY_PROGRAM (0x201) the firmware gives back the buffers it asked for while the program ran with a FREE request that
 * can land after the acknowledgement, and it has not stopped using the program's memory until the host answered. Answer the ring until every buffer stamped
 * with the program's owner mark is back, at most bound_ms (ane_t6021_legtab.h). Returns 0 when they are back, and also when bound_ms passed without them:
 * that is logged, the buffers lose their mark so a later program that gets the same id does not wait for them, and their FREE is answered whenever it comes.
 * Returns the negative errno of a ring entry that cannot be served. Caller holds the firmware lock. */
static int ane_rtclient_unload_wait(struct ane_rtclient *ane, const struct ane_t6021_prog *p, unsigned int bound_ms, const char *after)
{
	u32 owner = p->prog_id + 1, out = ane_legtab_owned(ane->legacy_buffers, ane->legacy_allocated, owner);
	ktime_t t0 = ktime_get();
	int ret = ane_legtab_wait_owner(&ane_rtclient_wait_ops, ane, ane->legacy_buffers, &ane->legacy_allocated, owner, (u64)bound_ms * USEC_PER_MSEC);

	dev_dbg(ane->dev, "program %u: %u firmware buffer(s) out after %s, waited %lld us, result %d\n", p->prog_id, out, after,
		ktime_us_delta(ktime_get(), t0), ret);
	if (ret != -ETIMEDOUT)
		return ret;
	dev_warn(ane->dev, "program %u: %u firmware buffer(s) still out %u ms after %s, going on\n", p->prog_id,
		 ane_legtab_owned(ane->legacy_buffers, ane->legacy_allocated, owner), bound_ms, after);
	ane_legtab_restamp(ane->legacy_buffers, ane->legacy_allocated, owner, ANE_LEGTAB_NO_OWNER);
	return 0;
}

/* Legacy ChMan exchange (post-DONE 13.5 transport). Resends to the same
 * 64-byte IO slot would wedge the ring; cursor advances after each
 * completed command (selene fw decodes bit0 = host-owned). */
static int ane_rtclient_legacy_exchange(struct ane_rtclient *ane,
				       struct ane_legacy_buffer *command,
				       size_t length, u16 opcode,
				       unsigned int channel,
				       unsigned int timeout_ms)
{
	struct ane_t6021 *a = ane->fw;
	u64 *io, header;
	u64 *t2h_buf, *t2h_ioq;
	void __iomem *ipi = ane->engine + ANE_IPI_OFF;
	unsigned int cursor = ane->legacy_malloc_cursor, ring_guard = 0;
	unsigned long deadline;
	u32 *reply;
	int result = -ETIMEDOUT, served;

	if (!ane->held || !ane->chman_ok ||
	    ane_t6021_chman_check(a->boot_ipc, a->boot_ipc_iova))
		return -EPROTO;
	if (length < 8 || length > command->size ||
	    channel >= ANE_T6021_CHMAN_COUNT) {
		result = -EINVAL;
		goto out;
	}
	io = a->boot_ipc + ane_t6021_chman_layout[channel].off +
	     (size_t)ane->legacy_cmd_cursor[channel] * 64;
	t2h_buf = a->boot_ipc + ane_t6021_chman_layout[4].off;
	t2h_ioq = a->boot_ipc + ane_t6021_chman_layout[6].off;

	if (!(READ_ONCE(io[0]) & 1)) {
		result = -EBUSY;
		goto out;
	}
	/* a request that arrived since the last exchange (a FREE after an idle pool shrink) is answered before this command goes out */
	for (served = 1; served > 0 && ring_guard++ < ane_t6021_chman_layout[5].size;) {
		served = ane_rtclient_malloc_service(ane, &cursor);
		if (served < 0) {
			result = served;
			goto out;
		}
	}
	reply = command->cpu;
	((u16 *)reply)[2] = opcode;
	WRITE_ONCE(io[1], length);
	WRITE_ONCE(io[2], length);
	dma_wmb();
	WRITE_ONCE(io[0], command->dma);
	dma_wmb();
	writel(BIT(ane_t6021_chman_layout[channel].bit), ipi);
	deadline = jiffies + msecs_to_jiffies(timeout_ms);
	while (time_before(jiffies, deadline)) {
		u32 pending = readl(ipi + 0x8000);

		if (pending) {
			writel(pending, ipi + 0xc000);
			mb();
		}
		header = READ_ONCE(io[0]);
		if (!(header & 1)) {
			/* malloc-ring service: the fw may ask for an allocation or give one back while we wait. */
			int served = ane_rtclient_malloc_service(ane, &cursor);

			if (served < 0) {
				result = served;
				goto out;
			}
		}
		header = READ_ONCE(io[0]);
		if (header & 1) {
			dma_rmb();
			result = (header == (command->dma | 1) &&
				  READ_ONCE(io[1]) == length &&
				  READ_ONCE(io[2]) == 0 &&
				  ((u16 *)reply)[2] == opcode &&
				  ((u16 *)reply)[3] == 0) ? 0 : -EPROTO;
			ane->legacy_cmd_cursor[channel] =
				(ane->legacy_cmd_cursor[channel] + 1) %
				ane_t6021_chman_layout[channel].size;
			goto out;
		}
		/* legacy_fast_poll=1 (the proven add-path cadence): poll
		 * the rings every 50 us instead of sleeping 1-2 ms. */
		udelay(50);
	}
	dev_info(ane->dev, "LEGACY timeout ch=%u io=%016llx\n",
		 channel, READ_ONCE(io[0]));
out:
	ane->legacy_malloc_cursor = cursor;
	return result;
}

/* Post one command slot on a host-to-firmware ring without waiting for
 * its ack: the IO channel has one 64-byte slot per in-flight command,
 * the firmware flips each slot at its own ack, and the doorbell makes
 * it take the command. A batch posts every slot first and validates
 * the acks while reaping the finish events (ane_rtclient_legacy_ackok),
 * so call k+1's enqueue overlaps call k's execution. Returns the slot
 * index it used, negative errno on refusal. */
static int ane_rtclient_legacy_post(struct ane_rtclient *ane,
				    struct ane_legacy_buffer *command,
				    size_t length, u16 opcode,
				    unsigned int channel, unsigned int *cursorp)
{
	struct ane_t6021 *a = ane->fw;
	u64 *io;
	void __iomem *ipi;
	unsigned int slot = *cursorp;

	if (!ane->held || !ane->chman_ok ||
	    ane_t6021_chman_check(a->boot_ipc, a->boot_ipc_iova))
		return -EPROTO;
	if (length < 8 || length > command->size ||
	    channel >= ANE_T6021_CHMAN_COUNT)
		return -EINVAL;
	io = a->boot_ipc + ane_t6021_chman_layout[channel].off +
	     (size_t)slot * 64;
	/* A slot that is not host-owned would be rewritten under an
	 * unacked command; the batch never reaches the next slot before
	 * its own is free, and the ring wedges if it did (see the sync
	 * exchange's EBUSY). */
	if (!(READ_ONCE(io[0]) & 1))
		return -EBUSY;
	((u16 *)command->cpu)[2] = opcode;
	WRITE_ONCE(io[1], length);
	WRITE_ONCE(io[2], length);
	dma_wmb();
	WRITE_ONCE(io[0], command->dma);
	dma_wmb();
	ipi = ane->engine + ANE_IPI_OFF;
	writel(BIT(ane_t6021_chman_layout[channel].bit), ipi);
	*cursorp = (slot + 1) % ane_t6021_chman_layout[channel].size;
	return slot;
}

/* Validate one posted command's ack after its finish event arrived:
 * the sync exchange checks the same reply fields inline (header flipped
 * to dma|1, lengths agree, opcode echoed, status zero). */
static int ane_rtclient_legacy_ackok(struct ane_rtclient *ane,
				     struct ane_legacy_buffer *command,
				     size_t length, u16 opcode,
				     unsigned int channel, unsigned int slot)
{
	struct ane_t6021 *a = ane->fw;
	u64 *io = a->boot_ipc + ane_t6021_chman_layout[channel].off +
		  (size_t)slot * 64;
	u64 header = READ_ONCE(io[0]);

	if (!(header & 1))
		return -EBUSY; /* not acked yet */
	dma_rmb();
	return (header == (command->dma | 1) &&
		READ_ONCE(io[1]) == length &&
		READ_ONCE(io[2]) == 0 &&
		((u16 *)command->cpu)[2] == opcode &&
		((u16 *)command->cpu)[3] == 0) ? 0 : -EPROTO;
}

/* Extra sleep after a CALL's finish event. 0 by default: the finish event
 * already marks the output in DRAM (ane_rtclient_call_wait). The 1 ms
 * default it replaces dated from a wait on dispatch signals; set it only
 * to test a suspected late output write. */
static unsigned int call_settle_us;
module_param(call_settle_us, uint, 0644);
MODULE_PARM_DESC(call_settle_us,
		 "Microseconds to sleep after a CALL's finish event (default 0: the event marks the output in DRAM)");

/* The finish-event wait polls the IO_T2H ring coherently, so poll
 * cadence is the whole detection lag. The uniform 50-100 us sleep put
 * 0-100 us of pure wait on every CALL (the measured add latency is
 * bimodal, p10 ~0.21 ms vs median ~0.31 ms, receipts/2026-10-06-
 * t6021-call-settle); the M1-family reference polls its TM event at a
 * 1 us cadence (ane/src/ane_tm.c). call_poll_us is how long the head
 * of the wait polls at that 1 us cadence before falling back to the
 * 50-100 us sleep that keeps long programs (Parakeet encoder ~254 ms)
 * from burning CPU on hrtimer wakeups. 0 restores the uniform
 * 50-100 us cadence everywhere. Runtime (0644) so a busy box can
 * trade the CPU cost against the per-call lag without a reload.
 */
static unsigned int call_poll_us = 1000;
module_param(call_poll_us, uint, 0644);
MODULE_PARM_DESC(call_poll_us,
		 "Microseconds of 1-us-cadence polling at the head of the CALL finish-event wait, then 50-100 us (default 1000; 0 = uniform 50-100 us)");

/* trace_td: a read-only timeline of each CALL for performance work. Off
 * by default; switch it at runtime with
 * /sys/module/ane_t6021/parameters/trace_td (no device needed). Off, the
 * CALL path is unchanged. On, the completion wait polls every 20-40 us
 * and also reads the last-committed-TD word. It reads that word only
 * while the seven ANE pmgr PS words read 0x3ff, and never with dyn_pg=1
 * (no PS map, so no TD or GATE record). No register is written.
 *
 * Provenance (omarchy-ane commits):
 * - The TD word: engine + ane_t602x_soc.trace_td_off; on T602x TM
 *   0x285c00000 + TD window 0x20400 + 0x58, the word the CALL wait polled
 *   from be2cf130d761ed675ad86f12b21ac1d53d906e1d until
 *   3a942d6cf6278526fbc02bf0c4743c5c1b276cdb. 3a942d6 measured its
 *   layout: the call's nid in bits 23:16 (+1 per call), the index of the
 *   last task taken in bits 15:0 (receipts/2026-09-30-t6021-call-wait).
 *   Not known on T8112, so trace_td records nothing there.
 * - The seven ANE power-state words at ane_t602x_soc.pmu_pa + ps_off
 *   (T602x: DT power-domains ane_sys_mpm 0x4000 .. ane_set4 0x4030 of
 *   the pmgr at 0x28e080000). The guard "PS words 0x3ff before any TM
 *   read; a TM read while the compute domains are off hangs the SoC" is
 *   ane_rtclient_pm_pwrstate_ok in 27e996a6de544a803a71d7a5c4ed11d828d4d049,
 *   and the CALL wait applied it until 3a942d6.
 *
 * Each record has a ktime_get_ns() stamp: CALL before the exchange, ACK
 * when the firmware acked it, TD for each new TD word value (word = the
 * value), EVENT for each IO_T2H event of the CALL (word = its state),
 * GATE when a PS word reads other than 0x3ff (word = its offset), DONE
 * when the wait ends (word = the TD samples taken). The buffer is
 * allocated at the first switch-on and kept until unload; each switch-on
 * empties it, and records past its end are counted in `dropped`. Read
 * it, while no CALL runs, from debugfs ane_t6021_trace/trace_td (0400). All
 * trace state is protected by ane_t6021_fw_lock. */
#define ANE_TRACE_MAGIC		0x31445441	/* "ATD1" */
#define ANE_TRACE_RECS		(1U << 18)
#define ANE_PMGR_PS_LAST_OFF	0x30

enum {
	ANE_TR_CALL = 1,
	ANE_TR_ACK,
	ANE_TR_TD,
	ANE_TR_EVENT,
	ANE_TR_GATE,
	ANE_TR_DONE,
};

struct ane_t6021_trace_rec {
	u64 t_ns;
	u32 word;
	u16 kind;
	u16 call;
};

struct ane_t6021_trace {
	u32 magic;
	u32 rec_size;
	u32 capacity;
	u32 n;
	u32 dropped;
	u32 calls;
	u64 reserved;
	struct ane_t6021_trace_rec r[];
};

static bool trace_td;
static bool ane_t6021_tracing;	/* the running CALL is traced */
static struct ane_t6021_trace *ane_t6021_trace;
static struct debugfs_blob_wrapper ane_t6021_trace_blob;
static struct dentry *ane_t6021_trace_dir;

static void ane_t6021_trace_add(u16 kind, u32 word)
{
	struct ane_t6021_trace *t = ane_t6021_trace;

	if (t->n == t->capacity) {
		t->dropped++;
		return;
	}
	t->r[t->n++] = (struct ane_t6021_trace_rec){
		.t_ns = ktime_get_ns(), .word = word, .kind = kind,
		.call = t->calls,
	};
}

static int ane_t6021_trace_set(const char *val, const struct kernel_param *kp)
{
	size_t size = struct_size_t(struct ane_t6021_trace, r, ANE_TRACE_RECS);
	bool on;
	int ret;

	ret = kstrtobool(val, &on);
	if (ret)
		return ret;
	mutex_lock(&ane_t6021_fw_lock);
	if (on && !ane_t6021_trace) {
		ane_t6021_trace = vzalloc(size);
		if (!ane_t6021_trace) {
			ret = -ENOMEM;
			goto out;
		}
		ane_t6021_trace->magic = ANE_TRACE_MAGIC;
		ane_t6021_trace->rec_size = sizeof(struct ane_t6021_trace_rec);
		ane_t6021_trace->capacity = ANE_TRACE_RECS;
		ane_t6021_trace_blob.data = ane_t6021_trace;
		ane_t6021_trace_blob.size = size;
		/* Own directory: the probe's "ane_t6021" (stats=1) must stay
		 * untouched, at any load order.
		 */
		ane_t6021_trace_dir =
			debugfs_create_dir("ane_t6021_trace", NULL);
		if (!IS_ERR(ane_t6021_trace_dir))
			debugfs_create_blob("trace_td", 0400,
					    ane_t6021_trace_dir,
					    &ane_t6021_trace_blob);
	}
	if (on && !trace_td) {
		ane_t6021_trace->n = 0;
		ane_t6021_trace->dropped = 0;
		ane_t6021_trace->calls = 0;
	}
	trace_td = on;
out:
	mutex_unlock(&ane_t6021_fw_lock);
	return ret;
}

static const struct kernel_param_ops ane_t6021_trace_ops = {
	.set = ane_t6021_trace_set,
	.get = param_get_bool,
};
module_param_cb(trace_td, &ane_t6021_trace_ops, &trace_td, 0644);
MODULE_PARM_DESC(trace_td,
		 "Record a read-only per-CALL TD-word timeline in debugfs ane_t6021_trace/trace_td (default 0; T602x only)");

static void ane_t6021_trace_free(void)
{
	debugfs_remove_recursive(ane_t6021_trace_dir);
	vfree(ane_t6021_trace);
}

/* The CALL cookie (CALL +0x20); the firmware returns it in the call's
 * IO_T2H events. */
#define ANE_CALL_COOKIE		0xADD0

/* IO_T2H event of a PROCEDURE_CALL, 0x28 bytes (measured 2026-09-30,
 * receipts/2026-09-30-t6021-call-wait): u32 sequence, u32 0x300, u64
 * cookie, u32 program id, u32 process id, u32 0, u32 state. The firmware
 * posts two per call: state 0 about 0.2-0.5 ms after the ack whatever the
 * program length (a 3,597-task program takes its last task 252 ms later;
 * receipts/2026-10-01-t6021-trace-td), and state 1 when the procedure has
 * finished. */
#define ANE_T2H_CALL_COOKIE_OFF		0x08
#define ANE_T2H_CALL_STATE_OFF		0x1c
#define ANE_T2H_CALL_FINISHED		1

/* The CPU address of LEN bytes at the firmware IOVA, or NULL. The firmware
 * places T2H payloads in memory the host gave it: a SHAREDMALLOC buffer or
 * the 'IPC ' surface. */
static const void *ane_rtclient_fw_cpu(struct ane_rtclient *ane, u64 iova,
				       size_t len)
{
	u32 i;

	for (i = 0; i < ane->legacy_allocated; i++) {
		const struct ane_legacy_buffer *b = &ane->legacy_buffers[i];

		if (b->cpu && iova >= b->dma && iova - b->dma + len <= b->size)
			return b->cpu + (iova - b->dma);
	}
	if (iova >= ane->fw->boot_ipc_iova &&
	    iova - ane->fw->boot_ipc_iova + len <= ane->fw->boot_ipc_size)
		return ane->fw->boot_ipc + (iova - ane->fw->boot_ipc_iova);
	return NULL;
}

/* Return every firmware-owned slot on a target-to-host ring to the fw
 * (legacy_t2h_ack=1, the lab default): the fw publishes by writing the
 * DMA address with bit0 clear; the host returns the slot by setting
 * bit0 and ringing the channel's doorbell bit, as the allocation ring
 * does. The sequencer drained channels 4/6 after every step; the
 * ioctls drain them after every completed exchange. Returns the number
 * of IO_T2H finish events of a CALL it saw (0 = none; a batched exec
 * reaps one event per call, so it counts them). */
static unsigned int ane_rtclient_drain_t2h(struct ane_rtclient *ane,
					   unsigned int channel)
{
	const struct ane_t6021_chman_static *c = &ane_t6021_chman_layout[channel];
	unsigned int n = 0, slot_i = ane->legacy_cmd_cursor[channel];
	void __iomem *ipi = ane->engine + ANE_IPI_OFF;
	unsigned int finished = 0;

	if (!ane->fw || !ane->fw->boot_ipc)
		return 0;
	while (n < c->size) {
		u64 *slot = ane->fw->boot_ipc + c->off + (size_t)slot_i * 64;
		u64 hdr = READ_ONCE(slot[0]), len;

		if (hdr & 1)
			break;
		dma_rmb();
		len = READ_ONCE(slot[1]);
		dev_dbg(ane->dev, "T2H ch=%s slot=%u hdr=%016llx len=%#llx\n",
			 c->name, slot_i, hdr, len);
		if (channel == 6 && len >= ANE_T2H_CALL_STATE_OFF + 4) {
			const u8 *ev = ane_rtclient_fw_cpu(ane, hdr,
							   ANE_T2H_CALL_STATE_OFF + 4);

			if (ev &&
			    get_unaligned_le64(ev + ANE_T2H_CALL_COOKIE_OFF) ==
			    ANE_CALL_COOKIE) {
				u32 state = get_unaligned_le32(ev +
							       ANE_T2H_CALL_STATE_OFF);

				if (ane_t6021_tracing)
					ane_t6021_trace_add(ANE_TR_EVENT, state);
				if (state == ANE_T2H_CALL_FINISHED)
					finished++;
			}
		}
		n++;
		WRITE_ONCE(slot[0], hdr | 1);
		dma_wmb();
		writel(BIT(c->bit), ipi);
		slot_i = (slot_i + 1) % c->size;
		ane->legacy_cmd_cursor[channel] = slot_i;
	}
	return finished;
}

/* The completion wait with trace_td on: the same finish-event test with a
 * 20-40 us poll, and one TD-word sample per poll under the PS-word guard
 * (see trace_td). With dyn_pg=1 the PS words are not mapped, so the loop
 * takes no PS or TD sample. */
static int ane_rtclient_call_wait_traced(struct ane_rtclient *ane,
					 unsigned long deadline)
{
	void __iomem *td = ane->engine + ane->soc->trace_td_off;
	void __iomem *ps = dyn_pg ? NULL :
			   ioremap_np(ane->soc->pmu_pa + ane->soc->ps_off,
				      ANE_PMGR_PS_LAST_OFF + 4);
	unsigned int i, gate = ANE_PMGR_PS_LAST_OFF + 8;
	u32 last = U32_MAX, samples = 0;
	int ret = -ETIMEDOUT;

	do {
		if (ane_rtclient_drain_t2h(ane, 6)) {
			ret = 0;
			break;
		}
		if (ps) {
			for (i = 0; i <= ANE_PMGR_PS_LAST_OFF; i += 8)
				if ((readl(ps + i) & 0x3ff) != 0x3ff)
					break;
			if (i > ANE_PMGR_PS_LAST_OFF) {
				u32 w = readl(td);

				samples++;
				if (w != last)
					ane_t6021_trace_add(ANE_TR_TD, w);
				last = w;
			} else if (i != gate) {
				ane_t6021_trace_add(ANE_TR_GATE, i);
			}
			gate = i;
		}
		usleep_range(20, 40);
	} while (time_before(jiffies, deadline));
	if (ret && ane_rtclient_drain_t2h(ane, 6))
		ret = 0;
	ane_t6021_trace_add(ANE_TR_DONE, samples);
	if (ps)
		iounmap(ps);
	return ret;
}

/* Completion wait for one PROCEDURE_CALL: the finish event on IO_T2H
 * (channel 6). The ack, the eight TQ status words and the last-committed
 * TD word (TM +0x20458: the call's nid in bits 23:16 and the index of the
 * last task taken in bits 15:0) all report done once the last task has
 * been dispatched, not when it has run: measured 2026-09-30, Qwen program
 * 20 (20 tasks) showed its last task index 0.22 ms after the ack, posted
 * its finish event 3.5 ms after the ack, and a caller that returned at
 * the first signal read an all-zero output. The finish event is also the
 * output-landed signal, so call_settle_us defaults to 0: measured 2026-10-06,
 * 6000 add calls with new inputs per call each read their own result
 * right after the event, and program 20 and the Parakeet encoder stayed
 * bit-identical (receipts/2026-10-06-t6021-call-settle). Returns 0 when
 * the event arrived, -ETIMEDOUT else. */
static int ane_rtclient_call_wait(struct ane_rtclient *ane,
				  unsigned int timeout_ms)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(timeout_ms);
	ktime_t tight_end = ktime_add_ns(ktime_get(),
					 (u64)call_poll_us * NSEC_PER_USEC);

	if (ane_t6021_tracing)
		return ane_rtclient_call_wait_traced(ane, deadline);

	do {
		if (ane_rtclient_drain_t2h(ane, 6))
			return 0;
		if (call_poll_us && ktime_before(ktime_get(), tight_end))
			usleep_range(1, 2);
		else
			usleep_range(50, 100);
	} while (time_before(jiffies, deadline));
	return ane_rtclient_drain_t2h(ane, 6) ? 0 : -ETIMEDOUT;
}

/* Batched completion reap: wait until `need` finish events have drained
 * in total (*seen carries the count across calls of a batch). Each
 * drain returns every pending slot, so a single drain can cover
 * several calls; the ack of each call is validated by its own slot
 * check afterwards. The poll services the SHAREDMALLOC ring like the
 * sync exchange does inside its ack spin: a firmware allocation ask
 * that sits unanswered while the batch waits would stall it. */
static int ane_rtclient_call_wait_n(struct ane_rtclient *ane,
				    unsigned int timeout_ms,
				    unsigned int *seen, unsigned int need,
				    unsigned int *mcursor)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(timeout_ms);
	int served;

	do {
		*seen += ane_rtclient_drain_t2h(ane, 6);
		if (*seen >= need)
			return 0;
		served = ane_rtclient_malloc_service(ane, mcursor);
		if (served < 0)
			return served;
		usleep_range(50, 100);
	} while (time_before(jiffies, deadline));
	*seen += ane_rtclient_drain_t2h(ane, 6);
	return *seen >= need ? 0 : -ETIMEDOUT;
}

static int ane_rtclient_command(struct ane_rtclient *ane,
						     struct ane_legacy_buffer *command,
						     size_t length, u16 opcode,
						     unsigned int channel,
						     unsigned int timeout_ms)
{
	int ret;

	ane_t6021_tracing = opcode == CSNE_CMD_PROCEDURE_CALL && trace_td &&
			    ane->soc->trace_td_off;
	if (ane_t6021_tracing) {
		ane_t6021_trace->calls++;
		ane_t6021_trace_add(ANE_TR_CALL, 0);
	}
	/* Producer contract hot path (ane_stats.h): record submit at
	 * command enqueue, completion after the call returns, one
	 * begin/complete pair per engine submission. Only
	 * CSNE_CMD_PROCEDURE_CALL is engine work; the control-plane
	 * exchanges that ride this function (LOAD_PROGRAM,
	 * CREATE_PROCESS, CH_PROPERTY_WRITE, CONFIG_GET) are not
	 * counted, so jobs matches the engine calls the workload made.
	 * The T6021 path can run concurrently (MBI per-channel rings),
	 * so overlapping calls share a busy period and busy_ns is the
	 * union of the submit-to-completion windows. tmst is 0 (no
	 * host TM on T6021; documented in the file header line).
	 * tasks = 1 (one call per submission); rc = ret. */
	uint64_t stats_ticket = 0;
	uint64_t stats_submit_ns = 0;
	bool stats_call = stats && opcode == CSNE_CMD_PROCEDURE_CALL;

	if (stats_call) {
		stats_submit_ns = ktime_get_ns();
		stats_ticket = ane_stats_begin(&ane->fw->stats_ctrs,
					       &ane->fw->stats_ring,
					       stats_submit_ns, 1u, 0u);
	}
	ret = ane_rtclient_legacy_exchange(ane, command, length, opcode,
					   channel, timeout_ms);
	if (ret) {
		ane_t6021_tracing = false;
		if (stats_call)
			ane_stats_complete(&ane->fw->stats_ctrs,
					   &ane->fw->stats_ring, stats_ticket,
					   ktime_get_ns(),
					   (uint32_t)ret, 0ull);
		dev_info(ane->dev, "EXCH op=%#x failed %d (fw allocs %u, %zu bytes)\n",
			 opcode, ret, ane->legacy_allocated, ane->legacy_bytes);
		atomic_set(&ane_t6021_quarantined, 1);
		return ret;
	}
	if (opcode == CSNE_CMD_PROCEDURE_CALL) {
		if (ane_t6021_tracing)
			ane_t6021_trace_add(ANE_TR_ACK, 0);
		ret = ane_rtclient_call_wait(ane, timeout_ms);
		ane_t6021_tracing = false;
		if (!ret && call_settle_us)
			usleep_range(call_settle_us, call_settle_us + 100);
		if (ret) {
			if (stats_call)
				ane_stats_complete(&ane->fw->stats_ctrs,
						   &ane->fw->stats_ring,
						   stats_ticket,
						   ktime_get_ns(),
						   (uint32_t)ret, 0ull);
			dev_err(ane->dev,
				"call completion wait failed %d: no finish event in %u ms\n",
				ret, timeout_ms);
			atomic_set(&ane_t6021_quarantined, 1);
			return ret;
		}
	}
	if (stats_call)
		ane_stats_complete(&ane->fw->stats_ctrs,
				   &ane->fw->stats_ring, stats_ticket,
				   ktime_get_ns(), 0u, 0ull);
	/* The fw talks back on the target-to-host rings (fwlog, perf);
	 * hand those slots back so the rings never fill (the sequencer
	 * did this per step; same ack, channels 4 and 6). */
	ane_rtclient_drain_t2h(ane, 4);
	ane_rtclient_drain_t2h(ane, 6);
	/* BOs are dma_alloc_coherent memory mapped write-combined for the
	 * CPU, so no cache maintenance is needed on either side. */
	return 0;
}

/* ---- LOAD / CREATE / CALL wrappers ---- */

/* The firmware's program table holds 256 entries: measured 2026-09-29, the
 * 257th LOAD_PROGRAM on one boot answered with a protocol error and
 * quarantined the device. Two loads of byte-identical sections therefore
 * share one firmware program and one process. The key is SHA-256 over
 * every section's id, size and bytes. PROG_LOOKUP lets any client of this
 * device learn whether such a digest is loaded and reuse its program
 * identity: a same-uid single-tenant lab scope, NOT tenant isolation.
 *
 * Each file holds a reference on every program it loaded or looked up
 * (ane_t6021_progtab.h). EXEC and PROC_CREATE refuse a program the file
 * holds no reference on, so a program cannot be unloaded under a client.
 * When the last file closes, the firmware is told to terminate the
 * program's process and destroy the program (selene 13.5: commands 0x203
 * and 0x201, see ane_t6021_prog_unload_op), and only after both were
 * acknowledged are the section buffers given back. Protected by
 * ane_t6021_fw_lock. */
static struct ane_t6021_progtab ane_t6021_progtab;

static bool unload_on_close = true;
module_param(unload_on_close, bool, 0644);
MODULE_PARM_DESC(unload_on_close,
		 "Unload a firmware program and free its section buffers when the last file that loaded or looked it up closes (default 1). 0 keeps every program loaded until reboot, the behaviour before unload existed. Six decode sessions in a row passed on an M2 with the default; two earlier runs failed on the firmware's free request and on the table of firmware buffers, both fixed");

static struct ane_t6021_prog *ane_t6021_prog_find(const u8 *digest)
{
	return ane_t6021_progtab_find(&ane_t6021_progtab, digest);
}

static struct ane_t6021_prog *ane_t6021_prog_by_id(u32 prog_id)
{
	return ane_t6021_progtab_by_id(&ane_t6021_progtab, prog_id);
}

/* Firmware side of an unload: terminate the program's process (0x203), then destroy the program (0x201). The firmware acknowledges both with a zero status;
 * a program with a process still attached would make it halt, which is why the process goes first. After each command, wait for the firmware to give back
 * the buffers it asked for while the program ran (ane_rtclient_unload_wait), so the unload lasts as long as the firmware's teardown and has no fixed
 * minimum. A failure or timeout of a command leaves the program HELD (and the device quarantined by the command path). Caller holds ane_t6021_fw_lock. */
static int ane_t6021_prog_unload_fw(struct ane_rtclient *ane, struct ane_t6021_prog *p)
{
	struct ane_legacy_buffer *command;
	int ret;

	if (!ane || !ane->cmd_buf || atomic_read(&ane_t6021_quarantined))
		return -ENODEV;
	command = ane->cmd_buf;
	if (p->proc_id != U32_MAX) {
		memset(command->cpu, 0, SZ_16K);
		*(u32 *)((u8 *)command->cpu + 0x08) = cpu_to_le32(p->prog_id);
		*(u32 *)((u8 *)command->cpu + 0x0c) = cpu_to_le32(p->proc_id);
		ret = ane_rtclient_command(ane, command, 0x10, CSNE_CMD_TERMINATE_PROCESS, 1, 3000);
		if (!ret)
			ret = ane_rtclient_unload_wait(ane, p, 100, "terminate");	/* the FREE of the l2 spill buffers lands after the acknowledgement */
		if (ret) {
			atomic_set(&ane_t6021_quarantined, 1);
			return ret;
		}
	}
	memset(command->cpu, 0, SZ_16K);
	*(u32 *)((u8 *)command->cpu + 0x08) = cpu_to_le32(p->prog_id);
	ret = ane_rtclient_command(ane, command, 0x0c, CSNE_CMD_DESTROY_PROGRAM, 1, 3000);
	if (!ret)
		/* The firmware keeps writing into the program's memory until its FREE is answered: on the 2026-11-10 M2 storm a FREE of a 475136-byte
		 * l2-spill buffer sat unanswered for minutes after a program closed, and the firmware wrote into unmapped tiles (DART NO-PTE burst). */
		ret = ane_rtclient_unload_wait(ane, p, 500, "destroy");
	if (ret)
		atomic_set(&ane_t6021_quarantined, 1);
	return ret;
}

static int ane_t6021_prog_unload_op(void *ctx, struct ane_t6021_prog *p)
{
	struct ane_rtclient *ane = ctx;
	ktime_t t0 = ktime_get();
	int ret = ane_t6021_prog_unload_fw(ane, p);

	if (ane)
		dev_dbg(ane->dev, "program %u: unload result %d in %lld us\n", p->prog_id, ret, ktime_us_delta(ktime_get(), t0));
	return ret;
}

/* The firmware dropped the program: give its section buffers back. A BO that no other loaded program uses stops being a firmware BO (an io
 * BO flag keeps it one), and the reference the program held goes, so the last put frees or parks it by the usual rule. */
static void ane_t6021_prog_release_op(void *ctx, struct ane_t6021_prog *p)
{
	unsigned int i;

	(void)ctx;
	mutex_lock(&ane_t6021_bo_lock);
	for (i = 0; i < ANE_T6021_PROG_SECS; i++) {
		struct ane_t6021_bo *bo = p->sec[i];

		if (!bo)
			continue;
		if (!--bo->prog_refs) {
			bo->fw_program = false;
			bo->fw_ref = bo->fw_io;
		}
		kref_put(&bo->refcount, ane_t6021_bo_release);
	}
	mutex_unlock(&ane_t6021_bo_lock);
}

static const struct ane_t6021_progtab_ops ane_t6021_progtab_ops = {
	.unload = ane_t6021_prog_unload_op,
	.release = ane_t6021_prog_release_op,
};

/* Build a LOAD_PROGRAM (0x200) message in a kernel-owned buffer. The
 * section bytes live in the BOs the user supplied (section_ptr), the
 * generic binds (bufferId, bo_handle, size) patch the generic section
 * at iova +0x20 / +0x28 once the BO is copied. Returns 0 with
 * *prog_id set on success. */
static int ane_rtclient_load_program(struct ane_rtclient *ane,
				     struct drm_file *file,
				     const struct drm_ane_prog_load *user,
				     __u32 *prog_id)
{
	struct drm_ane_section *sections;
	struct drm_ane_generic_bind *binds;
	struct ane_legacy_buffer *command;
	struct ane_t6021_fd *fd = file->driver_priv;
	struct ane_t6021_prog *cached;
	struct ane_t6021_bo *secs[ANE_T6021_PROG_SECS] = { NULL };
	struct ane_t6021_bo *bos[ANE_T6021_LOAD_SEC_COUNT];
	u8 digest[SHA256_DIGEST_SIZE];
	size_t binds_size;
	int ret, i, j;

	if (user->section_count < 1 ||
	    user->section_count > ANE_T6021_LOAD_SEC_COUNT ||
	    user->generic_count > ANE_M2_MAX_BINDS || !fd)
		return -EINVAL;

	sections = kmalloc_array(user->section_count, sizeof(*sections),
				GFP_KERNEL);
	binds = kmalloc_array(user->generic_count, sizeof(*binds),
			      GFP_KERNEL);
	if (!sections || !binds) {
		ret = -ENOMEM;
		goto out;
	}
	if (copy_from_user(sections,
			   u64_to_user_ptr(user->sections_ptr),
			   user->section_count * sizeof(*sections))) {
		ret = -EFAULT;
		goto out;
	}
	binds_size = user->generic_count * sizeof(*binds);
	if (binds_size && copy_from_user(binds,
					u64_to_user_ptr(user->generic_ptr),
					binds_size)) {
		ret = -EFAULT;
		goto out;
	}

	/* Lab contract: the record slot IS the section identity (slot =
	 * id - 1; tdprop id 7 lands at slot 6 and slot 5 stays empty,
	 * exactly the proven add-path image). Reject out-of-range and
	 * duplicate ids before building the wire image. */
	for (i = 0; i < user->section_count; i++) {
		if (sections[i].id < 1 ||
		    sections[i].id > ANE_T6021_LOAD_SEC_COUNT) {
			ret = -EINVAL;
			goto out;
		}
		for (j = i + 1; j < user->section_count; j++) {
			if (sections[i].id == sections[j].id) {
				ret = -EINVAL;
				goto out;
			}
		}
	}

	/* Identical sections share one firmware program (see the table).
	 * A constant section can reach 20 MiB (the H14 (K,N)=(2048,5120)
	 * matvec), so feed the hash in ANE_T6021_BO_HASH_CHUNK-sized slices
	 * under bo_lock: a single sha256_update of a 20 MiB buffer would
	 * rely on a 20 MiB stack argument list and has no upper bound on
	 * the chunk that the BO could supply. */
	{
		struct sha256_ctx sha;
		void *scratch;

		sha256_init(&sha);
		scratch = kvmalloc(ANE_T6021_BO_HASH_CHUNK, GFP_KERNEL);
		if (!scratch) {
			ret = -ENOMEM;
			goto out;
		}
		for (i = 0; i < user->section_count; i++) {
			struct ane_t6021_bo *bo = NULL, *b;
			u64 hdr[2] = { sections[i].id, sections[i].size };
			size_t left;

			mutex_lock(&ane_t6021_bo_lock);
			list_for_each_entry(b, &fd->bos, pool.node) {
				if (b->handle == sections[i].bo_handle) {
					bo = b;
					break;
				}
			}
			if (!bo || sections[i].size > bo->size ||
			    sections[i].offset > bo->size - sections[i].size) {
				mutex_unlock(&ane_t6021_bo_lock);
				kvfree(scratch);
				ret = -EINVAL;
				goto out;
			}
			sha256_update(&sha, (const u8 *)hdr, sizeof(hdr));
			left = sections[i].size;
			while (left) {
				size_t n = min(left, (size_t)ANE_T6021_BO_HASH_CHUNK);

				memcpy(scratch, (const u8 *)bo->cpu +
				       sections[i].offset +
				       (sections[i].size - left), n);
				sha256_update(&sha, scratch, n);
				left -= n;
			}
			mutex_unlock(&ane_t6021_bo_lock);
		}
		kvfree(scratch);
		sha256_final(&sha, digest);
	}
	cached = ane_t6021_prog_find(digest);
	if (cached) {
		if (!ane_t6021_fdprogs_ref(&fd->progs, cached)) {
			ret = -ENOSPC;
			goto out;
		}
		*prog_id = cached->prog_id;
		ret = 0;
		goto out;
	}
	if (!ane_t6021_progtab_has_room(&ane_t6021_progtab)) {
		ret = -ENOSPC;
		goto out;
	}

	command = ane->cmd_buf;
	if (!command) {
		ret = -ENODEV;
		goto out;
	}
	memset(command->cpu, 0, SZ_16K);
	/* One 0x30-byte section record per supplied section, placed at
	 * its IDENTITY slot: slot = id - 1 (tdprop id 7 lands at slot
	 * 6, slot 5 stays empty — exactly the proven add-path image:
	 * six populated records, ids 1,2,3,4,5 then 7). Unsupplied
	 * slots stay zero-filled (flags = 0). flags bit0 = 1, id at
	 * +0x04, iova at +0x18, size at +0x20.
	 *
	 * BO_FREE does not take fw_lock, so a section the hash pass saw
	 * can be gone now. Resolve every section before pinning any: a
	 * reference taken for an earlier section and then abandoned on
	 * -EINVAL would hold that buffer forever, though no doorbell
	 * ever published its IOVA. */
	mutex_lock(&ane_t6021_bo_lock);
	for (i = 0; i < user->section_count; i++) {
		struct ane_t6021_bo *b;

		bos[i] = NULL;
		list_for_each_entry(b, &fd->bos, pool.node) {
			if (b->handle == sections[i].bo_handle) {
				bos[i] = b;
				break;
			}
		}
		if (!bos[i] || sections[i].size > bos[i]->size ||
		    sections[i].offset > bos[i]->size - sections[i].size) {
			mutex_unlock(&ane_t6021_bo_lock);
			ret = -EINVAL;
			goto out;
		}
	}
	for (i = 0; i < user->section_count; i++) {
		struct ane_t6021_bo *bo = bos[i];
		u64 slot_base, iova;
		u8 *cmd = command->cpu;

		/* The IOVA below is about to be published to the
		 * firmware, so mark the BO before the exchange: the fw
		 * may read the section any time after the doorbell
		 * rings, including during a timeout. */
		bo->fw_ref = true;
		bo->fw_program = true;
		/* The program keeps its own reference on the section buffer, so it outlives the file that supplied it. It is
		 * taken here, before the exchange, because the buffer may not go away once the firmware can read it. On any
		 * failure from here the reference is never given back and the buffer stays held. */
		kref_get(&bo->refcount);
		bo->prog_refs++;
		secs[sections[i].id - 1] = bo;
		iova = bo->dma + sections[i].offset;

		slot_base = 0x8 + (u64)(sections[i].id - 1) * 0x30;
		*(u32 *)(cmd + slot_base + 0x00) = cpu_to_le32(1);
		*(u32 *)(cmd + slot_base + 0x04) =
			cpu_to_le32(sections[i].id);
		*(u64 *)(cmd + slot_base + 0x18) = cpu_to_le64(iova);
		*(u64 *)(cmd + slot_base + 0x20) =
			cpu_to_le64(sections[i].size);
	}
	mutex_unlock(&ane_t6021_bo_lock);
	/* Generic binds are accepted for ABI compatibility and unused:
	 * the LOAD record already carries iova + size, and the generic
	 * section image is prepared by userspace (the proven add path
	 * ships it inside the section bytes, generic.bin). */

	/* ProgramId placeholder; the firmware writes the assigned id
	 * back at +0x1b8. */
	{
		u8 *cmd = command->cpu;

		*(u32 *)(cmd + 0x1b8) = cpu_to_le32(U32_MAX);
	}

	/* The proven add-path LOAD command is 0x1C0 bytes: the nine
	 * 0x30 records end at 0x1b8, ProgramId at +0x1b8, 8 bytes of
	 * zero tail. sizeof(struct ane_csne_cmd_load_program) is only
	 * 0x1b8, so the length is pinned here (h14_seq_first_add.py
	 * load_step). */
	BUILD_BUG_ON(sizeof(struct ane_csne_cmd_load_program) != 0x1b8);
	ane->legacy_owner = ANE_LEGTAB_PENDING;
	ret = ane_rtclient_command(ane, command,
						       0x1c0,
						       CSNE_CMD_LOAD_PROGRAM,
						       1, 5000);
	ane->legacy_owner = ANE_LEGTAB_NO_OWNER;
	if (!ret) {
		u8 *cmd = command->cpu;

		*prog_id = le32_to_cpu(*(u32 *)(cmd + 0x1b8));
		if (*prog_id == U32_MAX) {
			ret = -EPROTO;
			goto out;
		}
		{
			struct ane_t6021_prog *np = ane_t6021_progtab_add(&ane_t6021_progtab, digest, *prog_id);
			unsigned int k;

			/* has_room was checked before the exchange and the lock is held, so the slot exists */
			if (WARN_ON(!np)) {
				ret = -ENOSPC;
				goto out;
			}
			for (k = 0; k < ANE_T6021_PROG_SECS; k++)
				np->sec[k] = secs[k];
			if (!ane_t6021_fdprogs_ref(&fd->progs, np))
				ret = -ENOSPC;
		}
	}

out:
	/* The buffers the firmware asked for during the LOAD belong to the program once it has an id; after a failed LOAD nobody waits for them. */
	ane_legtab_restamp(ane->legacy_buffers, ane->legacy_allocated, ANE_LEGTAB_PENDING, ret ? ANE_LEGTAB_NO_OWNER : *prog_id + 1);
	kfree(sections);
	kfree(binds);
	return ret;
}

static int ane_rtclient_create_process(struct ane_rtclient *ane,
				       __u32 prog_id, __u32 *proc_id)
{
	struct ane_legacy_buffer *command;
	struct ane_t6021_prog *prog = ane_t6021_prog_by_id(prog_id);
	int ret;

	if (!prog)
		return -ENOENT;
	if (prog->proc_id != U32_MAX) {
		*proc_id = prog->proc_id;
		return 0;
	}
	command = ane->cmd_buf;
	if (!command)
		return -ENODEV;
	memset(command->cpu, 0, SZ_16K);
	{
		u8 *cmd = command->cpu;

		*(u32 *)(cmd + 0x08) = cpu_to_le32(prog_id);
		*(u32 *)(cmd + 0x0c) = cpu_to_le32(U32_MAX);
	}
	ane->legacy_owner = prog_id + 1;
	ret = ane_rtclient_command(ane, command, 0x10,
						       CSNE_CMD_CREATE_PROCESS,
						       1, 3000);
	ane->legacy_owner = ANE_LEGTAB_NO_OWNER;
	if (!ret) {
		u8 *cmd = command->cpu;

		*proc_id = le32_to_cpu(*(u32 *)(cmd + 0x0c));
		if (*proc_id == U32_MAX)
			ret = -EPROTO;
		else
			prog->proc_id = *proc_id;
	}
	return ret;
}

/* Build one PROCEDURE_CALL command buffer for `user`'s binds. Used by
 * the single-call path (into ane->cmd_buf) and by the batched path
 * (into one buffer per call). */
static int ane_rtclient_build_call_cmd(struct ane_rtclient *ane,
				       struct drm_file *file,
				       struct ane_legacy_buffer *command,
				       const struct drm_ane_exec *user,
				       const struct drm_ane_exec_io *ios)
{
	struct ane_t6021_fd *fd = file->driver_priv;
	u8 *cmd = command->cpu;
	int ret = 0, i;

	memset(command->cpu, 0, SZ_16K);
	*(u32 *)(cmd + 0x08) = cpu_to_le32(user->prog_id);
	*(u32 *)(cmd + 0x0c) = cpu_to_le32(user->proc_id);
	*(u64 *)(cmd + 0x10) = cpu_to_le64(0);
	*(u32 *)(cmd + 0x18) = cpu_to_le32(user->priority);
	*(u64 *)(cmd + 0x20) = cpu_to_le64(ANE_CALL_COOKIE);
	*(u32 *)(cmd + 0x28) = cpu_to_le32(user->count);
	for (i = 0; i < user->count; i++) {
		struct ane_t6021_bo *bo = NULL, *b;
		u64 slot_base = 0x60 + (u64)i * 0x30;
		u64 iova;

		mutex_lock(&ane_t6021_bo_lock);
		list_for_each_entry(b, &fd->bos, pool.node) {
			if (b->handle == ios[i].bo_handle) {
				bo = b;
				break;
			}
		}
		if (!bo || ios[i].size > bo->size) {
			mutex_unlock(&ane_t6021_bo_lock);
			return -EINVAL;
		}
		/* The IOVA below is about to be published to the
		 * firmware, so mark the BO before the exchange.
		 * Under bo_lock the handle reference cannot go
		 * away, so no kref is needed here. */
		bo->fw_ref = true;
		bo->fw_io = true;
		iova = bo->dma;
		mutex_unlock(&ane_t6021_bo_lock);
		*(u32 *)(cmd + slot_base + 0x00) = cpu_to_le32(1);
		*(u32 *)(cmd + slot_base + 0x04) =
			cpu_to_le32(ios[i].buffer_id);
		*(u32 *)(cmd + slot_base + 0x08) =
			cpu_to_le32(ios[i].type);
		*(u64 *)(cmd + slot_base + 0x18) =
			cpu_to_le64(iova);
		*(u64 *)(cmd + slot_base + 0x20) =
			cpu_to_le64(ios[i].size);
	}
	/* Drain the CPU write buffers so the input BOs the user
	 * filled through its uncached mapping are in DRAM before
	 * the fw starts reading them. */
	wmb();
	return ret;
}

/* Multi-element PROCEDURE_CALL: post every call back-to-back on the
 * channel-1 IO ring (one slot per call, each pointing at its own
 * command buffer), then reap one finish event per call and validate
 * its ack. The firmware runs its task manager serially, so element
 * k+1 executes after element k; the win is that the host posts and
 * reaps in bulk instead of paying a full exchange-wait-drain round
 * trip per call. elems[k] and elem_ios[k] describe element k (the
 * same-program batch repeats one exec; EXEC_LIST gives each element
 * its own prog_id/proc_id/io set) and the caller may read outputs
 * only after the ioctl returns. A SHAREDMALLOC buffer the firmware
 * asks for while the batch runs stamps to the most recently posted
 * element's program. Under trace_td the EVENT records of a batch
 * carry the batch's last call id; the CALL/ACK pairs stay per call.
 * The batch waits do not take TD/PS samples (the traced single-call
 * wait does); per-task timelines need the sync path. */
static int ane_rtclient_procedure_call_multi(struct ane_rtclient *ane,
					     struct drm_file *file,
					     const struct drm_ane_exec **elems,
					     const struct drm_ane_exec_io **elem_ios,
					     const size_t *elem_cmd_size,
					     unsigned int n)
{
	unsigned int channel = 1, start, cursor, served_cursor, seen = 0;
	unsigned int done = 0, begun = 0, j;
	u64 tickets[ANE_T6021_CALL_BATCH_MAX] = { };
	ktime_t submits[ANE_T6021_CALL_BATCH_MAX];
	struct ane_legacy_buffer *cmd[ANE_T6021_CALL_BATCH_MAX];
	struct ane_t6021_fd *fd = file->driver_priv;
	bool stats_call = stats && ane->fw;
	bool tracing;
	int ret = 0, k;

	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		ret = -ETIMEDOUT;
		goto out;
	}
	if (!ane->cmd_buf || !fd) {
		ret = -ENODEV;
		goto out;
	}
	for (k = 0; k < n; k++) {
		if (!ane_t6021_fdprogs_has(&fd->progs, elems[k]->prog_id)) {
			ret = -ENOENT;
			goto out;
		}
		if (!ane->batch_cmd[k]) {
			ane->legacy_owner = elems[k]->prog_id + 1;
			ret = ane_rtclient_legacy_alloc(ane, SZ_16K);
			if (ret)
				goto out;
			ane->batch_cmd[k] =
				&ane->legacy_buffers[ane->legacy_last -
						     ane->legacy_buffers];
		}
		cmd[k] = ane->batch_cmd[k];
		ret = ane_rtclient_build_call_cmd(ane, file, cmd[k],
						  elems[k], elem_ios[k]);
		if (ret)
			goto out;
	}
	tracing = trace_td && ane->soc->trace_td_off;
	ane_t6021_tracing = tracing;
	start = cursor = ane->legacy_cmd_cursor[channel];
	/* The sync exchange answers any SHAREDMALLOC entry that arrived
	 * since the last command before it posts; so does the batch. */
	ane->legacy_owner = elems[0]->prog_id + 1;
	served_cursor = ane->legacy_malloc_cursor;
	for (j = 0; j < ane_t6021_chman_layout[5].size; j++) {
		int served = ane_rtclient_malloc_service(ane,
							 &served_cursor);

		if (served < 0) {
			ret = served;
			/* Same contract as the sync exchange: a SHAREDMALLOC
			 * answer the ring cannot give leaves the device not
			 * safe to reuse until the module reload door runs. */
			atomic_set(&ane_t6021_quarantined, 1);
			goto out_owner;
		}
		if (!served)
			break;
	}
	for (k = 0; k < n; k++) {
		int slot = ane_rtclient_legacy_post(ane, cmd[k],
						    elem_cmd_size[k],
						    CSNE_CMD_PROCEDURE_CALL,
						    channel, &cursor);

		if (slot < 0) {
			ret = slot;
			/* Same contract as the sync exchange: a posted
			 * slot that never flips or a held slot means
			 * the ring is not what we think. */
			atomic_set(&ane_t6021_quarantined, 1);
			goto out_owner;
		}
		ane->legacy_owner = elems[k]->prog_id + 1;
		if (stats_call) {
			submits[k] = ktime_get_ns();
			tickets[k] = ane_stats_begin(&ane->fw->stats_ctrs,
						     &ane->fw->stats_ring,
						     submits[k], 1u, 0u);
			begun = k + 1;
		}
		if (tracing) {
			ane_t6021_trace->calls++;
			ane_t6021_trace_add(ANE_TR_CALL, 0);
		}
	}
	for (k = 0; k < n; k++) {
		unsigned int timeout_ms = elems[k]->timeout_ms ?
			elems[k]->timeout_ms : 5000;

		ret = ane_rtclient_call_wait_n(ane, timeout_ms, &seen, k + 1,
					       &served_cursor);
		if (ret) {
			/* Same contract as the sync exchange: any failed
			 * wait or SHAREDMALLOC answer leaves posted slots
			 * un-reaped, and the device is not safe to reuse
			 * until the module reload door runs. */
			atomic_set(&ane_t6021_quarantined, 1);
			dev_err(ane->dev,
				"batch call %d completion wait failed %d: %u of %u finish events\n",
				k, ret, seen, n);
			goto out_owner;
		}
		ret = ane_rtclient_legacy_ackok(ane, cmd[k], elem_cmd_size[k],
						CSNE_CMD_PROCEDURE_CALL,
						channel,
						(start + k) %
						ane_t6021_chman_layout[channel].size);
		if (ret) {
			dev_err(ane->dev,
				"batch call %d ack invalid %d\n", k, ret);
			atomic_set(&ane_t6021_quarantined, 1);
			goto out_owner;
		}
		if (tracing)
			ane_t6021_trace_add(ANE_TR_ACK, 0);
		if (stats_call) {
			ane_stats_complete(&ane->fw->stats_ctrs,
					   &ane->fw->stats_ring, tickets[k],
					   ktime_get_ns(), 0u, 0ull);
			done = k + 1;
		}
	}
	if (call_settle_us)
		usleep_range(call_settle_us, call_settle_us + 100);
	ane->legacy_cmd_cursor[channel] = cursor;
	ane_rtclient_drain_t2h(ane, 4);
	ane_rtclient_drain_t2h(ane, 6);
out_owner:
	/* Complete every ticket the failure left open (rc = ret); the
	 * calls that finished normally already carried 0. Begun bounds
	 * this: tickets only exist for posts that actually happened. */
	if (stats_call)
		for (j = done; j < begun; j++)
			ane_stats_complete(&ane->fw->stats_ctrs,
					   &ane->fw->stats_ring, tickets[j],
					   ktime_get_ns(), (u32)ret, 0ull);
	ane->legacy_owner = ANE_LEGTAB_NO_OWNER;
	ane->legacy_malloc_cursor = served_cursor;
out:
	/* A build-loop exit can leave the per-element stamp set; the
	 * owner is only meaningful between a post and its reap. */
	ane->legacy_owner = ANE_LEGTAB_NO_OWNER;
	ane_t6021_tracing = false;
	mutex_unlock(&ane_t6021_fw_lock);
	return ret;
}

/* Batched PROCEDURE_CALL (drm_ane_exec.pad 2..ANE_T6021_CALL_BATCH_MAX):
 * the multi-element core with every element pointing at the one exec.
 * All calls bind the same BOs and the caller may read outputs only
 * after the ioctl returns. */
static int ane_rtclient_procedure_call_batch(struct ane_rtclient *ane,
					     struct drm_file *file,
					     const struct drm_ane_exec *user,
					     const struct drm_ane_exec_io *ios,
					     size_t cmd_size,
					     unsigned int batch)
{
	const struct drm_ane_exec *elems[ANE_T6021_CALL_BATCH_MAX];
	const struct drm_ane_exec_io *elem_ios[ANE_T6021_CALL_BATCH_MAX];
	size_t elem_cmd_size[ANE_T6021_CALL_BATCH_MAX];
	unsigned int k;

	for (k = 0; k < batch; k++) {
		elems[k] = user;
		elem_ios[k] = ios;
		elem_cmd_size[k] = cmd_size;
	}
	return ane_rtclient_procedure_call_multi(ane, file, elems,
						 elem_ios, elem_cmd_size,
						 batch);
}

static int ane_rtclient_procedure_call(struct ane_rtclient *ane,
				       struct drm_file *file,
				       const struct drm_ane_exec *user)
{
	struct drm_ane_exec_io *ios;
	struct ane_legacy_buffer *command;
	struct ane_t6021_fd *fd = file->driver_priv;
	size_t ios_size;
	size_t cmd_size;
	unsigned int batch = user->pad ? user->pad : 1;
	int ret;

	if (user->count < 1 || user->count > ANE_M2_MAX_BINDS ||
	    user->priority < 2 || user->priority > 7 || !fd ||
	    batch > ANE_T6021_CALL_BATCH_MAX)
		return -EINVAL;

	ios_size = (size_t)user->count * sizeof(*ios);
	ios = kmalloc(ios_size, GFP_KERNEL);
	if (!ios)
		return -ENOMEM;
	if (copy_from_user(ios, u64_to_user_ptr(user->io_ptr), ios_size)) {
		kfree(ios);
		return -EFAULT;
	}

	cmd_size = sizeof(struct ane_csne_cmd_procedure_call) +
		   (size_t)user->count * sizeof(struct ane_csne_io_elem);
	if (cmd_size > SZ_16K) {
		kfree(ios);
		return -E2BIG;
	}

	if (batch > 1) {
		ret = ane_rtclient_procedure_call_batch(ane, file, user,
							ios, cmd_size, batch);
		kfree(ios);
		return ret;
	}

	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		kfree(ios);
		return -ETIMEDOUT;
	}
	command = ane->cmd_buf;
	if (!command) {
		mutex_unlock(&ane_t6021_fw_lock);
		kfree(ios);
		return -ENODEV;
	}
	if (!ane_t6021_fdprogs_has(&fd->progs, user->prog_id)) {
		mutex_unlock(&ane_t6021_fw_lock);
		kfree(ios);
		return -ENOENT;
	}
	{
		ane->legacy_owner = user->prog_id + 1;
		ret = ane_rtclient_build_call_cmd(ane, file, command, user,
						  ios);
		if (!ret)
			ret = ane_rtclient_command(ane, command,
						   cmd_size,
						   CSNE_CMD_PROCEDURE_CALL,
						   1,
						   user->timeout_ms ?
						   user->timeout_ms : 5000);
		ane->legacy_owner = ANE_LEGTAB_NO_OWNER;
	}
unlock:
	mutex_unlock(&ane_t6021_fw_lock);
	kfree(ios);
	return ret;
}

/* EXEC_LIST (drm_ane_exec_list): count independent calls on the same
 * post-all/reap-all transport the pad batch uses, but each element is
 * its own exec - this is the CHAIN fast path: the calls of a program
 * chain post back-to-back instead of paying a full exchange-wait-drain
 * round trip per member. All userspace copying happens before the
 * firmware lock so an invalid element never posts a prefix. */
static int ane_rtclient_procedure_call_list(struct ane_rtclient *ane,
					    struct drm_file *file,
					    const struct drm_ane_exec_list *user)
{
	struct drm_ane_exec elems[ANE_T6021_CALL_BATCH_MAX];
	const struct drm_ane_exec *elem_ptr[ANE_T6021_CALL_BATCH_MAX];
	struct drm_ane_exec_io *elem_ios[ANE_T6021_CALL_BATCH_MAX] = { };
	size_t elem_cmd_size[ANE_T6021_CALL_BATCH_MAX];
	int ret = 0, k;

	if (user->count < 1 || user->count > ANE_T6021_CALL_BATCH_MAX ||
	    user->pad)
		return -EINVAL;
	if (copy_from_user(elems, u64_to_user_ptr(user->execs_ptr),
			   (size_t)user->count * sizeof(*elems)))
		return -EFAULT;
	for (k = 0; k < (int)user->count; k++) {
		size_t ios_size;

		if (elems[k].count < 1 || elems[k].count > ANE_M2_MAX_BINDS ||
		    elems[k].priority < 2 || elems[k].priority > 7 ||
		    elems[k].pad > 1) {
			ret = -EINVAL;
			goto out_free;
		}
		ios_size = (size_t)elems[k].count * sizeof(**elem_ios);
		elem_ios[k] = kmalloc(ios_size, GFP_KERNEL);
		if (!elem_ios[k]) {
			ret = -ENOMEM;
			goto out_free;
		}
		if (copy_from_user(elem_ios[k],
				   u64_to_user_ptr(elems[k].io_ptr),
				   ios_size)) {
			ret = -EFAULT;
			goto out_free;
		}
		elem_cmd_size[k] = sizeof(struct ane_csne_cmd_procedure_call) +
				   (size_t)elems[k].count *
				   sizeof(struct ane_csne_io_elem);
		if (elem_cmd_size[k] > SZ_16K) {
			ret = -E2BIG;
			goto out_free;
		}
		elem_ptr[k] = &elems[k];
	}
	ret = ane_rtclient_procedure_call_multi(ane, file, elem_ptr,
						(const struct drm_ane_exec_io **)elem_ios,
						elem_cmd_size, user->count);
out_free:
	for (k = 0; k < (int)user->count; k++)
		kfree(elem_ios[k]);
	return ret;
}

/* ---- DRM accel glue (minimal BO + ioctl table) ---- */

struct ane_t6021_drm {
	struct drm_device drm;
	struct device *dev;
	struct ane_rtclient *ane;
};

static struct ane_t6021_drm *to_ane_t6021_drm(struct drm_device *drm)
{
	return container_of(drm, struct ane_t6021_drm, drm);
}

/* One BO allocation attempt for the retry loop: charge the counter,
 * allocate, check the alignment and firmware-alias contract. Only
 * -ENOMEM and -ENOSPC make the retry loop evict a parked duplicate;
 * -ERANGE (alias overlap) is a contract failure and propagates. */
struct ane_t6021_bo_alloc_ctx {
	struct drm_device *drm;
	struct ane_rtclient *ane;
	u64 size;
	struct ane_t6021_bo *bo_out;
};

static int ane_t6021_bo_alloc_attempt(void *data)
{
	struct ane_t6021_bo_alloc_ctx *c = data;
	struct ane_t6021_bo *bo;

	/* Global coherent-memory accounting. Each BO is 16 KiB-aligned;
	 * a BO whose IOVA reaches the firmware is never freed (held or
	 * pooled), so this bound caps the memory that outlives its
	 * users. */
	if (atomic64_add_return(PAGE_ALIGN(c->size),
				&ane_t6021_bo_total_bytes) >
	    (s64)bo_total_max_mb << 20) {
		atomic64_sub(PAGE_ALIGN(c->size), &ane_t6021_bo_total_bytes);
		return -ENOSPC;
	}
	bo = kzalloc(sizeof(*bo), GFP_KERNEL);
	if (!bo) {
		atomic64_sub(PAGE_ALIGN(c->size), &ane_t6021_bo_total_bytes);
		return -ENOMEM;
	}
	bo->cpu = dma_alloc_coherent(c->drm->dev, c->size, &bo->dma,
				     GFP_KERNEL);
	if (!bo->cpu) {
		atomic64_sub(PAGE_ALIGN(c->size), &ane_t6021_bo_total_bytes);
		kfree(bo);
		return -ENOMEM;
	}
	/* Every fw-visible DMA surface must be 16 KiB aligned and clear
	 * of the firmware entry alias (private notes of 2026-09-20:
	 * the same invariant ane_rtclient_legacy_alloc enforces). */
	if (!IS_ALIGNED(bo->dma, SZ_16K) ||
	    (c->ane->fw && !ane_t6021_fw_alias_iova_ok(c->ane->fw, bo->dma,
						       c->size))) {
		dma_free_coherent(c->drm->dev, c->size, bo->cpu, bo->dma);
		atomic64_sub(PAGE_ALIGN(c->size), &ane_t6021_bo_total_bytes);
		kfree(bo);
		return -ERANGE;
	}
	c->bo_out = bo;
	return 0;
}

static int ane_t6021_bo_init_ioctl(struct drm_device *drm, void *data,
				   struct drm_file *file)
{
	struct drm_ane_bo_init *args = data;
	struct ane_t6021_fd *fd = file->driver_priv;
	struct ane_t6021_pool_ent *ent;
	struct ane_t6021_bo *bo;
	struct ane_t6021_bo_alloc_ctx ac;
	int ret;

	if (args->size == 0 || args->size > ANE_T6021_BO_MAX || !fd)
		return -EINVAL;
	/* A parked BO is already mapped and counted; its old contents
	 * belong to another process, so it is zeroed like a new one. The
	 * dma address comes back unchanged: a repeated load reuses the
	 * same range. */
	ent = ane_t6021_pool_take(&ane_t6021_bo_pool, args->size,
				  atomic_read(&ane_t6021_quarantined));
	bo = ent ? container_of(ent, struct ane_t6021_bo, pool) : NULL;
	if (bo) {
		memset(bo->cpu, 0, PAGE_ALIGN(args->size));
		goto publish;
	}
	/* A failed attempt evicts the oldest parked duplicate (real
	 * free) and retries until nothing budgeted is left, so the pool
	 * is never the reason a BO_INIT fails. */
	ac.drm = drm;
	ac.ane = to_ane_t6021_drm(drm)->ane;
	ac.size = args->size;
	ac.bo_out = NULL;
	ret = ane_t6021_pool_alloc_retry(&ane_t6021_bo_pool,
					 ane_t6021_bo_alloc_attempt, &ac,
					 ane_t6021_pool_release_ent);
	if (ret)
		return ret;
	bo = ac.bo_out;
publish:
	bo->size = args->size;
	bo->owner = fd;
	bo->dev = drm->dev;
	kref_init(&bo->refcount); /* the handle holds this reference */
	mutex_lock(&ane_t6021_bo_lock);
	bo->handle = ane_t6021_next_handle++;
	if (bo->handle == 0)
		bo->handle = ane_t6021_next_handle++;
	list_add_tail(&bo->pool.node, &fd->bos);
	mutex_unlock(&ane_t6021_bo_lock);
	args->handle = bo->handle;
	/* mmap offset = the handle; libane mmaps the fd at exactly this
	 * offset and ane_t6021_mmap resolves the BO from vm_pgoff. */
	args->offset = (u64)bo->handle << PAGE_SHIFT;
	return 0;
}

/* Drop one handle owned by this fd. The kref may keep the memory
 * alive past this call — a user mapping still holds a reference — so
 * the final ane_t6021_bo_release makes the free-or-hold decision. */
static void ane_t6021_bo_drop(struct ane_t6021_bo *bo)
{
	list_del(&bo->pool.node);
	kref_put(&bo->refcount, ane_t6021_bo_release);
}

static int ane_t6021_bo_free_ioctl(struct drm_device *drm, void *data,
				   struct drm_file *file)
{
	struct drm_ane_bo_free *args = data;
	struct ane_t6021_fd *fd = file->driver_priv;
	struct ane_t6021_bo *bo = NULL, *b;

	if (!fd)
		return -ENODEV;
	mutex_lock(&ane_t6021_bo_lock);
	list_for_each_entry(b, &fd->bos, pool.node) {
		if (b->handle == args->handle) {
			bo = b;
			break;
		}
	}
	if (bo)
		ane_t6021_bo_drop(bo);
	mutex_unlock(&ane_t6021_bo_lock);
	return bo ? 0 : -ENOENT;
}

/* Resolve the BO a user mmap names (BO_INIT returned offset = handle
 * << PAGE_SHIFT) and map the coherent buffer cacheably — the device
 * half coheres through the DART (IOMMU_CACHE), so reads after EXEC
 * observe the firmware's writes without extra sync. The mapping takes
 * one BO reference: it survives BO_FREE until the vma is gone. */
static int ane_t6021_mmap(struct file *filp, struct vm_area_struct *vma)
{
	struct drm_file *file = filp->private_data;
	struct ane_t6021_fd *fd = file->driver_priv;
	struct drm_device *drm = file->minor->dev;
	struct ane_t6021_bo *bo = NULL, *b;
	size_t size = vma->vm_end - vma->vm_start;
	u32 handle;
	int ret;

	if (!fd)
		return -ENODEV;
	/* vm_pgoff is the BO_INIT offset in pages: handle << PAGE_SHIFT
	 * >> PAGE_SHIFT == handle. */
	handle = (u32)vma->vm_pgoff;
	if (!handle)
		return -EINVAL;
	mutex_lock(&ane_t6021_bo_lock);
	list_for_each_entry(b, &fd->bos, pool.node) {
		if (b->handle == handle && b->owner == fd) {
			kref_get(&b->refcount);
			bo = b;
			break;
		}
	}
	if (!bo || size > PAGE_ALIGN(bo->size)) {
		mutex_unlock(&ane_t6021_bo_lock);
		if (bo)
			kref_put(&bo->refcount, ane_t6021_bo_release);
		return -ENOENT;
	}
	vma->vm_pgoff = 0;
	ret = dma_mmap_coherent(drm->dev, vma, bo->cpu, bo->dma, size);
	mutex_unlock(&ane_t6021_bo_lock);
	if (ret) {
		kref_put(&bo->refcount, ane_t6021_bo_release);
		return ret;
	}
	/* The vma owns the lookup reference: close (and open on fork)
	 * go through ane_t6021_vm_ops. */
	vma->vm_private_data = bo;
	vma->vm_ops = &ane_t6021_vm_ops;
	return 0;
}

static int ane_t6021_open(struct drm_device *drm, struct drm_file *file)
{
	struct ane_t6021_fd *fd;

	fd = kzalloc(sizeof(*fd), GFP_KERNEL);
	if (!fd)
		return -ENOMEM;
	INIT_LIST_HEAD(&fd->bos);
	file->driver_priv = fd;
	return 0;
}

static void ane_t6021_postclose(struct drm_device *drm, struct drm_file *file)
{
	struct ane_t6021_fd *fd = file->driver_priv;
	struct ane_t6021_bo *bo, *tmp;

	if (!fd)
		return;
	/* Drop this file's program references; a program nobody else holds is unloaded now, before the file's own buffers go. */
	mutex_lock(&ane_t6021_fw_lock);
	ane_t6021_progtab_fd_close(&ane_t6021_progtab, &fd->progs, unload_on_close, &ane_t6021_progtab_ops, to_ane_t6021_drm(drm)->ane);
	mutex_unlock(&ane_t6021_fw_lock);
	mutex_lock(&ane_t6021_bo_lock);
	list_for_each_entry_safe(bo, tmp, &fd->bos, pool.node)
		ane_t6021_bo_drop(bo);
	mutex_unlock(&ane_t6021_bo_lock);
	kfree(fd);
	file->driver_priv = NULL;
}

static int ane_t6021_submit_ioctl(struct drm_device *drm, void *data,
				  struct drm_file *file)
{
	return -ENOTTY; /* ABI 1 SUBMIT is rejected on T6021/M2 */
}

static int ane_t6021_prog_load_ioctl(struct drm_device *drm, void *data,
				     struct drm_file *file)
{
	struct ane_t6021_drm *adrm = to_ane_t6021_drm(drm);
	struct drm_ane_prog_load *args = data;
	int ret;

	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ETIMEDOUT;
	}
	ret = ane_rtclient_load_program(adrm->ane, file, args,
					&args->prog_id_out);
	mutex_unlock(&ane_t6021_fw_lock);
	return ret;
}

/* Firmware perf mode: CSNE_CMD_CH_PROPERTY_WRITE (0x1f), channel 0,
 * property 0x10aa, value 1. It is sent once during power-on, as documented
 * in the perf-mode receipt. The selene 13.5
 * fw routes it to its perf-mode handler. It is a runtime
 * switch (write 1 to /sys/module/ane_t6021/parameters/fw_perf_mode) so
 * its effect on call time can be measured on one boot. Only 1 is
 * accepted: no other value is known to be safe. */
static struct ane_rtclient *ane_t6021_perf_ane;
static bool fw_perf_mode;

static int ane_t6021_perf_mode_set(const char *val,
				   const struct kernel_param *kp)
{
	struct ane_rtclient *ane = READ_ONCE(ane_t6021_perf_ane);
	struct ane_legacy_buffer *command;
	bool on;
	int ret;

	ret = kstrtobool(val, &on);
	if (ret)
		return ret;
	if (!on || fw_perf_mode)
		return on ? 0 : -EINVAL;
	if (!ane)
		return -ENODEV;
	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ETIMEDOUT;
	}
	command = ane->cmd_buf;
	if (!command) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ENODEV;
	}
	memset(command->cpu, 0, SZ_16K);
	*(u32 *)((u8 *)command->cpu + 0x08) = cpu_to_le32(0);
	*(u32 *)((u8 *)command->cpu + 0x0c) = cpu_to_le32(0x10aa);
	*(u32 *)((u8 *)command->cpu + 0x10) = cpu_to_le32(1);
	ret = ane_rtclient_command(ane, command, 0x14, 0x001f, 1, 3000);
	if (!ret) {
		fw_perf_mode = true;
		dev_info(ane->dev, "fw perf mode set (property 0x10aa = 1)\n");
	}
	mutex_unlock(&ane_t6021_fw_lock);
	return ret;
}

static const struct kernel_param_ops ane_t6021_perf_mode_ops = {
	.set = ane_t6021_perf_mode_set,
	.get = param_get_bool,
};
module_param_cb(fw_perf_mode, &ane_t6021_perf_mode_ops, &fw_perf_mode, 0644);
MODULE_PARM_DESC(fw_perf_mode,
		 "Write 1 once to send CH_PROPERTY_WRITE 0x10aa = 1 (fw perf mode); reads back whether it was sent");

/* dyn_pg=1, once at probe after CONFIG_GET: CSNE_CMD_SET_DYNAMIC_POWERGATE
 * on channel 1, the u32 value 1 at +0x08, 0x0c bytes. The selene 13.5
 * handler (0x28178, image sha256 a9c4b771...) passes the low byte to
 * setDynamicPowerGate, which switches the gate on and powers the islands
 * down when no job runs. Decode: omarchy-ane 8cae3ad,
 * receipts/2026-10-03-t6021-powerdown. */
static int ane_t6021_dyn_pg_on(struct ane_rtclient *ane)
{
	struct ane_legacy_buffer *command = ane->cmd_buf;
	int ret;

	mutex_lock(&ane_t6021_fw_lock);
	memset(command->cpu, 0, SZ_16K);
	*(u32 *)((u8 *)command->cpu + 0x08) = cpu_to_le32(1);
	ret = ane_rtclient_command(ane, command, 0x0c,
				   CSNE_CMD_SET_DYNAMIC_POWERGATE, 1, 3000);
	mutex_unlock(&ane_t6021_fw_lock);
	if (ret)
		dev_err(ane->dev,
			"dyn_pg: SET_DYNAMIC_POWERGATE failed %d; device quarantined\n",
			ret);
	else
		dev_info(ane->dev,
			 "dyn_pg: firmware dynamic power gating on (SET_DYNAMIC_POWERGATE = 1)\n");
	return ret;
}

static int ane_t6021_prog_lookup_ioctl(struct drm_device *drm, void *data,
				       struct drm_file *file)
{
	struct drm_ane_prog_lookup *args = data;
	struct ane_rtclient *ane = to_ane_t6021_drm(drm)->ane;
	struct ane_t6021_prog *prog;
	u8 digest[SHA256_DIGEST_SIZE];

	if (!ane || args->pad || args->digest_len != SHA256_DIGEST_SIZE)
		return -EINVAL;
	if (copy_from_user(digest, u64_to_user_ptr(args->digest_ptr),
			   SHA256_DIGEST_SIZE))
		return -EFAULT;
	/* The quarantine check runs INSIDE the fw lock: the lock is what
	 * serializes lookup against a command that times out and
	 * quarantines the device, so eligibility can never be published
	 * across a quarantine (w7K review of aef7381). The quarantined
	 * firmware is the same firmware that would refuse the load. */
	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ENODEV;
	}
	prog = ane_t6021_prog_find(digest);
	/* The identity returned here is for this file to use, so the file holds a reference on the program until it closes: the program
	 * is unloaded when the last such file is gone. */
	if (prog && !ane_t6021_fdprogs_ref(&((struct ane_t6021_fd *)file->driver_priv)->progs, prog)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ENOSPC;
	}
	args->found_out = prog ? 1 : 0;
	args->prog_id_out = prog ? prog->prog_id : 0;
	mutex_unlock(&ane_t6021_fw_lock);
	return 0;
}

/* DRM_ANE_PROG_RELEASE: the file drops its own reference on a program it
 * loaded or looked up. The unload paths stay the owner-voluntary ones (this
 * drop when it is the last reference, and file close); a program is never
 * unloaded under a client that still holds a reference. The quarantine and
 * lock discipline match the lookup path: the unload runs inside the fw lock
 * that serializes it against a quarantining command. */
static int ane_t6021_prog_release_ioctl(struct drm_device *drm, void *data,
					struct drm_file *file)
{
	struct drm_ane_prog_release *args = data;
	struct ane_rtclient *ane = to_ane_t6021_drm(drm)->ane;
	struct ane_t6021_fd *fd = file->driver_priv;
	int ret;

	if (!ane || !fd || args->pad)
		return -EINVAL;
	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ENODEV;
	}
	ret = ane_t6021_progtab_release_ref(&ane_t6021_progtab, &fd->progs,
					    args->prog_id, unload_on_close,
					    &ane_t6021_progtab_ops, ane);
	mutex_unlock(&ane_t6021_fw_lock);
	if (ret < 0)
		return ret;
	args->held_out = (unsigned int)ret;	/* 1 when the program ended HELD */
	return 0;
}

static int ane_t6021_proc_create_ioctl(struct drm_device *drm, void *data,
				       struct drm_file *file)
{
	struct ane_t6021_drm *adrm = to_ane_t6021_drm(drm);
	struct drm_ane_proc_create *args = data;
	int ret;

	mutex_lock(&ane_t6021_fw_lock);
	if (atomic_read(&ane_t6021_quarantined)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ETIMEDOUT;
	}
	args->proc_id_out = 0;
	if (!file->driver_priv || !ane_t6021_fdprogs_has(&((struct ane_t6021_fd *)file->driver_priv)->progs, args->prog_id)) {
		mutex_unlock(&ane_t6021_fw_lock);
		return -ENOENT;
	}
	ret = ane_rtclient_create_process(adrm->ane, args->prog_id,
					  &args->proc_id_out);
	mutex_unlock(&ane_t6021_fw_lock);
	return ret;
}

static int ane_t6021_exec_ioctl(struct drm_device *drm, void *data,
				struct drm_file *file)
{
	struct ane_t6021_drm *adrm = to_ane_t6021_drm(drm);
	struct drm_ane_exec *args = data;

	return ane_rtclient_procedure_call(adrm->ane, file, args);
}

static int ane_t6021_exec_list_ioctl(struct drm_device *drm, void *data,
				     struct drm_file *file)
{
	struct ane_t6021_drm *adrm = to_ane_t6021_drm(drm);
	struct drm_ane_exec_list *args = data;

	return ane_rtclient_procedure_call_list(adrm->ane, file, args);
}

static const struct drm_ioctl_desc ane_t6021_ioctls[] = {
	DRM_IOCTL_DEF_DRV(ANE_BO_INIT, ane_t6021_bo_init_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_BO_FREE, ane_t6021_bo_free_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_SUBMIT, ane_t6021_submit_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_PROG_LOAD, ane_t6021_prog_load_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_PROC_CREATE, ane_t6021_proc_create_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_EXEC, ane_t6021_exec_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_EXEC_LIST, ane_t6021_exec_list_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_PROG_LOOKUP, ane_t6021_prog_lookup_ioctl, 0),
	DRM_IOCTL_DEF_DRV(ANE_PROG_RELEASE, ane_t6021_prog_release_ioctl, 0),
};

/* Driver fops: the accel-core entry points plus our BO mmap (the core
 * default maps only GEM objects; this driver keeps its own BO table,
 * so .mmap resolves the handle from BO_INIT's returned offset). */
static const struct file_operations ane_t6021_fops = {
	.owner = THIS_MODULE,
	.fop_flags = FOP_UNSIGNED_OFFSET,
	.open = accel_open,
	.release = drm_release,
	.unlocked_ioctl = drm_ioctl,
	.compat_ioctl = drm_compat_ioctl,
	.poll = drm_poll,
	.read = drm_read,
	.llseek = noop_llseek,
	.mmap = ane_t6021_mmap,
};

/* Version reported through DRM_IOCTL_VERSION: ABI 2 (T6021).
 * DRIVER_COMPUTE_ACCEL puts the node at /dev/accel/accelN. */
static const struct drm_driver ane_t6021_drm_driver = {
	.driver_features = DRIVER_GEM | DRIVER_COMPUTE_ACCEL,
	.open = ane_t6021_open,
	.postclose = ane_t6021_postclose,
	.ioctls = ane_t6021_ioctls,
	.num_ioctls = ARRAY_SIZE(ane_t6021_ioctls),
	.fops = &ane_t6021_fops,
	.major = ANE_ABI_M2_MAJOR,
	.minor = 0,
	.name = "ane",
	.desc = "Apple Neural Engine (T6021/M2)",
};

/* ---- RTKit ops (kept on the boot path; the legacy ChMan transport
 * is used by the ioctls once probe confirms legacy_only / chman_ok). */

static void ane_rtclient_recv(void *cookie, u8 ep, u64 message)
{
	struct ane_rtclient *ane = cookie;

	dev_dbg(ane->dev,
		"rtkit app msg: ep=%#x msg=%016llx\n", ep, message);
}

static void ane_rtclient_crashed(void *cookie, const void *crashlog,
				 size_t size)
{
	struct ane_rtclient *ane = cookie;

	dev_err(ane->dev, "rtkit: coprocessor crashed (crashlog %zu bytes)\n",
		size);
	print_hex_dump(KERN_ERR, "ANE crashlog: ", DUMP_PREFIX_OFFSET, 16, 1,
		       crashlog, min_t(size_t, size, 256), false);
}

static int ane_rtclient_shmem_setup(void *cookie,
				    struct apple_rtkit_shmem *bfr)
{
	struct ane_rtclient *ane = cookie;

	if (bfr->iova) {
		dev_warn(ane->dev,
			 "rtkit: fw-provided shmem iova=%pad size=%#zx — refused\n",
			 &bfr->iova, bfr->size);
		return -EINVAL;
	}
	bfr->buffer = dma_alloc_coherent(ane->dev, bfr->size, &bfr->iova,
					 GFP_KERNEL);
	if (!bfr->buffer)
		return -ENOMEM;
	if (ane->fw && !ane_t6021_fw_alias_iova_ok(ane->fw, bfr->iova,
						   bfr->size)) {
		dev_err(ane->dev,
			"rtkit: shmem grant %pad+%#zx overlaps the fw alias — refusing\n",
			&bfr->iova, bfr->size);
		dma_free_coherent(ane->dev, bfr->size, bfr->buffer, bfr->iova);
		bfr->buffer = NULL;
		return -EBUSY;
	}
	return 0;
}

static void ane_rtclient_shmem_destroy(void *cookie,
				       struct apple_rtkit_shmem *bfr)
{
	struct ane_rtclient *ane = cookie;

	if (!bfr->buffer)
		return;
	if (ane->held) {
		dev_warn(ane->dev,
			 "rtkit: shmem %pad HELD (CPU started) — not freed\n",
			 &bfr->iova);
		return;
	}
	dma_free_coherent(ane->dev, bfr->size, bfr->buffer, bfr->iova);
}

static const struct apple_rtkit_ops ane_rtclient_rtkit_ops = {
	.crashed = ane_rtclient_crashed,
	.recv_message = ane_rtclient_recv,
	.shmem_setup = ane_rtclient_shmem_setup,
	.shmem_destroy = ane_rtclient_shmem_destroy,
};

/* ---- poll worker: RX fallback while the recv line is unproven ----
 * (lab poll_rx=1). Runs every 10 ms until the handshake completes,
 * then every second while poll_rx stays on. Armed BEFORE the host ack
 * so the fw's HELLO is never missed. */
static void ane_rtclient_post_boot(struct work_struct *w)
{
	struct ane_rtclient *ane =
		container_of(to_delayed_work(w), struct ane_rtclient,
			     poll_work);

	apple_rtkit_poll(ane->rtk);

	if (!ane->boot_done) {
		schedule_delayed_work(&ane->poll_work, msecs_to_jiffies(10));
		return;
	}

	if (poll_rx)
		schedule_delayed_work(&ane->poll_work, HZ);
}

/* STARTEP every fw-announced app endpoint (>= 0x20; the fw mgmt
 * dispatcher starts an endpoint on flag bit 1). Same call every Asahi
 * RTKit client makes; the lab ran it with start_app_eps=1. */
static void ane_rtclient_start_app_eps(struct ane_rtclient *ane)
{
	int ep;

	for (ep = 0x20; ep < 0x100; ep++) {
		int ret;

		if (!apple_rtkit_has_endpoint(ane->rtk, ep))
			continue;
		ret = apple_rtkit_start_ep(ane->rtk, ep);
		dev_dbg(ane->dev, "rtkit: STARTEP app ep %#x -> %pe\n",
			ep, ERR_PTR(ret));
	}
}

/* Multi-domain genpd attach, ownership-correct and idempotent. */
struct ane_rtclient_pd {
	struct list_head list;
	struct device *dev;
	struct device **pd_dev;
	struct device_link **pd_link;
	int count;
};
static LIST_HEAD(ane_rtclient_pd_list);
static DEFINE_MUTEX(ane_rtclient_pd_lock);
static bool ane_rtclient_pinned;
static bool ane_rtclient_probe_failed_dirty;
static DEFINE_MUTEX(ane_rtclient_probe_guard_lock);

static void ane_rtclient_pd_free(struct ane_rtclient_pd *pd)
{
	list_del(&pd->list);
	kfree(pd->pd_dev);
	kfree(pd->pd_link);
	kfree(pd);
}

static int ane_rtclient_attach_genpd(struct ane_rtclient *ane)
{
	struct device *dev = ane->dev;
	struct ane_rtclient_pd *pd = NULL;
	int count, i, err = 0;

	count = of_count_phandle_with_args(dev->of_node, "power-domains",
					   "#power-domain-cells");
	if (count == -ENOENT)
		return 0;
	if (count < 0)
		return count;
	if (count <= 1)
		return 0;

	mutex_lock(&ane_rtclient_pd_lock);
	list_for_each_entry(pd, &ane_rtclient_pd_list, list)
		if (pd->dev == dev)
			goto found;

	pd = kzalloc(sizeof(*pd), GFP_KERNEL);
	if (!pd) {
		err = -ENOMEM;
		goto out;
	}
	INIT_LIST_HEAD(&pd->list);
	pd->dev = dev;
	pd->pd_dev = kcalloc(count, sizeof(*pd->pd_dev), GFP_KERNEL);
	pd->pd_link = kcalloc(count, sizeof(*pd->pd_link), GFP_KERNEL);
	if (!pd->pd_dev || !pd->pd_link) {
		ane_rtclient_pd_free(pd);
		pd = NULL;
		err = -ENOMEM;
		goto out;
	}
	list_add_tail(&pd->list, &ane_rtclient_pd_list);

found:
	for (i = pd->count; i < count; i++) {
		if (!pd->pd_dev[i]) {
			pd->pd_dev[i] = dev_pm_domain_attach_by_id(dev, i);
			if (IS_ERR_OR_NULL(pd->pd_dev[i])) {
				err = IS_ERR(pd->pd_dev[i]) ?
				      PTR_ERR(pd->pd_dev[i]) : -ENODEV;
				pd->pd_dev[i] = NULL;
				goto out;
			}
		}
		if (!pd->pd_link[i]) {
			if (!ane_rtclient_pinned) {
				if (!try_module_get(THIS_MODULE)) {
					err = -ENODEV;
					goto out;
				}
				ane_rtclient_pinned = true;
			}
			pd->pd_link[i] =
				device_link_add(dev, pd->pd_dev[i],
						DL_FLAG_STATELESS |
						DL_FLAG_PM_RUNTIME |
						DL_FLAG_RPM_ACTIVE);
			if (!pd->pd_link[i]) {
				err = -EINVAL;
				goto out;
			}
		}
		pd->count = i + 1;
	}

	dev_dbg(dev, "BOOT-PHASE genpd domains attached: %d\n", count);
out:
	mutex_unlock(&ane_rtclient_pd_lock);
	return err;
}

static void ane_rtclient_detach_genpd(struct device *dev)
{
	struct ane_rtclient_pd *pd, *tmp;
	int count, i;

	count = of_count_phandle_with_args(dev->of_node, "power-domains",
					   "#power-domain-cells");
	if (count <= 1)
		return;

	mutex_lock(&ane_rtclient_pd_lock);
	list_for_each_entry_safe(pd, tmp, &ane_rtclient_pd_list, list) {
		if (pd->dev != dev)
			continue;
		for (i = count - 1; i >= 0; i--) {
			if (pd->pd_link[i])
				device_link_del(pd->pd_link[i]);
			if (pd->pd_dev[i])
				dev_pm_domain_detach(pd->pd_dev[i], true);
		}
		ane_rtclient_pd_free(pd);
		if (list_empty(&ane_rtclient_pd_list) && ane_rtclient_pinned) {
			module_put(THIS_MODULE);
			ane_rtclient_pinned = false;
		}
		break;
	}
	mutex_unlock(&ane_rtclient_pd_lock);
}

/* debugfs ane_t6021/ane_pg_state (T602x, with stats=1): the seven ANE PS
 * words that trace_td checks, through the same non-posted map of pmu_pa
 * + ps_off, one "name value" line each (DT power-controller@4000..4030).
 * They live in the always-on pmgr block, so the read is legal whatever
 * state the firmware left the islands in; genpd's pm_genpd_summary does
 * not see firmware writes. No other register is read. */
static int ane_t6021_pg_state_show(struct seq_file *m, void *unused)
{
	static const char *const name[] = {
		"ane_sys_mpm", "ane_td", "ane_base", "ane_set1",
		"ane_set2", "ane_set3", "ane_set4",
	};
	struct ane_rtclient *ane = m->private;
	void __iomem *ps = ioremap_np(ane->soc->pmu_pa + ane->soc->ps_off,
				      ANE_PMGR_PS_LAST_OFF + 4);
	unsigned int i;

	BUILD_BUG_ON(8 * (ARRAY_SIZE(name) - 1) != ANE_PMGR_PS_LAST_OFF);
	if (!ps)
		return -ENOMEM;
	for (i = 0; i < ARRAY_SIZE(name); i++)
		seq_printf(m, "%s %#010x\n", name[i], readl(ps + 8 * i));
	iounmap(ps);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(ane_t6021_pg_state);

/*
 * ane_stats sysfs attribute. The counters are fetched through the real
 * drvdata type (struct ane_rtclient *, counters at ->fw->stats_ctrs)
 * and formatted by the typed accessor ane_stats_emit()
 * (ane/include/ane_stats.h), which never sees the device pointer.
 * Defined here because struct ane_rtclient is complete at this point;
 * ane_timeline_fops lives in ane/ane_stats_show.c.
 */
extern const struct file_operations ane_timeline_fops;

static ssize_t ane_stats_show(struct device *dev,
			      struct device_attribute *attr, char *buf)
{
	struct ane_rtclient *ane = dev_get_drvdata(dev);

	return ane_stats_emit(buf, &ane->fw->stats_ctrs);
}
static DEVICE_ATTR_RO(ane_stats);

/* The T602x engine window contains the ANE mailbox and IOMMU platform
 * devices, so request_mem_region over the full window always conflicts
 * with the already-inserted siblings (measured -EBUSY on a bound attempt).
 * Map without claiming, like the in-tree add-path driver; the devm action
 * keeps the unmap on the error and remove paths. */
static void ane_engine_unmap(void *engine)
{
	iounmap(engine);
}

static int ane_rtclient_probe_inner(struct platform_device *pdev,
				    bool *hardware_touched)
{
	struct device *dev = &pdev->dev;
	const struct ane_t602x_soc *soc = ane_t6021_soc_for(dev);
	struct resource *res, *eng;
	struct ane_rtclient *ane;
	struct ane_t6021 *a;
	u32 cpu_status, ps_cpu;
	u64 rvbar;
	int ret;

	if (!ane_t6021_fwload_options_ok()) {
		dev_err(dev,
			"invalid firmware RAM-grant options; refusing before power access\n");
		return -EINVAL;
	}

	if (!ane_t6021_fwload_placement_ok(dev)) {
		dev_err(dev,
			"fw_alias_reserved=1, but no no-map /reserved-memory node covers the iBoot firmware windows (this m1n1 does not reserve them); refusing before power access, ANE off\n");
		return -ENODEV;
	}

	/* Early, BEFORE any allocation/power: option conflicts must never be
	 * rejected after the CPU release, where an unwind could drop
	 * domains under a running ASC (lab probe order). */
	switch (ane_probe_opts_check(stop_after_pwgate, pwgate_open,
				     soc->pwgate_off, fw_start,
				     fw_start_rtb_mode, legacy_only,
				     legacy_query)) {
	case ANE_PROBE_OPTS_OK:
		break;
	case ANE_PROBE_OPTS_STOP_NEEDS_PWGATE_OPEN:
		dev_err(dev, "stop_after_pwgate=1 requires pwgate_open=1\n");
		return -EINVAL;
	case ANE_PROBE_OPTS_STOP_NO_PWGATE_SOC:
		dev_err(dev,
			"stop_after_pwgate=1 is only supported on SoCs with a PWGATE check (T8112); refusing before power access\n");
		return -EINVAL;
	case ANE_PROBE_OPTS_LEGACY_NEEDS_FW_START:
		dev_err(dev,
			"legacy_only=1 requires fw_start=1 and fw_start_rtb_mode=0\n");
		return -EINVAL;
	case ANE_PROBE_OPTS_LEGACY_QUERY_NEEDS_LEGACY:
		dev_err(dev, "legacy_query requires legacy_only=1\n");
		return -EINVAL;
	}
	if (!stop_after_pwgate && fw_start && ane_t6021_fwload_requested()) {
		ret = ane_t6021_fwload_check(dev);
		if (ret)
			return dev_err_probe(dev, ret, "firmware preflight failed\n");
	}
	/* The pool is statically initialized: a re-probe must not reset
	 * a live list or a live lock. Only the knobs follow the
	 * parameters here. */
	ane_t6021_bo_pool.max_mb = bo_pool_max_mb;
	ane_t6021_bo_pool.min_kb = bo_pool_min_kb;
	ane = devm_kzalloc(dev, sizeof(*ane), GFP_KERNEL);
	if (!ane)
		return -ENOMEM;
	ane->legacy_buffers = devm_kcalloc(dev, ANE_LEGACY_ALLOCS,
					   sizeof(*ane->legacy_buffers),
					   GFP_KERNEL);
	if (!ane->legacy_buffers)
		return -ENOMEM;
	ane->dev = dev;
	ane->soc = soc;
	if (dyn_pg && ane->soc->fw != ane_t6021_soc.fw) {
		dev_err(dev,
			"dyn_pg=1 needs the selene 13.5 firmware (T602x); refusing before power access\n");
		return -EINVAL;
	}
	platform_set_drvdata(pdev, ane);
	INIT_DELAYED_WORK(&ane->poll_work, ane_rtclient_post_boot);

	res = platform_get_resource(pdev, IORESOURCE_MEM, 0);
	if (!res)
		return -ENODEV;
	if (!(res->flags & IORESOURCE_MEM_NONPOSTED))
		dev_warn(dev, "engine window is not flagged non-posted\n");
	ane->engine = ioremap_np(res->start, resource_size(res));
	if (!ane->engine)
		return dev_err_probe(dev, -ENOMEM,
				     "engine window map failed\n");
	ret = devm_add_action_or_reset(dev, ane_engine_unmap, ane->engine);
	if (ret)
		return ret;
	ane->cpu_rst = devm_reset_control_get_optional_exclusive(dev, NULL);
	if (IS_ERR(ane->cpu_rst))
		return dev_err_probe(dev, PTR_ERR(ane->cpu_rst),
				     "ane_cpu reset control\n");

	ret = dma_set_mask_and_coherent(dev, DMA_BIT_MASK(32));
	if (ret)
		return ret;

	ret = ane_rtclient_attach_genpd(ane);
	if (ret)
		return dev_err_probe(dev, ret, "extra genpd attach\n");
	pm_runtime_enable(dev);
	ret = pm_runtime_resume_and_get(dev);
	if (ret) {
		pm_runtime_disable(dev);
		return dev_err_probe(dev, ret, "genpd raise failed\n");
	}

	ane->pmgr = devm_of_iomap(dev, dev->of_node, 1, NULL);
	if (IS_ERR(ane->pmgr)) {
		ret = PTR_ERR(ane->pmgr);
		pm_runtime_put_sync_suspend(dev);
		pm_runtime_disable(dev);
		return dev_err_probe(dev, ret,
				     "pmgr window map failed; G1 gate cannot run\n");
	}
	ps_cpu = readl(ane->pmgr + ane->soc->ps_cpu_off);
	dev_dbg(dev, "ane_cpu ACTUAL = 0x%x\n", ps_cpu);
	if (FIELD_GET(ANE_PS_ACTUAL, ps_cpu) != ANE_PS_ON) {
		pm_runtime_put_sync_suspend(dev);
		pm_runtime_disable(dev);
		return -EPROBE_DEFER;
	}
	/* T8112: PWGATE (bits 29:28 = 0) gates the engine window. An engine
	 * read behind a closed gate is untested, so the driver refuses first.
	 * With pwgate_open=1 and the word reading exactly 0x30000000 it writes
	 * 0 once and waits for the bits to clear (ane_pwgate_plan()); anything
	 * else refuses without a write. Map non-posted explicitly with
	 * ioremap_np: posted PWGATE writes reset Apple Silicon SoCs.
	 */
	if (ane->soc->pwgate_off) {
		struct resource *set_res =
			platform_get_resource(pdev, IORESOURCE_MEM,
					      ANE_T6021_REG_SET);
		void __iomem *set = NULL;
		u32 gate = U32_MAX;
		enum ane_pwgate_plan plan;

		if (set_res &&
		    (u64)ane->soc->pwgate_off + 4 <= resource_size(set_res)) {
			if (!(set_res->flags & IORESOURCE_MEM_NONPOSTED))
				dev_warn(dev, "set window is not flagged non-posted\n");
			set = ioremap_np(set_res->start, resource_size(set_res));
		}
		if (set)
			gate = readl(set + ane->soc->pwgate_off);
		plan = ane_pwgate_plan(gate, pwgate_open);

		dev_dbg(dev, "PWGATE = 0x%x\n", gate);
		if (plan == ANE_PWGATE_OPEN && stop_after_pwgate)
			dev_info(dev, "PWGATE already open (word 0x%x)\n", gate);
		if (plan == ANE_PWGATE_WRITE) {
			dev_info(dev, "pwgate_open: PWGATE word 0x%x, writing 0 once\n", gate);
			writel(0, set + ane->soc->pwgate_off);
			if (readl_poll_timeout(set + ane->soc->pwgate_off, gate,
					       !(gate & ANE_PWGATE_CLOSED_MASK), 100,
					       ANE_PWGATE_WAIT_US)) {
				/* The gate did not open after our write. The probe returns an
				 * error below; latch it as dirty so that a later probe in this
				 * boot (deferred probe, manual bind) is refused and cannot read
				 * the word and write again. A write that worked leaves the
				 * latch alone, so later clean failures stay retryable. */
				*hardware_touched = true;
				plan = ANE_PWGATE_REFUSE;
			} else
				dev_info(dev, "PWGATE open (word 0x%x)\n", gate);
		}
		if (set)
			iounmap(set);
		if (plan == ANE_PWGATE_REFUSE) {
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return dev_err_probe(dev, -ENODEV,
					     "PWGATE closed (word 0x%x%s, ane_cpu 0x%x); refusing before any engine read\n",
					     gate, !set ? ", window not mapped" : "", ps_cpu);
		}
	}

	cpu_status = readl(ane->engine + ANE_ASC_CPU_STATUS);
	rvbar = readq(ane->engine + ANE_ASC_RVBAR);
	dev_dbg(dev,
		"BOOT-PHASE engine reads ok: CPU_STATUS = 0x%x, RVBAR = %016llx (bit0=%u)\n",
		cpu_status, rvbar, (u32)(rvbar & 1));

	if (stop_after_pwgate) {
		dev_info(dev,
			 "stop_after_pwgate: engine reads ok (CPU_STATUS = 0x%x, RVBAR = %016llx, bit0=%u); stopping before firmware start\n",
			 cpu_status, rvbar, (u32)(rvbar & 1));
		pm_runtime_put_sync_suspend(dev);
		pm_runtime_disable(dev);
		return -ENODEV;
	}

	if (!(cpu_status & ANE_ASC_CPU_STATUS_RUNNING)) {
		if (!fw_start) {
			dev_err(dev,
				"ANE firmware not alive (CPU_STATUS 0x%x) — start it from a quiesce context, or retry with fw_start=1\n",
				cpu_status);
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return -EPROBE_DEFER;
		}

		/* Lab fw_start order: staging requires fw_load and an
		 * IOMMU-mapped device BEFORE any allocation/staging. */
		if (!ane_t6021_fwload_requested()) {
			dev_err(dev,
				"fw_start: requires fw_load=1 (no staged firmware)\n");
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return -EINVAL;
		}
		if (!device_iommu_mapped(dev)) {
			dev_err(dev,
				"fw_start: device not IOMMU-mapped — a staged DVA/entry alias would be untranslated; refusing\n");
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return -EINVAL;
		}

		a = devm_kzalloc(dev, sizeof(*a), GFP_KERNEL);
		if (!a) {
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return -ENOMEM;
		}
		a->dev = dev;
		a->base[ANE_T6021_REG_ENGINE] = ane->engine;
		a->irq = -1;
		a->power_gated = true;
		ane->fw = a;

		/* From here the probe writes the engine and stages the
		 * firmware: a failure is no longer fully unwound. Every
		 * earlier exit only reads registers and releases what it took,
		 * so a deferred retry stays safe. */
		*hardware_touched = true;
		dev_dbg(dev, "BOOT-PHASE fwload stage+alias begin\n");
		ret = ane_t6021_fwload_probe(a);
		if (ret) {
			dev_err_probe(dev, ret, "fw_start: staging failed\n");
			ane_t6021_fwload_remove(a);
			ane->fw = NULL;
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return ret;
		}
		if (!ane_t6021_rvbar_entry_ok(a->fw_iova)) {
			dev_err(dev, "fw_start: staged iova %pad invalid\n",
				&a->fw_iova);
			ane_t6021_fwload_remove(a);
			ane->fw = NULL;
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return -EINVAL;
		}

		dev_dbg(dev, "BOOT-PHASE dispatch (table_mode=%d)\n",
			fw_start_table_mode);
		ret = ane_t6021_boot_start(a, 0, fw_start_table_mode,
					   fw_start_rtb_mode);
		if (ret == -ENODATA || ret == -EAGAIN ||
		    ret == -EBUSY || ret == -ECANCELED) {
			ane_t6021_fwload_remove(a);
			ane->fw = NULL;
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
			return ret;
		}

		ane->held = true;
		cpu_status = readl(ane->engine + ANE_ASC_CPU_STATUS);
		dev_info(dev,
			 "BOOT-PHASE sequence returned %pe (cpu_started=%u fw_alive=%u booted=%u) CPU_STATUS=0x%x\n",
			 ERR_PTR(ret), a->cpu_started, a->fw_alive, a->booted,
			 cpu_status);
		if (!a->fw_alive && !fw_start_rtb_mode) {
			dev_err(dev,
				"fw_start: poll A timeout, no READY — HELD until reboot, RTKit handshake skipped\n");
			return 0;
		}
	}
	*hardware_touched = true;

	if (legacy_only) {
		int cfg_err = 0;

		ane_rtclient_validate_chman(ane);
		if (ane->fw && ane->fw->booted && scratch3_ack &&
		    ane->chman_ok &&
		    ane_t6021_chman_host_init(ane->fw->boot_ipc,
					     ane->fw->boot_ipc_size,
					     ane->fw->boot_ipc_iova)) {
			int hello_ret = 0;

			dma_wmb();
			dev_dbg(dev,
				"LEGACY P8 host ack: SCRATCH3 <- %08x\n",
				ANE_T6021_BOOT_ACK);
			/* hello_wait_ms > 0 only: init rtkit and arm the RX
			 * poll worker BEFORE writing the ack, so a HELLO
			 * after the ack is not missed. The 13.5 fw sent none
			 * on any recorded boot. */
			if (hello_wait_ms && !ane->rtk) {
				ane->rtk = devm_apple_rtkit_init(dev, ane,
								NULL, 0,
								&ane_rtclient_rtkit_ops);
				if (IS_ERR(ane->rtk)) {
					dev_err(dev,
						"LEGACY hello: rtkit init %pe\n",
						ane->rtk);
					ane->rtk = NULL;
				} else {
					schedule_delayed_work(&ane->poll_work,
							      msecs_to_jiffies(10));
				}
			}
			writel(ANE_T6021_BOOT_ACK,
			       ane->engine + ANE_MBI_SCRATCH0 + 4 * 3);
			if (ane->rtk) {
				unsigned long hello_deadline =
					jiffies + msecs_to_jiffies(hello_wait_ms);

				dev_dbg(dev, "LEGACY hello: boot begin (%u ms)\n",
					hello_wait_ms);
				do {
					hello_ret = apple_rtkit_boot(ane->rtk);
				} while (hello_ret == -ETIME &&
					 time_before(jiffies, hello_deadline));
				dev_info(dev,
					 "LEGACY hello: boot %pe running=%d crashed=%d\n",
					 ERR_PTR(hello_ret),
					 apple_rtkit_is_running(ane->rtk),
					 apple_rtkit_is_crashed(ane->rtk));
				if (!hello_ret) {
					ane->boot_done = true;
					if (start_app_eps)
						ane_rtclient_start_app_eps(ane);
				} else {
					cancel_delayed_work_sync(&ane->poll_work);
				}
			}
		} else {
			dev_warn(dev,
				 "LEGACY ack withheld (booted=%u scratch3_ack=%u chman_ok=%u)\n",
				 ane->fw ? ane->fw->booted : 0,
				 scratch3_ack, ane->chman_ok);
		}
		if (ane->chman_ok) {
			/* One reusable command buffer for the transport
			 * (CONFIG_GET + every ioctl); reuse is legal
			 * because each exchange completes with the slot
			 * host-owned again. The 128-entry table stays
			 * for fw MALLOC replies only. */
			if (ane_rtclient_legacy_alloc(ane, SZ_16K) == 0)
				ane->cmd_buf =
					ane->legacy_last;
			else
				cfg_err = -ENOMEM;
		}
		if (!cfg_err && legacy_query && ane->chman_ok) {
			/* CONFIG_GET (opcode 0x03) keeps the legacy ChMan
			 * transport armed for the ioctls; the reply's
			 * word +0x08 must be nonzero (lab rule). The
			 * boot heap + 'IPC ' allocations stay HELD until
			 * reboot. */
			struct ane_legacy_buffer *command = ane->cmd_buf;
			int qret;

			if (command) {
				memset(command->cpu, 0, SZ_16K);
				qret = ane_rtclient_legacy_exchange(ane,
								     command,
								     16, 0x03,
								     1, 3000);
				dev_dbg(dev,
					"LEGACY CONFIG_GET words %08x %08x result=%d (DMA remains held)\n",
					READ_ONCE(((u32 *)command->cpu)[1]),
					READ_ONCE(((u32 *)command->cpu)[2]),
					qret);
				if (qret)
					cfg_err = qret;
				else if (!READ_ONCE(((u32 *)command->cpu)[2])) {
					dev_err(dev,
						"LEGACY CONFIG_GET reply word +0x08 zero\n");
					cfg_err = -EPROTO;
				}
			} else {
				cfg_err = -ENOMEM;
			}
		}
		ane->boot_done = true;
		if (cfg_err) {
			dev_err(dev,
				"install: CONFIG_GET failed (%d) — refusing to register DRM device (ioctls would run on an unproven ring)\n",
				cfg_err);
			if (!ane->held) {
				pm_runtime_put_sync_suspend(dev);
				pm_runtime_disable(dev);
			}
			return cfg_err;
		}
	} else {
		unsigned long deadline;
		int boot_ret;

		ane->rtk = devm_apple_rtkit_init(dev, ane, NULL, 0,
						 &ane_rtclient_rtkit_ops);
		if (IS_ERR(ane->rtk)) {
			ret = PTR_ERR(ane->rtk);
			ane->rtk = NULL;
			dev_err_probe(dev, ret, "apple_rtkit_init failed\n");
			goto err_pm_or_hold;
		}
		/* RX fallback worker first: the fw's HELLO must not be
		 * missed while the recv line is unproven. */
		schedule_delayed_work(&ane->poll_work, msecs_to_jiffies(10));
		deadline = jiffies + msecs_to_jiffies(hello_wait_ms);
		do {
			boot_ret = apple_rtkit_boot(ane->rtk);
		} while (boot_ret == -ETIME && time_before(jiffies, deadline));
		if (boot_ret) {
			dev_err(dev, "rtkit boot handshake failed: %pe\n",
				ERR_PTR(boot_ret));
			cancel_delayed_work_sync(&ane->poll_work);
			ret = boot_ret;
			goto err_pm_or_hold;
		}
		ane->boot_done = true;
		if (start_app_eps)
			ane_rtclient_start_app_eps(ane);
	}

	if (!ane->chman_ok) {
		dev_err(dev,
			"install: ChMan table not validated — refusing to register DRM device (ioctls would stall the ring)\n");
		cancel_delayed_work_sync(&ane->poll_work);
		if (!ane->held) {
			pm_runtime_put_sync_suspend(dev);
			pm_runtime_disable(dev);
		}
		return -EPROTO;
	}

	/* chman_ok implies that the legacy branch above allocated cmd_buf
	 * (after CONFIG_GET when legacy_query=1) and that this driver started
	 * the firmware, so the failure path holds. */
	if (dyn_pg) {
		ret = ane_t6021_dyn_pg_on(ane);
		if (ret) {
			cancel_delayed_work_sync(&ane->poll_work);
			goto err_pm_or_hold;
		}
	}

	{
		struct ane_t6021_drm *adrm;
		int drmret;

		/* This kernel dropped drm_dev_init; the resource-managed
		 * alloc registers the same ABI-2 device. */
		adrm = devm_drm_dev_alloc(dev, &ane_t6021_drm_driver,
					  struct ane_t6021_drm, drm);
		if (IS_ERR(adrm)) {
			ret = dev_err_probe(dev, PTR_ERR(adrm),
					    "drm device alloc\n");
			goto err_pm_or_hold;
		}
		adrm->dev = dev;
		adrm->ane = ane;
		WRITE_ONCE(ane_t6021_perf_ane, ane);
		drmret = drm_dev_register(&adrm->drm, 0);
		if (drmret) {
			dev_err_probe(dev, drmret, "drm_dev_register\n");
			ret = drmret;
			goto err_pm_or_hold;
		}
		dev_info(dev,
			 "loaded ane_t6021 %s (DRM major %d minor %d; ABI 2; legacy_only=%u chman_ok=%u booted=%u; state %s; BO cap %u MiB)\n",
			 ANE_T6021_MODULE_VERSION, ANE_ABI_M2_MAJOR, 0,
			 legacy_only, ane->chman_ok,
			 ane->fw ? ane->fw->booted : 0,
			 ane->held ? "HELD" : "ready", bo_total_max_mb);
	}

	if (ane->fw && stats) {
		ane->fw->stats_ring_n = 1u << ANE_STATS_RING_ORDER_DEFAULT;
		ane->fw->stats_slots = kcalloc(ane->fw->stats_ring_n,
					       sizeof(*ane->fw->stats_slots),
					       GFP_KERNEL);
		if (ane->fw->stats_slots) {
			struct dentry *root;

			ane_stats_counters_init(&ane->fw->stats_ctrs,
					       &ane->fw->stats_ring,
					       ANE_STATS_RING_ORDER_DEFAULT);
			/* counters_init zeroes the ring including the
			 * slots pointer; attach the preallocated array
			 * after it (the order ane_drv.c uses). */
			ane->fw->stats_ring.slots = ane->fw->stats_slots;
			/* Sysfs ane_stats: per-device file in the
			 * module's existing sysfs group (the same group
			 * that exposes wedged/reset today). */
			ret = device_create_file(dev, &dev_attr_ane_stats);
			if (ret)
				dev_warn(dev,
					 "ane_stats sysfs create failed %d\n",
					 ret);
			/* Die-keyed name, deterministic from the node: die 0
			 * keeps the legacy "ane_t6021"; die >= 1 names by
			 * dev_name (2284000000.ane). */
			eng = platform_get_resource(
				to_platform_device(dev), IORESOURCE_MEM, 0);
			root = debugfs_create_dir(
				(eng && (eng->start >> 37)) ?
					dev_name(dev) : "ane_t6021",
				NULL);
			if (!IS_ERR(root)) {
				ane->fw->stats_debugfs = root;
				debugfs_create_file("ane_timeline", 0444,
						    root,
						    &ane->fw->stats_ring,
						    &ane_timeline_fops);
				if (ane->soc->trace_td_off)
					debugfs_create_file("ane_pg_state", 0400,
							    root, ane,
							    &ane_t6021_pg_state_fops);
			}
		}
	}

	return 0;

err_pm_or_hold:
	if (ane->held)
		dev_warn(dev,
			 "probe failed after CPU start (%pe) — binding fenced; power/rings/IRQ HELD until reboot\n",
			 ERR_PTR(ret));
	else {
		pm_runtime_put_sync_suspend(dev);
		pm_runtime_disable(dev);
	}
	return ret;
}

static int ane_rtclient_probe(struct platform_device *pdev)
{
	bool hardware_touched = false;
	int ret;

	mutex_lock(&ane_rtclient_probe_guard_lock);
	if (ane_rtclient_probe_failed_dirty) {
		mutex_unlock(&ane_rtclient_probe_guard_lock);
		dev_err(&pdev->dev,
			"previous probe failed after touching the hardware: reboot required\n");
		return -EBUSY;
	}

	ret = ane_rtclient_probe_inner(pdev, &hardware_touched);
	if (ret) {
		struct ane_rtclient *ane = platform_get_drvdata(pdev);

		if (hardware_touched) {
			ane_rtclient_probe_failed_dirty = true;
			/* Never released: rmmod and a fresh module_init would
			 * clear the flag and allow the unsafe same-boot retry. */
			__module_get(THIS_MODULE);
			dev_err(&pdev->dev,
				"probe failed after hardware access; reboot required before retry\n");
		}
		if (!ane || !ane->held)
			ane_rtclient_detach_genpd(&pdev->dev);
	}
	mutex_unlock(&ane_rtclient_probe_guard_lock);
	return ret;
}

static void ane_rtclient_remove(struct platform_device *pdev)
{
	struct ane_rtclient *ane = platform_get_drvdata(pdev);
	if (READ_ONCE(ane_t6021_perf_ane) == ane)
		WRITE_ONCE(ane_t6021_perf_ane, NULL);

	cancel_delayed_work_sync(&ane->poll_work);

	if (ane->held)
		dev_warn(&pdev->dev,
			 "remove HELD: no teardown — reboot reclaims\n");
}

static const struct of_device_id ane_rtclient_of_match[] = {
	{ .compatible = "apple,t6020-ane", .data = &ane_t6020_soc },
	{ .compatible = "apple,t6021-ane", .data = &ane_t6021_soc },
	{ .compatible = "apple,t6022-ane", .data = &ane_t6022_soc },
	{ .compatible = "apple,t8112-ane", .data = &ane_t8112_soc },
	{ }
};
MODULE_DEVICE_TABLE(of, ane_rtclient_of_match);

static struct platform_driver ane_rtclient_driver = {
	.driver = {
		.name = "ane_t6021",
		.of_match_table = ane_rtclient_of_match,
		.suppress_bind_attrs = true,
	},
	.probe = ane_rtclient_probe,
	.remove = ane_rtclient_remove,
};

static int __init ane_rtclient_init(void)
{
	int ret = platform_driver_register(&ane_rtclient_driver);

	if (ret)
		ane_t6021_trace_free();
	return ret;
}
module_init(ane_rtclient_init);

static void __exit ane_rtclient_exit(void)
{
	platform_driver_unregister(&ane_rtclient_driver);
	ane_t6021_trace_free();
}
module_exit(ane_rtclient_exit);

MODULE_LICENSE("Dual MIT/GPL");
MODULE_VERSION(ANE_T6021_MODULE_VERSION);
MODULE_DESCRIPTION("Apple Neural Engine (T6021/M2) installed module");
