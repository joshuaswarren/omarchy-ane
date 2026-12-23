// SPDX-License-Identifier: GPL-2.0-only OR MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#include <linux/atomic.h>
#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/iommu.h>
#include <linux/module.h>
#include <linux/of_device.h>
#include <linux/platform_device.h>
#include <linux/pm_domain.h>
#include <linux/pm_runtime.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/sysfs.h>

#include <drm/drm_accel.h>
#include <drm/drm_drv.h>
#include <drm/drm_gem.h>
#include <drm/drm_prime.h>
#include <linux/dma-buf.h>
#include <drm/drm_ioctl.h>
#include <drm/drm_prime.h>

#include <linux/dma-buf.h>
#include <linux/dma-fence.h>
#include <linux/dma-mapping.h>
#include <linux/fcntl.h>
#include <linux/scatterlist.h>
#include <linux/sync_file.h>
#include <linux/uaccess.h>

#include "ane.h"
#include "ane_tm.h"
#include "ane_iova.h"

/*
 * BO mapping mode, runtime-switchable per device (/sys/module/ane/parameters/
 * map_mode) and read at BO-mmap/iommu-map time:
 *   bit 0 — mark DART descriptors IOMMU_CACHE (cacheable, inner-shareable)
 *   bit 1 — map the CPU vma cacheable instead of write-combine
 * 0 = today's WC CPU vmas + NC descriptors; 3 = both cacheable (device
 * accesses cohere with the CPU caches). Each axis is toggleable alone for
 * attribution.
 *
 * Coherency evidence for mode 3, both SoCs:
 *  - T6001/t6001-test-host (apple,t6000-dart x3, APPLE_DART2 PTEs): (1) the ANE sits in
 *    the dma-coherent DART class every SoC DMA-API device uses on
 *    arm64/Asahi, where dma-iommu itself programs descriptors with
 *    IOMMU_CACHE; (2) eiln's pre-GEM driver (4566c89^) mapped BOs cacheable
 *    on the CPU while DMAing them through this same iommu_map() path for
 *    months with no maintenance; (3) empirically, an alternating-pattern
 *    16-rep buffer-reuse battery over 6 programs in both directions is
 *    byte-identical WC+NC vs cached on every rep — stale cache lines would
 *    surface as the previous pattern's bytes.
 *  - T8103/m1-test-host (apple,t8103-dart x3, APPLE_DART1 PTEs): the DART1 PTE
 *    format has no cacheability field (io-pgtable-dart.c dart_prot_to_pte),
 *    so bit 0 is a structural no-op there and the lever is the cached CPU
 *    vma alone. eiln's pre-GEM precedent ran exactly that on M1 for months.
 *    The same reuse battery is byte-identical (14/14) and the certified
 *    Parakeet E2E pins hold bit-for-bit with ane_exec 2561.2 -> 2402.0 ms.
 *
 * Default 3 (cached both sides). 0 is the documented rollback: runtime via
 * /sys/module/ane/parameters/map_mode, or by loading the retained prior
 * module (ane-96d5a88.ko on both hosts).
 */
static int map_mode = 3;
module_param(map_mode, int, 0644);
MODULE_PARM_DESC(map_mode,
		 "BO mapping: bit0=IOMMU_CACHE DART descriptors, bit1=cacheable CPU vmas (default 3 = cached; 0 = writecombine + non-cacheable rollback)");

/*
 * Stats module parameter (ane_stats / ane_timeline producer side).
 * Default 1: producer enabled, sysfs/debugfs files exposed, counters
 * update on the hot path. stats=0 makes the hot path one predictable
 * branch and skips file creation entirely (the kernel still allocates
 * the struct fields; the branch is a single read on a non-atomic bool).
 */
static bool stats = true;
module_param(stats, bool, 0444);
MODULE_PARM_DESC(stats,
		 "Enable ane_stats sysfs and ane_timeline debugfs (default 1; 0 = hot path is a single predictable branch and no files are created)");

/*
 * Runtime PM autosuspend delay. The ANE power domains and its DARTs go
 * off this long after the last file open, ioctl or close, and the next
 * one powers them up again through ane_runtime_resume. 0 keeps the
 * device powered while the driver is bound. The live value is
 * power/autosuspend_delay_ms; "on" in power/control holds the device
 * powered without a reload.
 */
static int autosuspend_ms = 1500;
module_param(autosuspend_ms, int, 0444);
MODULE_PARM_DESC(autosuspend_ms,
		 "Power the ANE off this many ms after its last use (default 1500; 0 = keep it powered while the driver is bound)");

/*
 * 1 (default): BO_INIT maps a buffer object with one iommu_map_sg, so
 * apple-dart invalidates the TLB of each DART once per BO. 0: one
 * iommu_map, and one TLB invalidate per DART, per page (the 458 MB
 * encoder program: 27,955 pages x 3 DARTs = 83,865 invalidates). Read
 * once per BO_INIT; BOs mapped either way unmap the same way.
 */
static bool map_batch = true;
module_param(map_batch, bool, 0644);
MODULE_PARM_DESC(map_batch,
		 "BO_INIT DART mapping: 1 = one TLB sync per buffer object (default); 0 = one TLB sync per page");

#define CMD_BUF_BDX 0
#define KRN_BUF_BDX 1

struct ane_bo {
	struct drm_gem_object base;
	struct list_head node;
	struct drm_mm_node *mm;
	u32 npages;
	struct page **pages;
	/* prime-imported buffers: sgt from the exporter, mapped by this
	 * device's DMA ops; no pages and no drm_mm node of our own */
	struct sg_table *sgt;
	struct dma_buf_attachment *import_attach;
	dma_addr_t iova;
};

#define to_bo(gem) (container_of(gem, struct ane_bo, base))

static struct ane_bo *bo_lookup(struct drm_file *file, u32 handle)
{
	struct drm_gem_object *gem = drm_gem_object_lookup(file, handle);
	if (!gem)
		return NULL;
	return to_bo(gem);
}

/* Unmap every valid PTE in [start, end); returns how many. */
static unsigned long ane_iommu_clear_range(struct ane_device *ane, u64 start,
					   u64 end)
{
	unsigned long cleared = 0;

	for (u64 iova = start; iova < end; iova += 1UL << ane->shift) {
		if (!iommu_iova_to_phys(ane->domain, iova))
			continue;
		iommu_unmap(ane->domain, iova, 1UL << ane->shift);
		cleared++;
	}
	return cleared;
}

/*
 * Every PTE inside a reserved drm_mm node must be ours-or-absent:
 * scratch drains reserve before mapping and wedge-preserved nodes stay
 * inserted. A VALID PTE in a just-reserved range is therefore a stray
 * from a torn-down session or a lost unmap. Both map paths clear it once
 * and retry instead of poisoning every later BO_INIT until reload
 * (m1-test-host 2026-09-25: dart_init_pte -EEXIST at 0x4000 for the rest
 * of the session).
 */
static int ane_iommu_map_each(struct ane_device *ane, struct ane_bo *bo,
			      int prot)
{
	int err = 0;

	for (u32 i = 0; i < bo->npages; i++) {
		dma_addr_t iova = bo->iova + ane_pages_to_bytes(i, ane->shift);
		bool healed = false;

retry:
		err = iommu_map(ane->domain, iova, page_to_phys(bo->pages[i]),
				1UL << ane->shift, prot, GFP_KERNEL);
		if (err < 0) {
			dev_err(ane->dev, "iommu_map failed at 0x%llx", iova);
			if (err == -EEXIST && !healed &&
			    iommu_iova_to_phys(ane->domain, iova)) {
				dev_warn(ane->dev,
					 "clearing stray DART PTE at 0x%llx (no node owns it)\n",
					 iova);
				iommu_unmap(ane->domain, iova,
					    1UL << ane->shift);
				healed = true;
				goto retry;
			}
			while (i-- > 0) {
				size_t unmapped;

				unmapped = iommu_unmap(ane->domain,
						       bo->iova +
						       ane_pages_to_bytes(i, ane->shift),
						       1UL << ane->shift);
				if (unmapped != 1UL << ane->shift)
					dev_err(ane->dev,
						"rollback unmap short at %#llx: %zu\n",
						bo->iova + ane_pages_to_bytes(i, ane->shift),
						unmapped);
			}
			break;
		}
	}
	return err;
}

/*
 * iommu_map_sg writes the PTEs of each physically contiguous run and
 * syncs the DART TLBs once for the whole range. On failure it has
 * already unmapped everything it mapped, so after an -EEXIST every valid
 * PTE left in the range is a stray.
 */
static int ane_iommu_map_batch(struct ane_device *ane, struct ane_bo *bo,
			       int prot)
{
	size_t size = ane_pages_to_bytes(bo->npages, ane->shift);
	struct sg_table sgt;
	unsigned long strays;
	ssize_t mapped;
	int err;

	err = sg_alloc_table_from_pages(&sgt, bo->pages, bo->npages, 0, size,
					GFP_KERNEL);
	if (err)
		return err;

	mapped = iommu_map_sgtable(ane->domain, bo->iova, &sgt, prot);
	if (mapped == -EEXIST) {
		strays = ane_iommu_clear_range(ane, bo->iova, bo->iova + size);
		if (strays) {
			dev_warn(ane->dev,
				 "cleared %lu stray DART PTE(s) in %#llx+%#zx (no node owns them)\n",
				 strays, bo->iova, size);
			mapped = iommu_map_sgtable(ane->domain, bo->iova, &sgt,
						   prot);
		}
	}
	sg_free_table(&sgt);

	/*
	 * A short map would hand out a BO whose tail has no PTEs. The
	 * mapped part may have holes, so clear page by page, not with one
	 * range unmap that stops at the first hole.
	 */
	if (mapped >= 0 && (size_t)mapped != size) {
		ane_iommu_clear_range(ane, bo->iova, bo->iova + size);
		mapped = -EIO;
	}

	if (mapped < 0) {
		dev_err(ane->dev, "iommu_map_sg failed at %#llx+%#zx: %zd\n",
			bo->iova, size, mapped);
		return mapped;
	}
	return 0;
}

/*
 * Buffers are mapped and unmapped only through the kernel-owned IOMMU
 * domain the device was attached to by its providers. apple-dart
 * programs every DART in the device's "iommus" list (TTBRs, stream
 * setup, invalidation and fault IRQs are all provider-owned);
 * iommu_unmap() flushes through the provider before returning, so pages
 * may be reclaimed once it succeeds.
 */
static int ane_iommu_map_pages(struct ane_device *ane, struct ane_bo *bo)
{
	int prot = IOMMU_READ | IOMMU_WRITE;
	int err;
	size_t size;

	lockdep_assert_held(&ane->engine_lock);
	if (bo->mm)
		return -EBUSY;

	if (map_mode & 1)
		prot |= IOMMU_CACHE;

	bo->mm = kzalloc(sizeof(*bo->mm), GFP_KERNEL);
	if (!bo->mm)
		return -ENOMEM;

	mutex_lock(&ane->iommu_lock);

	/* reserve area from ANE address space */
	size = ane_pages_to_bytes(bo->npages, ane->shift);
	err = drm_mm_insert_node_generic(&ane->mm, bo->mm,
					 size, 1UL << ane->shift, 0, 0);
	if (err < 0) {
		dev_err(ane->dev, "out of ANE space: %d\n", err);
		goto unlock;
	}
	atomic64_add(size, &ane->space_held_bytes);

	bo->iova = bo->mm->start;

	if (READ_ONCE(map_batch))
		err = ane_iommu_map_batch(ane, bo, prot);
	else
		err = ane_iommu_map_each(ane, bo, prot);
	if (err < 0) {
		drm_mm_remove_node(bo->mm);
		atomic64_sub(size, &ane->space_held_bytes);
		bo->iova = 0;
	}

unlock:
	mutex_unlock(&ane->iommu_lock);
	if (err < 0) {
		kfree(bo->mm);
		bo->mm = NULL;
	}
	return err;
}

static void ane_iommu_unmap_pages(struct ane_device *ane, struct ane_bo *bo)
{
	struct drm_mm_node *mm = bo->mm;
	size_t size;
	size_t unmapped;
	size_t off;

	lockdep_assert_held(&ane->engine_lock);

	if (!mm)
		return;

	list_del_init(&bo->node);
	mutex_lock(&ane->iommu_lock);
	size = ane_pages_to_bytes(bo->npages, ane->shift);
	/* One call: apple-dart flushes each DART once, not once per page. */
	unmapped = iommu_unmap(ane->domain, bo->iova, size);
	/* A short call stopped at a hole: try every later page, as the per-page loop did. */
	for (off = unmapped; off < size; off += 1UL << ane->shift) {
		dma_addr_t iova = bo->iova + off;
		size_t page = iommu_unmap(ane->domain, iova, 1UL << ane->shift);

		if (page != 1UL << ane->shift)
			dev_err(ane->dev, "unmap short at %#llx: %zu\n",
				(unsigned long long)iova, page);
	}
	drm_mm_remove_node(mm);
	atomic64_sub(size, &ane->space_held_bytes);
	bo->mm = NULL;
	bo->iova = 0;
	mutex_unlock(&ane->iommu_lock);

	kfree(mm);
}

/*
 * A BO freed while the engine is wedged keeps its mapping and its pages
 * (DMA may still be reading the IOVA), but the GEM object is gone. The
 * range's drm_mm node and the page array outlive it here, still linked
 * into the allocator, until DMA is provably quiescent: recovery
 * (ane_reclaim_preserved after the quiescing power cycle) or remove.
 * The node stays reserved the whole time, so the IOVA can never be
 * handed to a later BO_INIT while its PTEs are live.
 */
struct ane_preserved {
	struct list_head list;
	struct drm_mm_node *mm;
	struct page **pages;
	u32 npages;
};

static void ane_preserve_bo(struct ane_device *ane, struct ane_bo *bo)
{
	struct ane_preserved *p;

	p = kzalloc(sizeof(*p), GFP_KERNEL);
	if (!p) {
		/* Fail closed the old way: the node stays inserted and the
		 * pages leak until reboot - safe, just unreclaimable. */
		dev_err(ane->dev, "wedged: preserve registry full, leaking\n");
		bo->mm = NULL;
		bo->pages = NULL;
		return;
	}
	p->mm = bo->mm;
	p->pages = bo->pages;
	p->npages = bo->npages;
	atomic64_sub(ane_pages_to_bytes(bo->npages, ane->shift),
		     &ane->space_held_bytes);
	atomic64_add(ane_pages_to_bytes(bo->npages, ane->shift),
		     &ane->space_preserved_bytes);
	list_add_tail(&p->list, &ane->preserved_list);
	bo->mm = NULL;
	bo->pages = NULL;
}

void ane_reclaim_preserved(struct ane_device *ane)
{
	struct ane_preserved *p, *tmp;
	unsigned long count = 0;

	lockdep_assert_held(&ane->engine_lock);

	list_for_each_entry_safe(p, tmp, &ane->preserved_list, list) {
		u64 iova = p->mm->start;

		mutex_lock(&ane->iommu_lock);
		for (u32 i = 0; i < p->npages; i++) {
			size_t unmapped;

			unmapped = iommu_unmap(ane->domain,
					       iova + ane_pages_to_bytes(i, ane->shift),
					       1UL << ane->shift);
			if (unmapped != 1UL << ane->shift)
				dev_err(ane->dev,
					"preserved unmap short at %#llx: %zu\n",
					iova + ane_pages_to_bytes(i, ane->shift), unmapped);
		}
		drm_mm_remove_node(p->mm);
		atomic64_sub(ane_pages_to_bytes(p->npages, ane->shift),
			     &ane->space_preserved_bytes);
		mutex_unlock(&ane->iommu_lock);

		kfree(p->mm);
		for (u32 i = 0; i < p->npages; i++)
			put_page(p->pages[i]);
		kfree(p->pages);
		list_del(&p->list);
		kfree(p);
		count++;
	}
	if (count)
		dev_info(ane->dev,
			 "reclaimed %lu wedge-preserved mapping(s) after quiesce\n",
			 count);
}

static vm_fault_t ane_gem_vm_fault(struct vm_fault *vmf)
{
	struct vm_area_struct *vma = vmf->vma;
	struct drm_gem_object *gem = vma->vm_private_data;
	struct ane_bo *bo = to_bo(gem);
	struct page *page;
	pgoff_t offset;

	if (!bo->pages)
		return VM_FAULT_SIGBUS;

	offset = (vmf->address - vma->vm_start) >> PAGE_SHIFT;
	if (offset >= bo->npages)
		return VM_FAULT_SIGBUS;
	page = bo->pages[offset];

	return vmf_insert_page(vma, vmf->address, page);
}

static const struct vm_operations_struct drm_gem_ane_vm_ops = {
	.open = drm_gem_vm_open,
	.close = drm_gem_vm_close,
	.fault = ane_gem_vm_fault,
};

/*
 * Sole destruction path for buffer objects: every reference (handles,
 * mmap vmas, lookups) funnels here. Nothing is reclaimed while the
 * engine is wedged, since DMA may still be reading the IOVA.
 */
static void ane_gem_free_object(struct drm_gem_object *gem)
{
	struct ane_device *ane = gem->dev->dev_private;
	struct ane_bo *bo = to_bo(gem);

	/* prime-imported teardown runs OUTSIDE engine_lock: the dma_buf
	 * helpers take the buffer's dma_resv, and holding our engine lock
	 * across them inverts the lock order the exporter's release path
	 * uses. drm_prime_gem_destroy does the unmap + detach + gem release
	 * in one call. Imported buffers carry no pages and no drm_mm node
	 * of ours, so the wedged-preserve branch does not apply to them:
	 * the memory belongs to the exporter, which keeps its own mapping
	 * until its own release. */
	if (gem->import_attach)
		drm_prime_gem_destroy(gem, bo->sgt);
	else {
		mutex_lock(&ane->engine_lock);
		if (bo->mm) {
			if (atomic_read(&ane->wedged)) {
				/* Fail closed: keep the mapping and the pages so no
				 * IOVA is torn down or page reused underneath active
				 * DMA. The range's node stays reserved and tracked
				 * until recovery quiesces the engine and reclaims
				 * it, so no later BO_INIT can map over these PTEs
				 * (a leaked-but-forgotten mapping is what turned
				 * into dart_init_pte -EEXIST WARNs on m1-test-host). */
				dev_err(ane->dev, "wedged: preserving bo mapping\n");
				list_del_init(&bo->node);
				ane_preserve_bo(ane, bo);
			} else {
				ane_iommu_unmap_pages(ane, bo);
			}
		}
		mutex_unlock(&ane->engine_lock);
	}

	if (bo->pages) {
		drm_gem_put_pages(gem, bo->pages, true, true);
		bo->pages = NULL;
	}
	drm_gem_object_release(gem);
	kfree(bo);
}

static struct dma_buf *ane_gem_export(struct drm_gem_object *gem, int flags);

static struct sg_table *ane_gem_get_sg_table(struct drm_gem_object *gem)
{
	struct ane_device *ane = gem->dev->dev_private;
	struct ane_bo *bo = to_bo(gem);

	if (!bo->pages)
		return ERR_PTR(-ENODEV);
	return drm_prime_pages_to_sg(&ane->drm, bo->pages, bo->npages);
}


static const struct drm_gem_object_funcs ane_gem_object_funcs = {
	.free = ane_gem_free_object,
	.vm_ops = &drm_gem_ane_vm_ops,
	.export = ane_gem_export,
	.get_sg_table = ane_gem_get_sg_table,
};

/*
	 * prime-import callback: allocates the wrapper, binds the exporter's
	 * single segment as our iova (the DART mapping created by this device's
	 * DMA ops in map_attachment), and records the attachment for the release
	 * path. Only single-segment tables are supported: the ANE descriptor
	 * carries one base address per surface. Scattered imports fail closed
	 * instead of silently clamping.
	 */
static struct drm_gem_object *ane_gem_prime_import_sg_table(
	struct drm_device *dev, struct dma_buf_attachment *attach,
	struct sg_table *sgt)
{
	struct ane_device *ane = dev->dev_private;
	struct ane_bo *bo = kzalloc(sizeof(struct ane_bo), GFP_KERNEL);
	struct drm_gem_object *gem;

	if (!bo)
		return ERR_PTR(-ENOMEM);
	INIT_LIST_HEAD(&bo->node);
	gem = &bo->base;
	gem->funcs = &ane_gem_object_funcs;
	/* drm_gem_private_object_init() is void on this kernel: it cannot
	 * fail, so there is no error path between alloc and the sgt check. */
	drm_gem_private_object_init(dev, gem, (loff_t)attach->dmabuf->size);

	if (sgt->nents != 1) {
		dev_err_ratelimited(ane->dev,
			"prime import: scattered sgt (%u ents) unsupported\n",
			sgt->nents);
		drm_gem_object_release(gem);
		kfree(bo);
		return ERR_PTR(-EOPNOTSUPP);
	}

	bo->sgt = sgt;
	bo->import_attach = attach;
	bo->iova = sg_dma_address(sgt->sgl);
	return gem;
}


static int ane_bo_init(struct drm_device *drm, void *data,
		       struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	struct drm_ane_bo_init *args = data;
	struct drm_gem_object *gem;
	struct ane_bo *bo;
	int err;

	/* The IOVA aperture ends at 4 GiB (ane_iommu_domain_init). */
	if (args->pad || !args->size || args->size > U32_MAX)
		return -EINVAL;

	bo = kzalloc(sizeof(struct ane_bo), GFP_KERNEL);
	if (!bo)
		return -ENOMEM;
	INIT_LIST_HEAD(&bo->node);

	gem = &bo->base;
	gem->funcs = &ane_gem_object_funcs;
	err = drm_gem_object_init(drm, gem, round_up(args->size, PAGE_SIZE));
	if (err < 0) {
		drm_gem_private_object_fini(gem);
		goto free;
	}

	err = drm_gem_create_mmap_offset(gem);
	if (err < 0)
		goto put;

	args->offset = drm_vma_node_offset_addr(&gem->vma_node);

	bo->npages = gem->size >> PAGE_SHIFT;
	bo->pages = drm_gem_get_pages(gem);
	if (IS_ERR(bo->pages)) {
		err = PTR_ERR(bo->pages);
		bo->pages = NULL;
		goto put;
	}

	mutex_lock(&ane->engine_lock);
	if (ane->removed) {
		err = -ENODEV;
		goto unlock_put;
	}
	if (atomic_read(&ane->wedged) && ane_tm_recover(ane) < 0) {
		dev_err_ratelimited(ane->dev, "wedged: refusing bo init\n");
		err = -ENODEV;
		goto unlock_put;
	}

	err = ane_iommu_map_pages(ane, bo);
	if (err < 0)
		goto unlock_put;
	list_add_tail(&bo->node, &ane->bo_list);

	err = drm_gem_handle_create(file, gem, &args->handle);
	mutex_unlock(&ane->engine_lock);
	drm_gem_object_put(gem); /* handle (or error path) owns it now */
	return err;

unlock_put:
	mutex_unlock(&ane->engine_lock);
put:
	drm_gem_object_put(gem); /* routes through ane_gem_free_object() */
	return err;
free:
	kfree(bo);
	return err;
}

static int ane_bo_free(struct drm_device *drm, void *data,
		       struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	struct drm_ane_bo_free *args = data;
	struct ane_bo *bo;

	if (args->pad)
		return -EINVAL;

	mutex_lock(&ane->engine_lock);
	if (ane->removed) {
		mutex_unlock(&ane->engine_lock);
		return -ENODEV;
	}
	if (atomic_read(&ane->wedged) && ane_tm_recover(ane) < 0) {
		dev_err_ratelimited(ane->dev, "wedged: refusing bo free\n");
		mutex_unlock(&ane->engine_lock);
		return -ENODEV;
	}

	bo = bo_lookup(file, args->handle);
	mutex_unlock(&ane->engine_lock);
	if (!bo)
		return -EINVAL;

	/* Keep reference drops outside engine_lock: the final put enters
	 * ane_gem_free_object(), which owns that lock while unmapping. */
	drm_gem_handle_delete(file, args->handle);
	drm_gem_object_put(&bo->base);
	return 0;
}

/*
 * Per-element preparation shared by SUBMIT and SUBMIT_BATCH: validate
 * the args, take a reference on every named buffer, and build the task
 * request. On success @gems (ANE_TILE_COUNT + 1 slots) holds the tile
 * gems and the btsp gem at index ANE_TILE_COUNT; the caller drops the
 * references after the engine has finished with the buffers.
 */
static int ane_submit_prep_one(struct ane_device *ane,
			       struct drm_file *file,
			       const struct drm_ane_submit *args,
			       struct ane_request *req,
			       struct drm_gem_object **gems)
{
	struct ane_bo *bo;

	memset(req, 0, sizeof(*req));

	if (args->pad || !args->tsk_size || !args->td_count ||
	    args->td_count > 0xffff || args->td_size < 4 ||
	    args->td_size > 0x40000 || (args->td_size & 3) ||
	    !args->handles[CMD_BUF_BDX] || args->handles[KRN_BUF_BDX] ||
	    !args->btsp_handle) {
		return -EINVAL;
	}

	req->qid = 4;
	req->nid = ANE_FIFO_NID;
	req->td_size = args->td_size;
	req->td_count = args->td_count;

	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		if (!args->handles[bdx])
			continue;
		bo = bo_lookup(file, args->handles[bdx]);
		if (!bo)
			return -EINVAL;
		gems[bdx] = &bo->base;
		if (!bo->iova ||
		    ((bdx == CMD_BUF_BDX) &&
		     (args->tsk_size >= ane_pages_to_bytes(bo->npages, ane->shift))))
			return -EINVAL;
		/* Kilo CRITICAL on the dmabuf PR: an imported surface must be at
		 * least as large as the tile's DMA footprint (the task
		 * descriptor bytes are the driver-visible lower bound), or the
		 * engine reads/writes past the exporter's buffer. */
		if (gems[bdx]->import_attach &&
		    gems[bdx]->size < args->td_size)
			return -EINVAL;
		req->bar[bdx] = lower_32_bits(bo->iova);
	}

	/*
	 * The microcode and weights are packed @ 16 gran for bank aligned
	 * access. Since this isn't page aligned, we represent the two as one
	 * buffer and calculate the delimiter (where the weights would start).
	 */
	req->bar[KRN_BUF_BDX] =
		req->bar[CMD_BUF_BDX] + round_up(args->tsk_size, ANE_CMD_GRAN);

	bo = bo_lookup(file, args->btsp_handle);
	if (!bo)
		return -EINVAL;
	gems[ANE_TILE_COUNT] = &bo->base;
	if (!bo->iova || args->td_size > bo->base.size)
		return -EINVAL;
	req->btsp_iova = lower_32_bits(bo->iova);

	return 0;
}

static int ane_submit(struct drm_device *drm, void *data, struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	struct drm_ane_submit *args = data;
	struct drm_gem_object *gems[ANE_TILE_COUNT + 1] = { 0 };
	struct ane_request req;
	int err;

	err = ane_submit_prep_one(ane, file, args, &req, gems);
	if (err)
		goto put;

	/*
	 * Lookup references are held across the synchronous execute and
	 * dropped only after ane_tm_execute() confirmed completion, so a
	 * concurrent BO_FREE cannot unmap a buffer the engine reads.
	 */
	mutex_lock(&ane->engine_lock);
	if (ane->removed) {
		err = -ENODEV;
		goto unlock;
	}
	/* Fail closed: never queue work behind a wedged engine. A wedge
	 * whose full power-off has happened is retired here first. */
	if (atomic_read(&ane->wedged) && ane_tm_recover(ane) < 0) {
		dev_err_ratelimited(ane->dev, "wedged: refusing submit\n");
		err = -ECANCELED;
		goto unlock;
	}

	err = ane_tm_enqueue(ane, &req);
	if (err < 0)
		goto unlock;

	ane_boost_begin(ane);
	/* Hot-path producer contract (ane_stats.h): record submit time,
	 * run, record completion with the captured TM timestamp. The
	 * stats branch is a single predictable if on a bool (default 1);
	 * stats=0 makes this no-op. engine_lock serializes the producer
	 * for this driver, so the union rule reduces to (end - start). */
	uint64_t stats_ticket = 0;
	uint64_t stats_submit_ns = 0;
	uint64_t stats_push_ns = 0;
	if (stats) {
		stats_submit_ns = ktime_get_ns();
		/* aux = ANE clock level + 1, 0 = no level known. Read
		 * without the dvfs lock: the field only moves at runtime
		 * PM transitions and a stale level on one ring entry is
		 * harmless for a diagnostic. */
		stats_ticket = ane_stats_begin(&ane->stats_ctrs,
					       &ane->stats_ring,
					       stats_submit_ns, req.td_count,
					       ane->dvfs.active ?
						       ane->dvfs.level + 1u :
						       0u);
	}
	err = ane_tm_execute(ane, &req, &stats_push_ns);
	if (stats) {
		/* The doorbell sample is the execution start the driver
		 * can see: ane_tm_execute reports when it rang the TM_PUSH
		 * bell (0 when it wedged before the bell, in which case
		 * the stamp falls back to the submit sample and the ring
		 * shows the old coinciding shape). */
		ane_stats_started(&ane->stats_ctrs, &ane->stats_ring,
				  stats_ticket,
				  stats_push_ns ? stats_push_ns :
						  stats_submit_ns);
		ane_stats_complete(&ane->stats_ctrs, &ane->stats_ring,
				   stats_ticket, ktime_get_ns(),
				   err ? (uint32_t)err : 0u,
				   ane_last_tmst);
	}
	ane_boost_end(ane);

unlock:
	mutex_unlock(&ane->engine_lock);
put:
	for (int bdx = 0; bdx <= ANE_TILE_COUNT; bdx++) {
		if (gems[bdx])
			drm_gem_object_put(gems[bdx]);
	}
	return err;
}

/*
 * Run an array of SUBMIT arguments under one engine hold: every element
 * is prepped first, then the elements enqueue and execute in array
 * order without releasing engine_lock, so a mixed batch pays the
 * userspace round trip and the submit ceremony once instead of once
 * per element.
 */
static int ane_submit_batch(struct drm_device *drm, void *data,
			    struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	struct drm_ane_submit_batch *args = data;
	struct drm_ane_submit *subs = NULL;
	struct drm_gem_object **gems = NULL;
	struct ane_request *reqs = NULL;
	uint64_t stats_ticket = 0;
	uint64_t stats_submit_ns = 0;
	uint64_t stats_push_ns = 0;
	u64 td_total = 0;
	int err;

	if (args->flags || !args->count ||
	    args->count > DRM_ANE_SUBMIT_BATCH_MAX || !args->submits_ptr)
		return -EINVAL;

	subs = memdup_array_user(u64_to_user_ptr(args->submits_ptr),
				 args->count, sizeof(*subs));
	if (IS_ERR(subs))
		return PTR_ERR(subs);

	reqs = kcalloc(args->count, sizeof(*reqs), GFP_KERNEL);
	gems = kcalloc(args->count * (ANE_TILE_COUNT + 1), sizeof(*gems),
		       GFP_KERNEL);
	if (!reqs || !gems) {
		err = -ENOMEM;
		goto free;
	}

	for (u32 i = 0; i < args->count; i++) {
		err = ane_submit_prep_one(ane, file, &subs[i], &reqs[i],
					  &gems[i * (ANE_TILE_COUNT + 1)]);
		if (err)
			goto put;
		td_total += reqs[i].td_count;
	}

	mutex_lock(&ane->engine_lock);
	if (ane->removed) {
		err = -ENODEV;
		goto unlock;
	}
	/* Same fail-closed gate as ane_submit: never queue work behind a
	 * wedged engine. */
	if (atomic_read(&ane->wedged) && ane_tm_recover(ane) < 0) {
		dev_err_ratelimited(ane->dev, "wedged: refusing submit batch\n");
		err = -ECANCELED;
		goto unlock;
	}

	ane_boost_begin(ane);
	if (stats) {
		stats_submit_ns = ktime_get_ns();
		stats_ticket = ane_stats_begin(&ane->stats_ctrs,
					       &ane->stats_ring,
					       stats_submit_ns, td_total,
					       ane->dvfs.active ?
						       ane->dvfs.level + 1u :
						       0u);
	}
	for (u32 i = 0; i < args->count; i++) {
		err = ane_tm_enqueue(ane, &reqs[i]);
		if (!err)
			err = ane_tm_execute(ane, &reqs[i],
					     i ? NULL : &stats_push_ns);
		if (err)
			break;
	}
	if (stats) {
		ane_stats_started(&ane->stats_ctrs, &ane->stats_ring,
				  stats_ticket,
				  stats_push_ns ? stats_push_ns :
						  stats_submit_ns);
		ane_stats_complete(&ane->stats_ctrs, &ane->stats_ring,
				   stats_ticket, ktime_get_ns(),
				   err ? (uint32_t)err : 0u,
				   ane_last_tmst);
	}
	ane_boost_end(ane);

unlock:
	mutex_unlock(&ane->engine_lock);
put:
	for (u32 i = 0; i < args->count * (ANE_TILE_COUNT + 1); i++)
		if (gems[i])
			drm_gem_object_put(gems[i]);
free:
	kfree(gems);
	kfree(reqs);
	kfree(subs);
	return err;
}

/*
 * ABI 1 minor 1: fenced submission (DRM_IOCTL_ANE_SUBMIT_SYNC) and GEM
 * PRIME dma-buf export, the "ABI v1 GEM PRIME dma-buf sharing and fenced
 * submission" surface aurora-lily probes (src/ane.rs
 * supports_v1_dmabuf_sync: abi_version == 1 && drm_minor >= 1). The
 * driver completes every task before SUBMIT/SUBMIT_SYNC return (ABI 1
 * terminal-completion contract), so the fence is installed already
 * signaled: the fd protocol lets a compositor-style client integrate
 * the ANE dependency into a GPU queue without inventing a wait path.
 */

/* Hand the kernel's always-signaled stub fence out as a fresh fd.
 * ABI 1 completion precedes the ioctl return, so every legitimate
 * out-fence here is "already done": dma_fence_get_stub() is exactly
 * that fence, with no allocation, no bogus context/seqno, and no
 * driver-internal state for a later sync_file poll to wait on. */
static int ane_install_signaled_sync_fd(void)
{
	struct dma_fence *fence = dma_fence_get_stub();
	struct sync_file *sync;
	int fd;

	sync = sync_file_create(fence);
	dma_fence_put(fence);
	if (!sync)
		return -ENOMEM;

	fd = get_unused_fd_flags(O_CLOEXEC);
	if (fd < 0) {
		fput(sync->file);
		return fd;
	}
	fd_install(fd, sync->file);
	return fd;
}

/* dma-buf export of a page-backed ane BO. The pages are the BO's own
 * backing (bo->pages, held for the object's lifetime), so attachments
 * pin nothing: the exporter builds the caller's sgt on map and frees it
 * on unmap, and the object reference is dropped when the dma-buf dies. */

static int ane_dmabuf_attach(struct dma_buf *dma_buf,
			     struct dma_buf_attachment *attach)
{
	return 0;
}

static void ane_dmabuf_detach(struct dma_buf *dma_buf,
			      struct dma_buf_attachment *attach)
{
}

static struct sg_table *ane_dmabuf_map_dma_buf(struct dma_buf_attachment *attach,
					       enum dma_data_direction dir)
{
	struct drm_gem_object *gem = attach->dmabuf->priv;
	struct ane_bo *bo = to_bo(gem);
	struct sg_table *sgt;
	size_t size = (size_t)bo->npages << PAGE_SHIFT;
	int err;

	sgt = kzalloc(sizeof(*sgt), GFP_KERNEL);
	if (!sgt)
		return ERR_PTR(-ENOMEM);

	err = sg_alloc_table_from_pages(sgt, bo->pages, bo->npages, 0, size,
					GFP_KERNEL);
	if (err) {
		kfree(sgt);
		return ERR_PTR(err);
	}

	if (dma_map_sgtable(attach->dev, sgt, dir, 0)) {
		sg_free_table(sgt);
		kfree(sgt);
		return ERR_PTR(-ENOMEM);
	}
	return sgt;
}

static void ane_dmabuf_unmap_dma_buf(struct dma_buf_attachment *attach,
				     struct sg_table *sgt,
				     enum dma_data_direction dir)
{
	dma_unmap_sgtable(attach->dev, sgt, dir, 0);
	sg_free_table(sgt);
	kfree(sgt);
}

static void ane_dmabuf_release(struct dma_buf *dma_buf)
{
	struct drm_gem_object *gem = dma_buf->priv;

	drm_gem_object_put(gem);
}

static int ane_dmabuf_begin_cpu_access(struct dma_buf *dma_buf,
				       enum dma_data_direction dir)
{
	return 0;
}

static int ane_dmabuf_end_cpu_access(struct dma_buf *dma_buf,
				     enum dma_data_direction dir)
{
	return 0;
}

static const struct dma_buf_ops ane_dmabuf_ops = {
	.attach = ane_dmabuf_attach,
	.detach = ane_dmabuf_detach,
	.map_dma_buf = ane_dmabuf_map_dma_buf,
	.unmap_dma_buf = ane_dmabuf_unmap_dma_buf,
	.release = ane_dmabuf_release,
	.begin_cpu_access = ane_dmabuf_begin_cpu_access,
	.end_cpu_access = ane_dmabuf_end_cpu_access,
};

static struct dma_buf *ane_gem_export(struct drm_gem_object *gem, int flags)
{
	struct ane_bo *bo = to_bo(gem);
	struct dma_buf *dma_buf;
	DEFINE_DMA_BUF_EXPORT_INFO(exp_info);

	if (!bo->pages || !bo->npages)
		return ERR_PTR(-EINVAL);
	/* map_mode bit 1 clear = the CPU maps this BO write-combining; a
	 * dma-buf importer that begins CPU access would read stale bytes
	 * with no dma_sync in these no-op ops. Default map_mode=3 is
	 * coherent and exports fine; WC users get a clear -EOPNOTSUPP. */
	if (!(map_mode & 2))
		return ERR_PTR(-EOPNOTSUPP);

	exp_info.priv = gem;
	exp_info.ops = &ane_dmabuf_ops;
	exp_info.size = (size_t)bo->npages << PAGE_SHIFT;
	exp_info.flags = flags;
	exp_info.resv = gem->resv;

	drm_gem_object_get(gem);
	dma_buf = dma_buf_export(&exp_info);
	if (IS_ERR(dma_buf))
		drm_gem_object_put(gem); /* export failed: release never runs */
	return dma_buf;
}

static int ane_submit_sync(struct drm_device *drm, void *data,
			   struct drm_file *file)
{
	struct drm_ane_submit_sync *args = data;
	struct drm_ane_submit submit = args->submit;
	int fd, err;

	if (args->flags & ~ANE_SUBMIT_SYNC_OUT_FENCE || args->pad)
		return -EINVAL;
	args->out_fence_fd = -1;

	/* The in-fence is an ABI-1 dependency the caller already holds:
	 * this driver's completion model is synchronous, so the only
	 * correct interpretation is "wait before the task runs". Wait is
	 * interruptible: a never-signaling fd must not park the caller
	 * in unkillable D-state. */
	if (args->in_fence_fd >= 0) {
		struct dma_fence *in = sync_file_get_fence(args->in_fence_fd);

		if (!in)
			return -EINVAL;
		err = dma_fence_wait(in, true);
		dma_fence_put(in);
		if (err)
			return err;
	}

	err = ane_submit(drm, &submit, file);
	if (err)
		return err;

	/* Best-effort fence fd AFTER a successful submit: the task has
	 * already run (ABI 1), so a failure to install the fd must not
	 * report an error - a client would retry and double-submit.
	 * out_fence_fd stays -1 and the completion contract still holds. */
	if (args->flags & ANE_SUBMIT_SYNC_OUT_FENCE) {
		fd = ane_install_signaled_sync_fd();
		if (fd >= 0)
			args->out_fence_fd = fd;
	}
	return 0;
}

static const struct drm_ioctl_desc ane_drm_ioctls[] = {
	DRM_IOCTL_DEF_DRV(ANE_BO_INIT, ane_bo_init, 0),
	DRM_IOCTL_DEF_DRV(ANE_BO_FREE, ane_bo_free, 0),
	DRM_IOCTL_DEF_DRV(ANE_SUBMIT, ane_submit, 0),
	DRM_IOCTL_DEF_DRV(ANE_SUBMIT_SYNC, ane_submit_sync, 0),
	DRM_IOCTL_DEF_DRV(ANE_SUBMIT_BATCH, ane_submit_batch, 0),
};

static ssize_t wedged_show(struct device *dev, struct device_attribute *attr,
			   char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%d\n", atomic_read(&ane->wedged));
}
static DEVICE_ATTR_RO(wedged);

/* Operator retry for a wedge whose automatic recovery failed: one more
 * bounded power-cycle attempt. No-op when not wedged. */
static ssize_t reset_store(struct device *dev, struct device_attribute *attr,
			   const char *buf, size_t count)
{
	struct ane_device *ane = dev_get_drvdata(dev);
	int err = 0;

	/* Recovery power-cycles the partitions and then writes the engine:
	 * hold a reference so autosuspend cannot gate it in between. */
	err = pm_runtime_resume_and_get(dev);
	if (err < 0)
		return err;
	mutex_lock(&ane->engine_lock);
	if (!ane->removed)
		err = ane_tm_recover(ane);
	mutex_unlock(&ane->engine_lock);
	pm_runtime_mark_last_busy(dev);
	pm_runtime_put_autosuspend(dev);
	if (err)
		return err;
	return count;
}
static DEVICE_ATTR_WO(reset);

/* ANE address-space accounting (bytes): the drm_mm range total, bytes
 * held by live mappings, and bytes held by wedge-preserved nodes whose
 * reclaim waits for a quiescing power cycle. Reads take no lock. */
static ssize_t space_total_show(struct device *dev, struct device_attribute *attr,
				char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%llu\n", ane->space_total_bytes);
}
static DEVICE_ATTR_RO(space_total);

static ssize_t space_held_show(struct device *dev, struct device_attribute *attr,
			       char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%lld\n",
			  atomic64_read(&ane->space_held_bytes));
}
static DEVICE_ATTR_RO(space_held);

static ssize_t space_preserved_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%lld\n",
			  atomic64_read(&ane->space_preserved_bytes));
}
static DEVICE_ATTR_RO(space_preserved);

/* TQ base-address words since probe (ane_tm.c, tq_bar_cache): the mode
 * now, and how many words were written, skipped, read back equal and
 * read back different; the _nonzero counts are the part of skipped and
 * verified whose value was not 0. Reads take no lock. */
static ssize_t tq_bar_show(struct device *dev, struct device_attribute *attr,
			   char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	return sysfs_emit(buf,
			  "mode %u\nwritten %llu\nskipped %llu\nskipped_nonzero %llu\nverified %llu\nverified_nonzero %llu\nmismatch %llu\n",
			  ane_tm_bar_cache_mode(),
			  (unsigned long long)ane->tq_bar.written,
			  (unsigned long long)ane->tq_bar.skipped,
			  (unsigned long long)ane->tq_bar.skipped_nonzero,
			  (unsigned long long)ane->tq_bar.verified,
			  (unsigned long long)ane->tq_bar.verified_nonzero,
			  (unsigned long long)ane->tq_bar.mismatch);
}
static DEVICE_ATTR_RO(tq_bar);

static struct attribute *ane_dev_attrs[] = {
	&dev_attr_wedged.attr,
	&dev_attr_reset.attr,
	&dev_attr_space_total.attr,
	&dev_attr_space_held.attr,
	&dev_attr_space_preserved.attr,
	&dev_attr_tq_bar.attr,
	NULL,
};
ATTRIBUTE_GROUPS(ane_dev);

/*
 * ane_stats sysfs file (coreglass producer contract, no root needed):
 * mode 0444, ASCII "key value" lines, integers only. This wrapper is
 * the only place the platform drvdata is dereferenced, with its real
 * struct ane_device * type; formatting goes through the typed
 * accessor ane_stats_emit() (ane/include/ane_stats.h), which never
 * sees the device pointer — the first round's shared callback cast
 * dev_get_drvdata() to the counters and read the head of ane_device
 * instead (H217 defect 1). ane_timeline_fops lives in
 * ane/ane_stats_show.c.
 */
static ssize_t ane_stats_show(struct device *dev,
			      struct device_attribute *attr, char *buf)
{
	struct ane_device *ane = dev_get_drvdata(dev);
	int n = ane_stats_emit(buf, &ane->stats_ctrs);

	/* Device-side diagnostics the shared counters cannot carry:
	 * the clock level this driver asks the pmgr for (read without
	 * the dvfs lock; it only moves at runtime PM transitions) and
	 * whether the CPU-cluster QoS boost is held right now. -1
	 * means no DVFS windows: the DT does not name them, the
	 * pre-dvfs state, so every job runs at the firmware's level. */
	if (n > 0)
		n += sysfs_emit_at(buf, n, "dvfs_level %d\nboost_held %u\n",
				   ane->dvfs.active ? (int)ane->dvfs.level : -1,
				   ane->boost.on ? 1u : 0u);
	return n;
}
static DEVICE_ATTR_RO(ane_stats);

extern const struct file_operations ane_timeline_fops;

/*
 * Allocate the producer state and create the sysfs/debugfs files when
 * the module parameter is set. stats=0 means no allocation and no
 * files; the hot path then takes the `if (stats)` branch to a no-op.
 */
static int ane_stats_init(struct ane_device *ane)
{
	struct dentry *root;
	int err;

	if (!stats)
		return 0;
	ane->stats_ring_n = 1u << ANE_STATS_RING_ORDER_DEFAULT;
	ane->stats_slots = kcalloc(ane->stats_ring_n,
				   sizeof(*ane->stats_slots), GFP_KERNEL);
	if (!ane->stats_slots)
		return -ENOMEM;
	ane_stats_counters_init(&ane->stats_ctrs, &ane->stats_ring,
				 ANE_STATS_RING_ORDER_DEFAULT);
	ane->stats_ring.slots = ane->stats_slots;
	err = device_create_file(ane->dev, &dev_attr_ane_stats);
	if (err) {
		kfree(ane->stats_slots);
		ane->stats_slots = NULL;
		return err;
	}
	/* Die-keyed directory name, deterministic from the node (not probe
	 * order): die 0 keeps the legacy "ane" (every die-0 consumer reads
	 * /sys/kernel/debug/ane/); die >= 1 names by dev_name
	 * (2285c04000.ane on T6002), so a die-1 node on its own — die 0 disabled —
	 * also gets the suffixed name. */
	{
		struct resource *eng = platform_get_resource(
			to_platform_device(ane->dev), IORESOURCE_MEM, 0);

		root = debugfs_create_dir((eng && (eng->start >> 37)) ?
						  dev_name(ane->dev) : "ane",
					  NULL);
	}
	if (IS_ERR(root)) {
		device_remove_file(ane->dev, &dev_attr_ane_stats);
		kfree(ane->stats_slots);
		ane->stats_slots = NULL;
		return PTR_ERR(root);
	}
	debugfs_create_file("ane_timeline", 0444, root, &ane->stats_ring,
			    &ane_timeline_fops);
	ane->stats_debugfs = root;
	return 0;
}

static void ane_stats_exit(struct ane_device *ane)
{
	if (!stats || !ane->stats_slots)
		return;
	debugfs_remove_recursive(ane->stats_debugfs);
	device_remove_file(ane->dev, &dev_attr_ane_stats);
	ane->stats_debugfs = NULL;
	kfree(ane->stats_slots);
	ane->stats_slots = NULL;
}

static int ane_drm_open(struct drm_device *drm, struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	int err;

	/* Bring up power while the file context is created. A failed
	 * resume propagates; nothing is released that was not acquired. */
	err = pm_runtime_resume_and_get(ane->dev);
	if (err < 0)
		return err;

	pm_runtime_mark_last_busy(ane->dev);
	pm_runtime_put_autosuspend(ane->dev);
	return 0;
}

/* Failed recovery must retain the wedge, module pin and preserved BOs. */
static void ane_drm_postclose(struct drm_device *drm, struct drm_file *file)
{
	struct ane_device *ane = drm->dev_private;
	if (pm_runtime_resume_and_get(ane->dev) < 0)
		return;

	mutex_lock(&ane->engine_lock);
	if (!ane->removed)
		ane_tm_recover(ane);
	mutex_unlock(&ane->engine_lock);

	pm_runtime_mark_last_busy(ane->dev);
	pm_runtime_put_autosuspend(ane->dev);
}

/*
 * The driver only owns three ioctls (ANE_BO_INIT, ANE_BO_FREE,
 * ANE_SUBMIT). Anything outside that table would otherwise fall through
 * the standard drm_ioctl path to legacy primary-node handlers that
 * dereference drm_device.unique, which an accel node never sets. Reject
 * such callers explicitly so they fail with -ENOTTY instead of oopsing.
 *
 * The accel pattern uses ane_drm_ioctls[] via drm_ioctl() (legacy pattern
 * from before DRM_ACCEL_FOPS landed drm_ioctl defaults), so this is a
 * belt-and-suspenders gate on top of the existing ioctls table.
 */
static long ane_drm_ioctl(struct file *file, unsigned int cmd,
			  unsigned long arg,
			  long (*dispatch)(struct file *, unsigned int,
					   unsigned long))
{
	struct drm_file *filp = file->private_data;
	struct drm_device *drm = filp->minor->dev;
	struct ane_device *ane = drm->dev_private;
	long err;

	/* Reject anything outside the drm type ('d') namespace outright, and
	 * core ioctls that would read a DRM master the accel node does not
	 * have (GET_UNIQUE, GET_MAP, ... dereference NULL); clients need
	 * VERSION plus the ABI-1-minor-1 PRIME sharing pair from the core
	 * set.
	 *
	 * _IOC_TYPEMASK is the low 8 bits, which encode the *nr*, not the
	 * *type*. The type byte lives at offset _IOC_TYPESHIFT (8). Use
	 * _IOC_TYPE(cmd) to extract the right field; misuse here returns
	 * -ENOTTY for every legitimate ane_ioctl, which is exactly the
	 * regression committed and reverted in the lifecycle-reset series. */
	if (_IOC_TYPE(cmd) != DRM_IOCTL_BASE ||
	    (_IOC_NR(cmd) < DRM_COMMAND_BASE &&
	     _IOC_NR(cmd) != _IOC_NR(DRM_IOCTL_VERSION) &&
	     _IOC_NR(cmd) != _IOC_NR(DRM_IOCTL_PRIME_HANDLE_TO_FD) &&
	     _IOC_NR(cmd) != _IOC_NR(DRM_IOCTL_PRIME_FD_TO_HANDLE)) ||
	    _IOC_NR(cmd) >= DRM_COMMAND_END)
		return -ENOTTY;

	err = pm_runtime_resume_and_get(ane->dev);
	if (err < 0)
		return err;

	err = dispatch(file, cmd, arg);

	pm_runtime_mark_last_busy(ane->dev);
	pm_runtime_put_autosuspend(ane->dev);

	return err;
}

static long ane_drm_unlocked_ioctl(struct file *file, unsigned int cmd,
				   unsigned long arg)
{
	return ane_drm_ioctl(file, cmd, arg, drm_ioctl);
}

/* 32-bit callers get the same command filter and PM reference. */
#ifdef CONFIG_COMPAT
static long ane_drm_compat_ioctl(struct file *file, unsigned int cmd,
				 unsigned long arg)
{
	return ane_drm_ioctl(file, cmd, arg, drm_compat_ioctl);
}
#else
#define ane_drm_compat_ioctl NULL
#endif

/*
 * Hold power across the close: drm_release frees the file's BOs, and
 * each unmap flushes the DART TLBs. With the device suspended, apple-dart
 * would power the DARTs up and down again for every page. The device
 * reference outlives drm_release, which can drop the last drm_device
 * reference and free ane.
 */
static int ane_drm_release(struct inode *inode, struct file *file)
{
	struct drm_file *priv = file->private_data;
	struct device *dev = get_device(priv->minor->dev->dev);
	int err, pm_err;

	pm_err = pm_runtime_resume_and_get(dev);
	err = drm_release(inode, file);
	if (pm_err >= 0) {
		pm_runtime_mark_last_busy(dev);
		pm_runtime_put_autosuspend(dev);
	}
	put_device(dev);
	return err;
}

static int ane_drm_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct drm_gem_object *gem;
	struct ane_bo *bo;
	int err;

	err = drm_gem_mmap(file, vma);
	if (err < 0)
		return err;

	/*
	 * Set vm_pgoff (used as a fake buffer offset by DRM) to 0 and map the
	 * whole buffer from the start.
	 */
	vma->vm_pgoff = 0;
	gem = vma->vm_private_data;
	bo = to_bo(gem);

	if (vma_pages(vma) == 0)
		return -ENXIO;

	/*
	 * Cacheable CPU mapping when bit 1 of map_mode is set, paired with
	 * IOMMU_CACHE DART descriptors: device accesses cohere with the CPU
	 * caches and read-back stops paying uncached-mode DRAM latency.
	 * Default (bit clear) keeps the write-combine mapping. VM_IO stays
	 * set either way (no struct-page identity is promised).
	 */
	vm_flags_mod(vma, VM_IO | VM_DONTEXPAND | VM_DONTDUMP, VM_PFNMAP);

	if (map_mode & 2)
		vma->vm_page_prot =
			pgprot_decrypted(vm_get_page_prot(vma->vm_flags));
	else {
		vma->vm_page_prot =
			pgprot_writecombine(vm_get_page_prot(vma->vm_flags));
		vma->vm_page_prot = pgprot_decrypted(vma->vm_page_prot);
	}

	return vm_map_pages(vma, bo->pages, bo->npages);
}

static const struct file_operations ane_drm_fops = {
	.owner = THIS_MODULE,
	.fop_flags = FOP_UNSIGNED_OFFSET,
	.open = accel_open,
	.release = ane_drm_release,
	.unlocked_ioctl = ane_drm_unlocked_ioctl,
	.compat_ioctl = ane_drm_compat_ioctl,
	.poll = drm_poll,
	.read = drm_read,
	.llseek = noop_llseek,
	.mmap = ane_drm_mmap,
};

static const struct drm_driver ane_drm_driver = {
	.driver_features = DRIVER_GEM | DRIVER_COMPUTE_ACCEL,
	.open = ane_drm_open,
	.postclose = ane_drm_postclose,
	.ioctls = ane_drm_ioctls,
	.num_ioctls = ARRAY_SIZE(ane_drm_ioctls),
	.fops = &ane_drm_fops,
	.prime_handle_to_fd = drm_gem_prime_handle_to_fd,
	.gem_prime_import_sg_table = ane_gem_prime_import_sg_table,
	.prime_fd_to_handle = drm_gem_prime_fd_to_handle,
	.major = ANE_ABI_MAJOR,
	/* minor 1: SUBMIT_SYNC + GEM PRIME dma-buf export (ABI 1 minor 1). */
	.minor = 1,
	.name = "ane",
	.desc = "Apple Neural Engine driver",
};

static int ane_iommu_domain_init(struct ane_device *ane)
{
	u64 min_iova, limit;

	struct iommu_domain *domain = iommu_get_domain_for_dev(ane->dev);
	if (!domain)
		return -EPROBE_DEFER;

	if (!(domain->pgsize_bitmap & PAGE_SIZE) ||
	    !domain->geometry.force_aperture)
		return -EINVAL;
	min_iova = max_t(u64, domain->geometry.aperture_start, PAGE_SIZE);
	limit = round_down(min_t(u64, domain->geometry.aperture_end, U32_MAX) + 1,
			   PAGE_SIZE);
	if (min_iova >= limit)
		return -EINVAL;
	min_iova = round_up(min_iova, PAGE_SIZE);
	if (min_iova >= limit)
		return -EINVAL;
	ane->domain = domain;
	ane->shift = PAGE_SHIFT;
	ane->space_total_bytes = limit - min_iova;
	drm_mm_init(&ane->mm, min_iova, limit - min_iova);

	return 0;
}

/*
 * The DART page table belongs to the IOMMU domain, which outlives this
 * module: a mapping a previous instance never unmapped (a wedge preserves
 * them) survives a reload, and the first BO_INIT onto it fails with
 * -EEXIST. Clear every mapping inside the still-empty allocator range.
 * The unmap flushes the DART TLBs, so this runs only after runtime
 * resume has powered the engine and its DARTs, and before registration
 * lets a client map anything.
 */
static void ane_iommu_purge_stale(struct ane_device *ane)
{
	struct drm_mm_node *hole;
	u64 start, end;
	unsigned long stale = 0;

	drm_mm_for_each_hole(hole, &ane->mm, start, end)
		stale += ane_iommu_clear_range(ane, start, end);
	if (stale)
		dev_warn(ane->dev,
			 "cleared %lu stale DART mappings from a previous instance\n",
			 stale);
}

static void ane_detach_genpd(struct ane_device *ane)
{
	if (ane->pd_count <= 1)
		return;

	for (int i = ane->pd_count - 1; i >= 0; i--) {
		if (ane->pd_link[i])
			device_link_del(ane->pd_link[i]);
		if (!IS_ERR_OR_NULL(ane->pd_dev[i]))
			dev_pm_domain_detach(ane->pd_dev[i], true);
	}
}

static int ane_attach_genpd(struct ane_device *ane)
{
	struct device *dev = ane->dev;

	ane->pd_count = of_count_phandle_with_args(
		dev->of_node, "power-domains", "#power-domain-cells");
	if (ane->pd_count < 1)
		return ane->pd_count < 0 ? ane->pd_count : -EINVAL;
	if (ane->pd_count == 1)
		return dev->pm_domain ? 0 : -EPROBE_DEFER;

	ane->pd_dev = devm_kcalloc(dev, ane->pd_count, sizeof(*ane->pd_dev),
				   GFP_KERNEL);
	if (!ane->pd_dev)
		return -ENOMEM;

	ane->pd_link = devm_kcalloc(dev, ane->pd_count, sizeof(*ane->pd_link),
				    GFP_KERNEL);
	if (!ane->pd_link)
		return -ENOMEM;

	for (int i = 0; i < ane->pd_count; i++) {
		ane->pd_dev[i] = dev_pm_domain_attach_by_id(dev, i);
		if (IS_ERR(ane->pd_dev[i])) {
			ane_detach_genpd(ane);
			return PTR_ERR(ane->pd_dev[i]);
		}

		ane->pd_link[i] =
			device_link_add(dev, ane->pd_dev[i],
					DL_FLAG_STATELESS | DL_FLAG_PM_RUNTIME |
						DL_FLAG_RPM_ACTIVE);
		if (!ane->pd_link[i]) {
			ane_detach_genpd(ane);
			return -EINVAL;
		}
	}

	return 0;
}

/*
 * Per-SoC support descriptor, one per Linux `compatible`.
 *
 * Everything the probe needs except the SET block is derived from the
 * device tree by design: DART topology from "iommus", power wiring from
 * "power-domains", the engine window from "reg", the IRQ by name. Board
 * facts belong in the overlay, not in compiled constants. The SET block
 * base comes from the node's own "set" reg window (the T602x overlays
 * have always named it; the T600x overlays name it since the die-1
 * overlays, docs/ultra-die1.md §2) and falls back to the descriptor's
 * die-0 constant for trees without one. Only a base that has proven the
 * address on hardware (m1n1 proxyclient ANE.ps_map, then a bound device)
 * or decodes one from a measured capture may enter the qualification
 * table. A guessed SET base is not a bug but a brick: direct writes to
 * the block external-abort the SoC (T6001 named by netconsole
 * 2026-09-16, PS_SET0 down at 0x28e08c000; T8103 same mechanism at
 * 0x23b70c000), which is why a base outside the table refuses to bind
 * instead of being carried as a guess.
 *
 * Qualification tiers:
 *  ANE_QUALIFIED   — execution proven on this silicon; binds normally.
 *  ANE_RECOGNIZED  — constants present, never run on hardware; binds
 *                    only with ane.allow_unqualified=1, loudly.
 *  ANE_UNSUPPORTED — no proven constants; refuses and names the data
 *                    needed to advance the port.
 */
enum ane_qual {
	ANE_QUALIFIED,
	ANE_RECOGNIZED,
	ANE_UNSUPPORTED,
};

struct ane_soc {
	/* Die-0 SET base; the fallback when the node has no "set" reg. */
	phys_addr_t ps_base;
	enum ane_qual qual;
	/* True when the tm/tq register file survives a genpd cycle in
	 * retention and recovery must drain it (see ane_tm_drain_retained). */
	bool tm_retention;
};

/* Die-keyed qualification (docs/ultra-die1.md §2): (compatible, SET base)
 * -> tier. The T600x die-1 rows carry the measured +0x20_0000_0000
 * translation of die 0 (receipts/2026-10-03-ultra-die1: engine, pmgr and
 * SET windows of ane2 on the live M1 Ultra); qualified by live M1 Ultra
 * die-1 bit-exact runs (#460, #490). Aurora's die-1 engine nodes carry
 * t6001-ane (t6002-peripherals.dtsi); the t6000-ane die-1 row stays for
 * trees that still name them t6000-ane. The die-0 rows are the descriptors' tiers. */
struct ane_soc_qual {
	const char *compatible;
	phys_addr_t ps_base;
	enum ane_qual qual;
};

static const struct ane_soc_qual ane_qual_table[] = {
	{ "apple,t8103-ane", 0x23b70c000ULL, ANE_QUALIFIED },
	{ "apple,t6000-ane", 0x28e08c000ULL, ANE_QUALIFIED },
	{ "apple,t6000-ane", 0x228e08c000ULL, ANE_QUALIFIED },
	{ "apple,t6001-ane", 0x228e08c000ULL, ANE_QUALIFIED },
	{ "apple,t6021-ane", 0x28e08c000ULL, ANE_RECOGNIZED },
};

static enum ane_qual ane_qual_for(const char *compatible, phys_addr_t ps_base)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(ane_qual_table); i++)
		if (!strcmp(ane_qual_table[i].compatible, compatible) &&
		    ane_qual_table[i].ps_base == ps_base)
			return ane_qual_table[i].qual;
	return ANE_UNSUPPORTED;
}

static bool allow_unqualified;
module_param(allow_unqualified, bool, 0444);
MODULE_PARM_DESC(allow_unqualified,
		 "Bind recognized-but-unproven ANE SoCs (unverified SET base: external-abort risk)");

static const struct ane_soc ane_soc_t8103 = {
	/* M1 (m1-test-host). SET block mapped read-only for the recovery ACTUAL
	 * log and the powered-on guard. Execution proven in the fleet. The
	 * tm/tq file retains queue state through the partition cycle after
	 * all (DART-fault receipts 2026-11-23: "tm not idle after
	 * reset" and dead-task fetches re-firing on re-power), so recovery
	 * must drain it exactly like T600x. */
	.ps_base = 0x23b70c000ULL,
	.qual = ANE_QUALIFIED,
	.tm_retention = true,
};

static const struct ane_soc ane_soc_t6000 = {
	/* M1 Pro, M1 Max and M1 Ultra die 0 share this compatible and SET base
	 * (proven on T6001/t6001-test-host); M1 Pro and M1 Ultra are untested. */
	.ps_base = 0x28e08c000ULL,
	.qual = ANE_QUALIFIED,
	.tm_retention = true,
};

static const struct ane_soc ane_soc_t6020 = {
	/* M2 Pro (t6020). Community device-tree captures exist, but the
	 * SET base is unproven and the H14 compiler backend is unqualified:
	 * no constants may enter here yet. */
	.ps_base = 0,
	.qual = ANE_UNSUPPORTED,
};

static const struct ane_soc ane_soc_t6021 = {
	/* M2 Max (T6021, t6021-test-host). SET window 0x8e08c000 = pmgr base
	 * 0x8e080000 + 0xc000, present in ane0's own reg in the recorded captures
	 * of both 26.6.2 and shipped (2026-09-18, 11/11 derivation-input
	 * checks each, zero delta); the Linux translation reuses the pmgr
	 * high bits proven on T6000/T6020 rows (low-32 match) ->
	 * 0x28e08c000. Recognized, not qualified: constants complete, but
	 * no Linux execution yet, and the t6021 pwrstate word layout
	 * (which of set0/base/set1..4 sits at which offset — macOS-side
	 * capture cannot see it) is unverified; the first probe resume
	 * logs the ACTUAL nibbles through this window as the Linux-side
	 * probe (receipt 2026-09-18-t6021-driver-entry-prepared.md).
	 * Promotion to ANE_QUALIFIED needs an exact run on this silicon. */
	.ps_base = 0x28e08c000ULL,
	.qual = ANE_RECOGNIZED,
};

static const struct ane_soc ane_soc_t6001 = {
	/* The second T600x engine and both T6002 die-1 engines carry
	 * "apple,t6001-ane" (t6001- and t6002-peripherals.dtsi on aurora
	 * integration/aurora: ane1 on T6000/T6001, ane1/ane2/ane3 on
	 * T6002). Those nodes name no "set" window, so ps_base falls back
	 * here: zero keeps ane1/ane3 UNSUPPORTED until a proven base is
	 * measured, and ane2 only reaches the die-1 table row once its
	 * node carries the 0x28e08c000 die-relative window (phys
	 * 0x228e08c000 through the die-1 ranges). */
	.ps_base = 0,
	.qual = ANE_UNSUPPORTED,
	.tm_retention = true,
};

static const struct of_device_id ane_of_match[] = {
	{ .compatible = "apple,t8103-ane", .data = &ane_soc_t8103 },
	{ .compatible = "apple,t6000-ane", .data = &ane_soc_t6000 },
	{ .compatible = "apple,t6001-ane", .data = &ane_soc_t6001 },
	{ .compatible = "apple,t6020-ane", .data = &ane_soc_t6020 },
	{ .compatible = "apple,t6021-ane", .data = &ane_soc_t6021 },
	{}
};

MODULE_DEVICE_TABLE(of, ane_of_match);

static int ane_platform_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	const struct of_device_id *id = of_match_device(ane_of_match, dev);
	const struct ane_soc *soc = id->data;
	struct resource *set;
	phys_addr_t ps_base;
	enum ane_qual qual;
	struct ane_device *ane;
	struct drm_device *drm;
	int err;

	/* The SET base is the node's own window when the overlay names one
	 * ("set"), else the descriptor's die-0 constant — and only a base
	 * in the qualification table may bind (see the table above). */
	set = platform_get_resource_byname(pdev, IORESOURCE_MEM, "set");
	ps_base = set ? set->start : soc->ps_base;
	qual = ane_qual_for(id->compatible, ps_base);

	/* Tier gate before any power-domain, MMIO or IRQ interaction: an
	 * unqualified SoC must fail cleanly, never half-probe. */
	if (qual == ANE_UNSUPPORTED) {
		if (soc->qual == ANE_UNSUPPORTED)
			dev_err(dev,
				"%s: unsupported ANE: no proven SET-block base (a guessed base external-aborts the SoC); not binding. To advance this port, run the mlx-omarchy quick collector (scripts/collect_quick.py: captures ANE/DART/PMGR/AIC device-tree data, no driver needed) and submit the capture\n",
				id->compatible);
		else
			dev_err(dev,
				"%ps: SET base not a proven die base for %s (ane_qual_table); not binding\n",
				&ps_base, id->compatible);
		return -ENODEV;
	}
	if (qual == ANE_RECOGNIZED && !allow_unqualified) {
		dev_err(dev,
			"%s: recognized but unqualified: constants present, execution never proven on this silicon; not binding. Override with ane.allow_unqualified=1, or prove a run and report it\n",
			id->compatible);
		return -ENODEV;
	}
	if (qual == ANE_RECOGNIZED)
		dev_warn(dev,
			 "%s: UNQUALIFIED bind forced by allow_unqualified: no execution proven on this silicon — SET-block base and board topology unverified\n",
			 id->compatible);

	ane = devm_drm_dev_alloc(dev, &ane_drm_driver, struct ane_device, drm);
	if (IS_ERR(ane))
		return PTR_ERR(ane);

	platform_set_drvdata(pdev, ane);
	ane->dev = dev;

	drm = &ane->drm;
	drm->dev_private = ane;

	atomic_set(&ane->wedged, 0);
	ane->tm_retention = soc->tm_retention;

	/* Managed power first: genpd links hold the ANE/DART supplier
	 * topology awake before any register is touched. */
	err = ane_attach_genpd(ane);
	if (err < 0) {
		dev_err(dev, "failed to attach power domains\n");
		return err;
	}

	ane->irq = platform_get_irq_byname(pdev, "ane");
	if (ane->irq < 0) {
		err = ane->irq;
		goto detach_boost;
	}
	/* Polled completion design: the engine IRQ is validated but never
	 * requested here. A DART fault IRQ stays owned by apple-dart. During
	 * a job this driver masks it, and on a fault restores that stream. */

	/* Mapping only; no register access happens while unpowered. */
	ane->engine = devm_platform_ioremap_resource_byname(pdev, "engine");
	if (IS_ERR(ane->engine)) {
		err = PTR_ERR(ane->engine);
		goto detach_boost;
	}

	/* M1n1 keys the SET block by ADT node name (ANE.ps_map); the base
	 * comes from the node's "set" reg or the descriptor (the gate
	 * above). Mapped read-only, always:
	 * recovery logs its ACTUAL nibbles beside every engine write and
	 * refuses engine MMIO unless the islands read powered on. Unmapped
	 * is tolerated: recovery then just skips the check. */
	ane->ps_base = ps_base;
	if (ane->ps_base)
		ane->ps = devm_ioremap(dev, ane->ps_base, 0x38);

	mutex_init(&ane->iommu_lock);
	mutex_init(&ane->engine_lock);
	INIT_LIST_HEAD(&ane->bo_list);
	INIT_LIST_HEAD(&ane->preserved_list);
	INIT_DELAYED_WORK(&ane->recover_work, ane_recover_work_fn);
	err = ane_boost_init(ane);
	if (err < 0)
		goto detach_boost;
	err = ane_dvfs_init(ane);
	if (err < 0)
		goto detach_boost;

	/*
	 * Kernel-owned IOMMU domain. Defers until every "iommus" provider
	 * has attached. There is deliberately no fallback to direct DART
	 * programming for mappings: without providers this driver must not
	 * bind. Fault recovery only rewrites the TTBR and TCR the provider
	 * already installed.
	 */
	err = ane_iommu_domain_init(ane);
	if (err < 0)
		goto detach_dvfs;

	/*
	 * Managed runtime PM from here on. This resume is what raises the
	 * ANE partition: genpd powers the domain when the device resumes
	 * (through the platform bus for one power-domain entry, through the
	 * supplier links for several), and .runtime_resume then does the
	 * first engine MMIO. Marking the device active up front skips that
	 * resume, and on T6001 the engine window external-aborts while its
	 * partition is gated. Probe drops its reference at the end and the
	 * device autosuspends autosuspend_ms after its last use; a negative
	 * delay (autosuspend_ms=0) makes the PM core hold it powered.
	 */
	pm_runtime_set_autosuspend_delay(dev,
					 autosuspend_ms > 0 ? autosuspend_ms : -1);
	pm_runtime_use_autosuspend(dev);
	pm_runtime_enable(dev);
	err = pm_runtime_resume_and_get(dev);
	if (err < 0)
		goto disable_pm;

	ane_iommu_purge_stale(ane);
	err = ane_dart_init(ane);
	if (err < 0)
		goto put_pm;

	err = drm_dev_register(drm, 0);
	if (err < 0)
		goto put_pm;

	err = ane_stats_init(ane);
	if (err < 0)
		goto unregister;

	dev_info(dev, "loaded ane\n");

	pm_runtime_mark_last_busy(dev);
	pm_runtime_put_autosuspend(dev);
	return 0;

unregister:
	drm_dev_unregister(drm);
put_pm:
	pm_runtime_put_noidle(dev);
disable_pm:
	pm_runtime_disable(dev);
	pm_runtime_dont_use_autosuspend(dev);
	drm_mm_takedown(&ane->mm);
detach_dvfs:
	ane_dvfs_exit(ane);
detach_boost:
	ane_boost_exit(ane);
	ane_detach_genpd(ane);
	return err;
}

static void ane_platform_remove(struct platform_device *pdev)
{
	struct ane_device *ane = platform_get_drvdata(pdev);
	struct ane_bo *bo, *tmp;

	/* Powered and pinned for the teardown: the unmaps below flush the
	 * DART TLBs, and no autosuspend may race the genpd detach. */
	pm_runtime_get_sync(ane->dev);

	/* The recovery retry takes engine_lock and pm references; it must
	 * be gone before either is dismantled. A recover call that queued
	 * work between this cancel and removed = true below is caught by
	 * the work's own removed check. */
	cancel_delayed_work_sync(&ane->recover_work);

	mutex_lock(&ane->engine_lock);
	ane->removed = true;
	drm_dev_unplug(&ane->drm);

	/* The DVFS release writes the PTD window in the pms_sram domain,
	 * which the quiesce below gates: undo the level first, the order
	 * runtime suspend uses. A wedged device keeps its level, as
	 * runtime suspend does, since the teardown stops at the bail-out. */
	if (!atomic_read(&ane->wedged))
		ane_dvfs_exit(ane);

	/* Quiesce before any DART teardown: a firmware stream still
	 * fetching a retained or timed-out task must not outlive the BO
	 * IOVAs it translates (fault receipt 2026-11-23: dead tasks
	 * kept DMA-ing stale descriptors after unload, "NO PTE FOR IOVA"
	 * on the ANE DARTs). Runs for the wedged bail-out too, so forced
	 * removal at least leaves a stopped engine. */
	if (ane_tm_quiesce(ane))
		dev_warn(ane->dev,
			 "engine quiesce failed; continuing teardown\n");

	/* Returning cannot stop forced removal or its devres cleanup. */
	if (atomic_read(&ane->wedged)) {
		dev_err(ane->dev,
			"forced removal of a wedged device is unsafe; reboot required\n");
		mutex_unlock(&ane->engine_lock);
		return;
	}

	ane_stats_exit(ane);

	list_for_each_entry_safe(bo, tmp, &ane->bo_list, node)
		ane_iommu_unmap_pages(ane, bo);
	ane_reclaim_preserved(ane);
	drm_mm_takedown(&ane->mm);

	ane_boost_exit(ane);
	ane_detach_genpd(ane);

	pm_runtime_disable(ane->dev);
	pm_runtime_dont_use_autosuspend(ane->dev);
	pm_runtime_put_noidle(ane->dev);
	mutex_unlock(&ane->engine_lock);

	/* removed is visible now; a work queued in the window above exits
	 * on the check under engine_lock — this only waits for it. */
	cancel_delayed_work_sync(&ane->recover_work);
}

static int __maybe_unused ane_runtime_suspend(struct device *dev)
{
	struct ane_device *ane = dev_get_drvdata(dev);

	/* Veto gating while the engine may be DMA-active: there is no
	 * documented abort/reset to establish quiescence first -- except
	 * when recovery is power-cycling a wedged engine to establish
	 * exactly that quiescence, or after such a cycle already gated it.
	 * Then this suspend is recovery's second stage: the full power-off
	 * that clears the retained task manager (ane_tm_recover). */
	if (atomic_read(&ane->wedged) && !ane->recovering) {
		if (!READ_ONCE(ane->quiesced))
			return -EBUSY;
		WRITE_ONCE(ane->por_pending, true);
	}

	ane_dvfs_down(ane);
	return 0;
}

static int __maybe_unused ane_runtime_resume(struct device *dev)
{
	struct ane_device *ane = dev_get_drvdata(dev);
	bool first = !ane->tm_status_known;

	/* The only path that touches the engine while its partition comes
	 * up: probe's first resume and every later ungate land here. Every
	 * translation is owned by the IOMMU providers. */
	if (first) {
		/* Bisect order, each stage named before it runs: genpd
		 * raise is already complete when this callback runs; the
		 * SET window reads come first (pmgr class, always safe
		 * per T6001/T8103 bisect evidence), then the engine. A
		 * hard reset after the last off-box line names the
		 * killing access exactly (T6021 console bring-up). */
		struct resource *eng = platform_get_resource_byname(
			to_platform_device(dev), IORESOURCE_MEM, "engine");

		dev_dbg(dev,
			"ANE-resume: genpd raise complete; SET window probe next\n");
		ane_ps_act_probe(ane);

		dev_dbg(dev,
			"ANE-resume: SET window probed; first engine access next (TM_TQ_EN tm+0x0c @ engine %pr + 0x2000c)\n",
			eng);
	}

	ane_tm_enable(ane, first);

	/* First enable is the engine's fresh signature; recovery compares
	 * its post-reset status against it. */
	if (!ane->tm_status_known) {
		dev_dbg(dev, "ANE-resume: enable writes survived; TM_STATUS read next\n");
		ane->tm_status_fresh = ane_tm_status(ane);
		ane->tm_status_known = true;
		/* Linux-side pwrstate probe: ACTUAL nibbles read through
		 * the SoC descriptor's SET window while the partition is
		 * raised. 0xffffff means the mapped window is the live
		 * pmgr SET block with every word on; anything else names
		 * the t6021 word layout to fix before promotion. */
		dev_dbg(dev, "ANERD ps probe act=%#x\n", ane_ps_act(ane));
	}

	ane_dvfs_up(ane);
	return 0;
}

// clang-format off
static const struct dev_pm_ops ane_pm_ops = {
	SET_RUNTIME_PM_OPS(ane_runtime_suspend, ane_runtime_resume, NULL)
	SET_SYSTEM_SLEEP_PM_OPS(pm_runtime_force_suspend, pm_runtime_force_resume)
};
// clang-format on

static struct platform_driver ane_platform_driver = {
    .probe  = ane_platform_probe,
    .remove = ane_platform_remove,
    .driver =
	{
	    .name	    = "ane",
	    .suppress_bind_attrs = true,
	    .dev_groups     = ane_dev_groups,
	    .pm             = pm_ptr(&ane_pm_ops),
	    .of_match_table = ane_of_match,
	},
};

module_platform_driver(ane_platform_driver);

MODULE_AUTHOR("Eileen Yoon <eyn@gmx.com>");
MODULE_DESCRIPTION("Apple Neural Engine driver");
MODULE_VERSION(ANE_MODULE_VERSION);
MODULE_LICENSE("Dual MIT/GPL");
/* dma-buf export (dma_buf_export, GEM PRIME) lives in the DMA_BUF namespace. */
MODULE_IMPORT_NS("DMA_BUF");
