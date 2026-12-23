// SPDX-License-Identifier: GPL-2.0-only OR MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#include <linux/device.h>
#include <linux/iopoll.h>
#include <linux/pm_runtime.h>
#include <linux/module.h>
#include "ane_tm.h"

#define ANE_TM_TIMEOUT_MIN_MS 100
#define ANE_TM_TIMEOUT_MAX_MS 10000
static unsigned int tm_timeout_ms = 1000;

static int ane_tm_timeout_set(const char *val, const struct kernel_param *kp)
{
	unsigned int timeout_ms;
	int err;

	err = kstrtouint(val, 0, &timeout_ms);
	if (err)
		return err;
	if (timeout_ms < ANE_TM_TIMEOUT_MIN_MS || timeout_ms > ANE_TM_TIMEOUT_MAX_MS)
		return -EINVAL;
	WRITE_ONCE(*(unsigned int *)kp->arg, timeout_ms);
	return 0;
}

static const struct kernel_param_ops ane_tm_timeout_ops = {
	.set = ane_tm_timeout_set,
	.get = param_get_uint,
};

module_param_cb(tm_timeout_ms, &ane_tm_timeout_ops, &tm_timeout_ms, 0644);
MODULE_PARM_DESC(tm_timeout_ms, "M1 task completion timeout in ms (100-10000, default 1000)");

/* A completion that used most of its timeout budget is the interesting
 * tm_timeout_ms data point: the program succeeded but the next slower
 * one becomes a -ETIMEDOUT. Ratelimited so a chatty workload cannot
 * spam the log. */
static bool ane_tm_slow_complete(u64 elapsed_us, unsigned int timeout_ms)
{
	return elapsed_us > (u64)timeout_ms * 750;
}

#define ANE_TQ_COUNT 8
static const int TQ_PRTY_TABLE[ANE_TQ_COUNT] = { 0x1, 0x2, 0x3,	 0x4,
						 0x5, 0x6, 0x1e, 0x1f };

#define ANE_TM_BASE		  0x20000
#define ANE_TQ_BASE		  0x21000

#define TM_ADDR			  0x0
#define TM_INFO			  0x4
#define TM_PUSH			  0x8
#define TM_TQ_EN		  0xc

#define TM_IRQ_EVTC(line)	  (0x14 + (line * 0x14))
#define TM_IRQ_INFO(line)	  (0x18 + (line * 0x14))
#define TM_IRQ_UNK1(line)	  (0x1c + (line * 0x14))
#define TM_IRQ_TMST(line)	  (0x20 + (line * 0x14))
#define TM_IRQ_UNK2(line)	  (0x24 + (line * 0x14))

#define TM_COMMITTED		  0x44
#define TM_STATUS		  0x54
#define TM_ERROR1		  0x58
#define TM_ERROR2		  0x5c
#define TM_ERROR3		  0x60
#define TM_IRQ_EN1		  0x68
#define TM_IRQ_ACK		  0x6c
#define TM_IRQ_EN2		  0x70

#define TQ_STATUS(qid)		  (0x000 + (qid * 0x148))
#define TQ_PRTY(qid)		  (0x010 + (qid * 0x148))
#define TQ_VACANT(qid)		  (0x014 + (qid * 0x148))
#define TQ_INFO(qid)		  (0x01c + (qid * 0x148))

#define TQ_BAR1(qid, bdx)	  (0x020 + (qid * 0x148) + (bdx * 0x4))
#define TQ_NID1(qid)		  (0x0a0 + (qid * 0x148))
#define TQ_SIZE2(qid)		  (0x0a4 + (qid * 0x148))
#define TQ_ADDR2(qid)		  (0x0a8 + (qid * 0x148))

#define TQ_BAR2(qid, bdx)	  (0x0ac + (qid * 0x148) + (bdx * 0x4))
#define TQ_NID2(qid)		  (0x12c + (qid * 0x148))
#define TQ_SIZE1(qid)		  (0x130 + (qid * 0x148))
#define TQ_ADDR1(qid)		  (0x134 + (qid * 0x148))

#define TM_IS_IDLE		  0x1
#define TM_IS_FINE		  0x22222222

#define tm_read32(ane, off)	  (readl(ane->engine + ANE_TM_BASE + off))
#define tq_read32(ane, off)	  (readl(ane->engine + ANE_TQ_BASE + off))
#define tm_write32(ane, off, val) (writel(val, ane->engine + ANE_TM_BASE + off))
#define tq_write32(ane, off, val) (writel(val, ane->engine + ANE_TQ_BASE + off))

/*
 * The base-address words of a queue entry: write only the ones that changed.
 *
 * ane_tm_enqueue() writes 36 registers for every job through a non-posted mapping, and ANE_TILE_COUNT (32) of them
 * are the TQ_BAR1 words. On the 16-inch M1 Max the 36 writes take 12.5 to 12.7 us (2026-12-23,
 * receipts/2026-12-23-m1max-tq-bar-shadow), about a fifth of a lean one-task job.
 *
 *   0  write every word for every job
 *   1  skip a word that is 0 in this job and was 0 when this driver last wrote it: a channel the last job had no
 *      buffer on and this job has none on either. The 0 is not an address; a program that read through such a
 *      channel would fault with every word written, too. Words of channels in use are written for every job.
 *   2  skip every word that equals the value this driver last wrote, the non-zero ones too (the same buffer on
 *      the same channel in two jobs running). This needs the queue to take a job's addresses from the registers
 *      as they stand, not from the writes: run 3 on the chip first.
 *   3  audit: write every word as 0 does, and first read back each word 2 would have skipped; a register that
 *      agrees with the driver's copy is counted as verified, one that disagrees as a mismatch, and reported.
 *      The engine sees exactly what it sees at 0.
 *
 * The driver's copy is dropped wherever the queue file may have changed behind it: when the task manager is armed
 * (every runtime resume and every recovery), before a partition cycle or a quiesce, and after a job that did not
 * complete cleanly. The next job then writes all 32 words. The counts are in the device's tq_bar file.
 */
#define ANE_TQ_BAR_ALL		0
#define ANE_TQ_BAR_UNUSED	1
#define ANE_TQ_BAR_UNCHANGED	2
#define ANE_TQ_BAR_AUDIT	3
static unsigned int tq_bar_cache = ANE_TQ_BAR_ALL;

static int ane_tq_bar_cache_set(const char *val, const struct kernel_param *kp)
{
	unsigned int mode;
	int err;

	err = kstrtouint(val, 0, &mode);
	if (err)
		return err;
	if (mode > ANE_TQ_BAR_AUDIT)
		return -EINVAL;
	WRITE_ONCE(*(unsigned int *)kp->arg, mode);
	return 0;
}

static const struct kernel_param_ops ane_tq_bar_cache_ops = {
	.set = ane_tq_bar_cache_set,
	.get = param_get_uint,
};

module_param_cb(tq_bar_cache, &ane_tq_bar_cache_ops, &tq_bar_cache, 0644);
MODULE_PARM_DESC(tq_bar_cache,
		 "queue base-address words per job: 0 write all 32 (default), 1 skip the channels that stay unused, 2 skip every unchanged word, 3 write all and read back the ones 2 would skip");

unsigned int ane_tm_bar_cache_mode(void)
{
	return READ_ONCE(tq_bar_cache);
}

/* The queue file may no longer hold what this driver wrote. */
static void ane_tq_bar_forget(struct ane_device *ane)
{
	ane->tq_bar.valid = false;
}

/* The ane SET block (m1n1 ANE.ps_map) maps the pmgr power-state words
 * for this engine (set0, base, set1..4). pmgr reads are always safe and
 * give recovery its ACTUAL power evidence; the SET words themselves are
 * firmware-locked: a direct write external-aborts the SoC. Bisect
 * evidence, 2026-09-16: the T6001 kill is netconsole-named at
 * 0x28e08c000 (PS_SET0 down, all sets gated); T8103 hard-reset the same
 * way at 0x23b70c000 with the 95dbcf3-era gate armed. No code here ever
 * writes the SET block. */
#define ANE_PS_ACTUAL_MASK	  0xf0
#define ANE_PS_WORDS		  6 /* set0, base, set1..4 */

/* ACTUAL nibble of each SET word, word 0 in the low nibble; 0 when the
 * SET block is unmapped. pmgr registers only: engine MMIO is never
 * read for power state (a readl through a warm gate external-aborts
 * and hard-resets the machine). */
u32 ane_ps_act(struct ane_device *ane)
{
	u32 v = 0;
	int i;

	if (!ane->ps)
		return 0;
	for (i = 0; i < ANE_PS_WORDS; i++)
		v |= ((readl(ane->ps + i * 8) & ANE_PS_ACTUAL_MASK) >> 4)
		     << (i * 4);
	return v;
}

/* Bisect probe: per-word named reads of the SET window. Each word logs
 * before its readl, so a window whose address does not decode on this
 * SoC is named by the last off-box line (word index + byte offset)
 * instead of a silent hard reset between two other prints. The lines
 * are debug messages: dynamic debug turns them on. */
u32 ane_ps_act_probe(struct ane_device *ane)
{
	u32 v = 0;
	int i;

	if (!ane->ps) {
		dev_dbg(ane->dev, "ps probe: SET window unmapped\n");
		return 0;
	}
	dev_dbg(ane->dev, "ps probe: SET window at %pap, %d words\n",
		&ane->ps_base, ANE_PS_WORDS);
	for (i = 0; i < ANE_PS_WORDS; i++) {
		u32 w;

		dev_dbg(ane->dev, "ps probe: word %d @ ps+0x%02x reading\n",
			i, i * 8);
		w = readl(ane->ps + i * 8);
		v |= ((w & ANE_PS_ACTUAL_MASK) >> 4) << (i * 4);
		dev_dbg(ane->dev, "ps probe: word %d -> %#x\n", i, w);
	}
	return v;
}

/* Recovery-path MMIO logging. Every write prints before and after, and
 * every engine read prints its value, each line carrying the pmgr
 * ACTUAL of the owning partitions. A write that external-aborts the
 * SoC is then named by the last line the off-box netconsole carried,
 * and the bisect starts from that register instead of a guess. The
 * lines are debug messages: dynamic debug turns them on. */
static void ane_rec_writel(struct ane_device *ane, const char *reg,
			   void __iomem *addr, u32 val)
{
	dev_dbg(ane->dev, "ANEWR %s <- %#x (ps act %#x)\n", reg, val,
		ane_ps_act(ane));
	writel(val, addr);
	dev_dbg(ane->dev, "ANEWR %s wrote (ps act %#x)\n", reg,
		ane_ps_act(ane));
}

static u32 ane_rec_read32(struct ane_device *ane, const char *reg,
			  void __iomem *addr)
{
	u32 val = readl(addr);

	dev_dbg(ane->dev, "ANERD %s -> %#x (ps act %#x)\n", reg, val,
		ane_ps_act(ane));
	return val;
}

u32 ane_tm_ps_act(struct ane_device *ane)
{
	return ane_ps_act(ane);
}

void ane_tm_enable(struct ane_device *ane, bool rec)
{
	void __iomem *tq_en = ane->engine + ANE_TM_BASE + TM_TQ_EN;
	u32 val = rec ? ane_rec_read32(ane, "TM_TQ_EN tm+0x0c", tq_en)
		      : readl(tq_en);
	char reg[24];

	ane_tq_bar_forget(ane);
	val |= 0x1000;
	if (rec)
		ane_rec_writel(ane, "TM_TQ_EN tm+0x0c", tq_en, val);
	else
		writel(val, tq_en);

	for (int qid = 0; qid < ANE_TQ_COUNT; qid++) {
		void __iomem *prty =
			ane->engine + ANE_TQ_BASE + TQ_PRTY(qid);

		if (rec) {
			snprintf(reg, sizeof(reg), "TQ_PRTY[%d] tq+%#x", qid,
				 TQ_PRTY(qid));
			ane_rec_writel(ane, reg, prty, TQ_PRTY_TABLE[qid]);
		} else {
			writel(TQ_PRTY_TABLE[qid], prty);
		}
	}

	if (rec) {
		ane_rec_writel(ane, "TM_IRQ_EN1 tm+0x68",
			       ane->engine + ANE_TM_BASE + TM_IRQ_EN1,
			       0x4000000);
		ane_rec_writel(ane, "TM_IRQ_EN2 tm+0x70",
			       ane->engine + ANE_TM_BASE + TM_IRQ_EN2, 0x6);
	} else {
		tm_write32(ane, TM_IRQ_EN1, 0x4000000);
		tm_write32(ane, TM_IRQ_EN2, 0x6);
	}
}

u32 ane_tm_status(struct ane_device *ane)
{
	return tm_read32(ane, TM_STATUS);
}

int ane_tm_enqueue(struct ane_device *ane, struct ane_request *req)
{
	struct ane_tq_bar *sh = &ane->tq_bar;
	unsigned int mode = READ_ONCE(tq_bar_cache);
	int qid = req->qid;
	bool known = mode != ANE_TQ_BAR_ALL && sh->valid && sh->qid == qid;

	tq_write32(ane, TQ_STATUS(qid), 0x1);

	for (int bdx = 0; bdx < ANE_TILE_COUNT; bdx++) {
		u32 want = req->bar[bdx];

		if (known && sh->val[bdx] == want) {
			u32 have;

			if (mode == ANE_TQ_BAR_UNCHANGED ||
			    (mode == ANE_TQ_BAR_UNUSED && !want)) {
				sh->skipped++;
				sh->skipped_nonzero += want != 0;
				continue;
			}
			if (mode == ANE_TQ_BAR_AUDIT) {
				have = tq_read32(ane, TQ_BAR1(qid, bdx));
				if (have == want) {
					sh->verified++;
					sh->verified_nonzero += want != 0;
				} else {
					sh->mismatch++;
					dev_warn_ratelimited(ane->dev,
							     "TQ_BAR1[%d] reads %#x, last written %#x\n",
							     bdx, have, want);
				}
			}
		}
		tq_write32(ane, TQ_BAR1(qid, bdx), want);
		sh->val[bdx] = want;
		sh->written++;
	}
	sh->qid = qid;
	sh->valid = true;

	tq_write32(ane, TQ_SIZE1(qid), ((req->td_size >> 2) - 1) << 0x10);
	tq_write32(ane, TQ_ADDR1(qid), req->btsp_iova);
	tq_write32(ane, TQ_NID1(qid), (req->nid & 0xff) << 8 | 1);

	return 0;
}

static void ane_tm_push_tq(struct ane_device *ane, struct ane_request *req)
{
	int qid = req->qid;
	tm_write32(ane, TM_ADDR, tq_read32(ane, TQ_ADDR1(qid)));
	tm_write32(ane, TM_INFO, tq_read32(ane, TQ_SIZE1(qid)) | req->td_count);
	tm_write32(ane, TM_PUSH, TQ_PRTY_TABLE[qid] | (qid & 7) << 8); // magic
}

/*
 * Last TMST raw tick read from TM_IRQ_TMST in the latest event drain.
 * Captured here so ane_drv.c stats glue can record it without
 * changing the existing collection shape. Unit is unknown — the spec
 * treats it as a raw tick (the file header line labels it so).
 */
u32 ane_last_tmst;

static int ane_tm_collect_events(struct ane_device *ane,
				 struct ane_request *req, u32 *finished)
{
	for (unsigned int line = 0; line < 2; line++) {
		u32 count = tm_read32(ane, TM_IRQ_EVTC(line));

		if (count > 64) {
			ane->last_overflow = (line << 31) | (count & 0x7fffffff);
			return -EIO;
		}
		for (u32 n = 0; n < count; n++) {
			u32 info = tm_read32(ane, TM_IRQ_INFO(line));

			tm_read32(ane, TM_IRQ_UNK1(line));
			ane_last_tmst = tm_read32(ane, TM_IRQ_TMST(line));
			tm_read32(ane, TM_IRQ_UNK2(line));
			ane->last_info = info;
			if (req && info == (0x05000000 | (req->nid << 16) |
					    (req->td_count - 1)))
				*finished |= BIT(line);
		}
	}
	tm_write32(ane, TM_IRQ_ACK, tm_read32(ane, TM_IRQ_ACK) | 2);
	return *finished == 3 && (tm_read32(ane, TM_STATUS) & TM_IS_IDLE);
}

/* Stop polling on a DART fault before accessing the engine. */
static int ane_tm_poll_step(struct ane_device *ane, struct ane_request *req,
			    u32 *finished)
{
	if (ane_dart_faulted(ane, NULL, NULL))
		return -EIO;
	return ane_tm_collect_events(ane, req, finished);
}

int ane_tm_execute(struct ane_device *ane, struct ane_request *req,
			   u64 *push_ns)
{
	u32 finished = 0;
	u32 fault_status = 0;
	u64 fault_iova = 0;
	struct ane_dart_scratch scratch[ANE_DART_SCRATCH_MAX];
	int scratch_pages = 0;
	bool faulted = false;
	const char *why = "timeout";
	int err, status;
	unsigned int timeout_ms = READ_ONCE(tm_timeout_ms);
	u64 elapsed_us;
	ktime_t start, deadline;

	lockdep_assert_held(&ane->engine_lock);
	ane_dart_mask(ane);
	ane->last_overflow = 0;
	ane->last_info = 0;

	err = ane_tm_collect_events(ane, NULL, &finished);
	if (err < 0) {
		why = "event overflow before push";
		goto wedge;
	}
	wmb();
	start = ktime_get();
	deadline = ktime_add_ms(start, timeout_ms);
	ane_tm_push_tq(ane, req);
	/* The doorbell write is the execution start the driver can see: the
	 * firmware begins the job here. Reported to the stats glue so start_ns
	 * can carry a real stamp distinct from submit_ns. */
	if (push_ns)
		*push_ns = ktime_get();

	for (;;) {
		s64 remaining_us = ktime_us_delta(deadline, ktime_get());

		if (remaining_us <= 0) {
			err = -ETIMEDOUT;
			break;
		}

		/* Latch-first completion poll. Engine register reads hang
		 * the M1 test host once a DART fault has landed (lockups 1
		 * and 3: the journal ends inside the 1-microsecond
		 * completion poll, before any fault handling ran), so the
		 * poll op consults the DART error latch first and stops
		 * the poll before the engine is touched. Residual hazard:
		 * a fault landing between one iteration's latch read and
		 * engine read. */
		err = read_poll_timeout(ane_tm_poll_step, status,
					status != 0, 1, remaining_us, false,
					ane, req, &finished);
		if (!err && status < 0) {
			err = status;
			why = "poll fault or event overflow";
		}
		if (ane_dart_faulted(ane, &fault_iova, &fault_status)) {
			faulted = true;
			if (scratch_pages >= ANE_DART_SCRATCH_MAX) {
				err = -EIO;
				break;
			}
			err = ane_dart_drain_fault(ane, fault_iova, scratch,
						   &scratch_pages);
			if (err)
				break;
			/* The retried transaction now completes; poll on. */
			continue;
		}
		break;
	}

	if (faulted) {
		/* The faulting program drained through the scratch pages
		 * and the engine is idle again (the latch is clear or the
		 * poll would still be running). Gate the queue with the
		 * normal completion writes, hand the scratch pages back,
		 * and fail this request. No partition power cycle, no
		 * stream disable: the page tables were never changed by
		 * the fault. */
		if (err || ane_dart_faulted(ane, NULL, NULL)) {
			/* Completion was not established; keep scratch mapped. */
			err = err ?: -EIO;
			why = "DART fault not drained";
			goto wedge;
		}
		status = tq_read32(ane, TQ_NID1(req->qid));
		tq_write32(ane, TQ_NID1(req->qid), status & ~1U);
		rmb();
		tq_write32(ane, TQ_STATUS(req->qid), 0x0);
		ane_dart_release_scratch(ane, scratch, scratch_pages);
		ane_dart_unmask(ane);
		ane_tq_bar_forget(ane);
		dev_err(ane->dev,
			"DART fault contained: status=%#x iova=%#llx scratch=%d\n",
			fault_status, fault_iova, scratch_pages);
		return -EIO;
	}
	if (err)
		goto wedge;
	status = tq_read32(ane, TQ_NID1(req->qid));
	if (((status >> 8) & 0xff) != req->nid) {
		err = -EIO;
		why = "queue nid mismatch";
		goto wedge;
	}
	tq_write32(ane, TQ_NID1(req->qid), status & ~1U);
	rmb();
	tq_write32(ane, TQ_STATUS(req->qid), 0x0);
	ane_dart_unmask(ane);
	elapsed_us = ktime_us_delta(ktime_get(), start);
	if (ane_tm_slow_complete(elapsed_us, timeout_ms))
		dev_warn_ratelimited(ane->dev,
				     "tm completion slow: %llu us (>75%% of tm_timeout_ms=%u)\n",
				     elapsed_us, timeout_ms);
	return 0;

wedge:
	ane_tq_bar_forget(ane);
	/* Report while the DART latch is still masked and readable. */
	if (atomic_xchg(&ane->wedged, 1) == 0) {
		__module_get(THIS_MODULE);
		dev_err(ane->dev,
			"tm completion failed: %d (%s), finish lines=%x (q%d nid=%#x td_count=%u tm_timeout_ms=%u)\n",
			err, why, finished, req->qid, req->nid, req->td_count, timeout_ms);
		if (faulted || err == -EIO ||
		    ane_dart_faulted(ane, &fault_iova, &fault_status))
			/* Never read the engine behind a latched fault. */
			dev_err(ane->dev,
				"tm failure state: DART fault status=%#x iova=%#llx scratch=%d\n",
				fault_status, fault_iova, scratch_pages);
		else
			dev_err(ane->dev,
				"tm failure state: status=%#x err=%#x/%#x/%#x evtc=%u/%u overflow=%#x last_info=%#x\n",
				tm_read32(ane, TM_STATUS),
				tm_read32(ane, TM_ERROR1),
				tm_read32(ane, TM_ERROR2),
				tm_read32(ane, TM_ERROR3),
				tm_read32(ane, TM_IRQ_EVTC(0)),
				tm_read32(ane, TM_IRQ_EVTC(1)),
				ane->last_overflow, ane->last_info);
	}
	ane_dart_unmask(ane);
	if (scratch_pages) {
		ane->scratch_retained = true;
		return err;
	}

	/* One bounded recovery attempt: gate the engine's partitions, which
	 * stops the dead task's DMA, and check the task manager. When its
	 * file survives the cycle, recovery finishes after the next full
	 * power-off (autosuspend); until then work is refused and the
	 * failed job's mappings stay preserved. */
	if (ane_tm_recover(ane) < 0) {
		if (ane->quiesced)
			dev_err(ane->dev,
				"recovery deferred: refusing work, mappings preserved until the engine powers fully off (autosuspend_ms after the last client call)\n");
		else
			dev_err(ane->dev,
				"recovery failed before the engine was gated; preserving resources until reboot\n");
	}
	return err;
}

/*
 * Bounded recovery after a failed task, in two stages.
 *
 * Stage 1, at the failure: gate the ANE's power partitions (genpd
 * devices for T8103's five set domains, or the device's single domain).
 * That stops any DMA still fetching the dead task. Then re-arm the task
 * manager and require idle. Stage 1 cannot power off the parents of the
 * set domains: ane_base and ane_sys_cpu go off only by queued genpd work,
 * which the immediate resume pre-empts, and the root ane_sys also powers
 * the DARTs, which stay up as runtime-PM suppliers of the active device.
 * The tm/tq file lives in that retained part. With a task error latched
 * it reads TM_STATUS 0 after stage 1: Grandpa T8103, 2026-11-02, a
 * 318-task program failing with -EIO. T6001 shows the same retention
 * (TQ_EN 0x3000 after a 2 s gate, bisect evidence 2026-09-16).
 *
 * Stage 2, once stage 1 has gated the engine (quiesced): runtime
 * suspend may gate the wedged device. With the device suspended, its
 * DART suppliers suspend and the whole hierarchy up to ane_sys powers
 * off, the same full power-off every idle autosuspend performs.
 * Runtime resume re-arms the task manager as usual; the next recovery
 * call (open's first ioctl, submit, BO init/free, close, or the reset
 * attribute) only checks for idle.
 *
 * Success, and only success, clears the wedge, drops the module pin and
 * reclaims the BO mappings preserved under the wedge. Callers hold
 * engine_lock.
 */

/* No engine MMIO unless the owning partitions read powered on (ACTUAL
 * nibble per word): a readl through a warm gate external-aborts and
 * hard resets the machine. Covers set0, base and set1..4 from the SET
 * block map; sys_cpu rides its own genpd resume and has no cell in
 * this block on T6001. */
static int ane_ps_verify_on(struct ane_device *ane)
{
	u32 act = 0;
	int err = -ETIMEDOUT;
	int i;

	if (!ane->ps)
		return 0;
	for (i = 0; i < 100; i++) {
		act = ane_ps_act(ane);
		if (act == ANE_PS_ALL_ON) {
			err = 0;
			break;
		}
		usleep_range(1000, 2000);
	}
	dev_dbg(ane->dev, "ANERD ps verify act=%#x err=%d\n", act, err);
	return err;
}

static int ane_pd_cycle(struct ane_device *ane)
{
	int err = 0;

	ane_tq_bar_forget(ane);
	ane->recovering = true;
	if (ane->pd_count > 1) {
		int gated = 0;

		for (int i = 0; i < ane->pd_count; i++) {
			pm_runtime_get_noresume(ane->pd_dev[i]);
			gated = i + 1;
			dev_dbg(ane->dev,
				"ANERD pd[%d] %s force_suspend begin (ps act %#x)\n",
				i, dev_name(ane->pd_dev[i]), ane_ps_act(ane));
			err = pm_runtime_force_suspend(ane->pd_dev[i]);
			dev_dbg(ane->dev,
				"ANERD pd[%d] force_suspend -> %d (ps act %#x)\n",
				i, err, ane_ps_act(ane));
			if (err)
				break;
		}
		if (!err)
			for (int i = 0; i < ane->pd_count; i++) {
				dev_dbg(ane->dev,
					"ANERD pd[%d] %s force_resume begin (ps act %#x)\n",
					i, dev_name(ane->pd_dev[i]),
					ane_ps_act(ane));
				err = pm_runtime_force_resume(ane->pd_dev[i]);
				dev_dbg(ane->dev,
					"ANERD pd[%d] force_resume -> %d (ps act %#x)\n",
					i, err, ane_ps_act(ane));
				if (err)
					break;
			}
		while (gated--)
			pm_runtime_put_noidle(ane->pd_dev[gated]);
	} else {
		/* Pin a second usage ref for the cycle: force_suspend only
		 * marks needs_force_resume when a ref beyond the caller's
		 * one (submit ioctl or reset write) is held, and without
		 * that mark force_resume would leave the partition gated. */
		pm_runtime_get_noresume(ane->dev);
		dev_dbg(ane->dev, "ANERD dev force_suspend begin\n");
		err = pm_runtime_force_suspend(ane->dev);
		dev_dbg(ane->dev, "ANERD dev force_suspend -> %d\n", err);
		if (!err) {
			dev_dbg(ane->dev, "ANERD dev force_resume begin\n");
			err = pm_runtime_force_resume(ane->dev);
			dev_dbg(ane->dev, "ANERD dev force_resume -> %d\n",
				err);
		}
		pm_runtime_put_noidle(ane->dev);
	}
	ane->recovering = false;

	return err;
}

/*
 * Drain the task-manager state a timed-out task leaves behind when the
 * tm/tq file survives the power cycle in retention (T600x and T8103;
 * descriptor tm_retention). The old T8103 full-POR assumption was
 * falsified twice: the stage-1 comment above names the 2026-11-02
 * T8103 "reads TM_STATUS 0 after stage 1" case, and the 2026-11-23
 * jw16 wedge logged "tm not idle after reset" with a dead task's
 * queue fetches still firing on the ANE DARTs.
 *
 * Two things must go, or the retained TM never reads idle again:
 *   - pending events on both IRQ lines. Each event pops by reading
 *     INFO/UNK1/TMST/UNK2, exactly as ane_tm_collect_events pops them;
 *     a stale backlog (or one over the 64-entry collect cap) would make
 *     the next submit's completion poll miss or fail.
 *   - the latched queue entry of the dead task. TQ_STATUS/NID1 get the
 *     same clear the normal completion path gives a finished queue.
 */
static void ane_tm_drain_retained(struct ane_device *ane)
{
	int line, qid;

	/* Stop the TM first: the cycle leaves the enable|halt latch set
	 * (TQ_EN 0x3000, 2026-09-16 evidence). Clear both bits so the
	 * re-arm below starts the TM from a defined stopped state. */
	ane_rec_writel(ane, "TM_TQ_EN stop tm+0x0c",
		       ane->engine + ANE_TM_BASE + TM_TQ_EN,
		       tm_read32(ane, TM_TQ_EN) & ~0x3000U);

	for (line = 0; line < 2; line++) {
		u32 count = tm_read32(ane, TM_IRQ_EVTC(line));
		u32 n;

		if (count > 64)
			count = 64;
		for (n = 0; n < count; n++) {
			tm_read32(ane, TM_IRQ_INFO(line));
			tm_read32(ane, TM_IRQ_UNK1(line));
			tm_read32(ane, TM_IRQ_TMST(line));
			tm_read32(ane, TM_IRQ_UNK2(line));
		}
	}
	tm_write32(ane, TM_IRQ_ACK, tm_read32(ane, TM_IRQ_ACK) | 3);

	/* The dead task leaves per-queue error codes latched here (seen
	 * 0x22222222 / 0x2222: four-bit code 2 per TQ slot). While any
	 * latch is set the TM stays halted and TM_STATUS reads 0. Try the
	 * W1C convention first (write the read value back), fall back to
	 * plain zero-clear, and log what this silicon answered to. */
	{
		static const u16 err_reg[3] = { TM_ERROR1, TM_ERROR2,
						TM_ERROR3 };
		char reg[24];
		int ei;

		for (ei = 0; ei < 3; ei++) {
			void __iomem *addr =
				ane->engine + ANE_TM_BASE + err_reg[ei];
			u32 val = readl(addr);

			if (!val)
				continue;
			writel(val, addr);
			if (readl(addr))
				writel(0x0, addr);
			snprintf(reg, sizeof(reg), "TM_ERROR%d clear tm+%#x",
				 ei + 1, err_reg[ei]);
			ane_rec_read32(ane, reg, addr);
		}
	}

	for (qid = 0; qid < ANE_TQ_COUNT; qid++) {
		u32 nid = tq_read32(ane, TQ_NID1(qid));

		tq_write32(ane, TQ_STATUS(qid), 0x0);
		if (nid & 1)
			tq_write32(ane, TQ_NID1(qid), nid & ~1U);
	}

	/* Retention evidence for the off-box console: what the dead task
	 * left in the committed counter and the error latches. */
	ane_rec_read32(ane, "TM_COMMITTED tm+0x44 (drain)",
		       ane->engine + ANE_TM_BASE + TM_COMMITTED);
	ane_rec_read32(ane, "TM_ERROR1 tm+0x58 (drain)",
		       ane->engine + ANE_TM_BASE + TM_ERROR1);
	ane_rec_read32(ane, "TM_ERROR2 tm+0x5c (drain)",
		       ane->engine + ANE_TM_BASE + TM_ERROR2);
	ane_rec_read32(ane, "TM_ERROR3 tm+0x60 (drain)",
		       ane->engine + ANE_TM_BASE + TM_ERROR3);
}

/*
 * Teardown-stage quiesce for ane_platform_remove. Stop every firmware
 * stream and engine-originated DMA before remove unmaps BO IOVAs or the
 * genpd detach drops power: drain the retained task-manager state
 * exactly as recovery does (halts the queue enables and clears any
 * latched queue entry still driving fetches), then gate the engine's
 * power partitions. Unlike ane_pd_cycle the partitions stay gated;
 * remove's detach owns the final power state. With a single power
 * domain there is no engine-only partition to gate without also
 * dropping the DART suppliers the unmaps need, so the drain stands
 * alone there and the detach supplies the power-off. Callers hold
 * engine_lock with the device resumed. Returns the first suspend error;
 * the caller proceeds with teardown regardless.
 */
int ane_tm_quiesce(struct ane_device *ane)
{
	int err = 0;

	lockdep_assert_held(&ane->engine_lock);
	ane_tq_bar_forget(ane);
	ane_tm_drain_retained(ane);

	ane->recovering = true;
	if (ane->pd_count > 1) {
		int gated = 0;

		for (int i = 0; i < ane->pd_count; i++) {
			pm_runtime_get_noresume(ane->pd_dev[i]);
			gated = i + 1;
			err = pm_runtime_force_suspend(ane->pd_dev[i]);
			dev_dbg(ane->dev,
				"ANERD quiesce pd[%d] force_suspend -> %d (ps act %#x)\n",
				i, err, ane_ps_act(ane));
			if (err)
				break;
		}
		while (gated--)
			pm_runtime_put_noidle(ane->pd_dev[gated]);
	}
	ane->recovering = false;

	return err;
}

/*
 * Unattended stage-2 recovery: the deferred path finishes only where a
 * client calls ane_tm_recover (open, ioctl, close, reset), so a quiesced
 * wedge with no callers keeps its preserved mappings' IOVA and pages
 * pinned for the module lifetime — and, on the lineage before the
 * wedge-preserve design, handed a still-latched engine back to the next
 * ane_init as ENOSPC. This work retries once the autosuspend window has
 * had room to power the engine fully off; if that power-off has not
 * happened yet (por_pending still clear) the next ane_tm_recover returns
 * -EAGAIN and this re-queues, bounded by ANE_RECOVER_MAX_TRIES so a
 * suspend that never completes cannot spin it. Callers hold engine_lock.
 */
#define ANE_RECOVER_RETRY_MS 2000
#define ANE_RECOVER_MAX_TRIES 90

static void ane_recover_schedule_ms(struct ane_device *ane, long ms)
{
	if (READ_ONCE(ane->removed) ||
	    ane->recover_tries >= ANE_RECOVER_MAX_TRIES)
		return;
	if (queue_delayed_work(system_wq, &ane->recover_work,
			       msecs_to_jiffies(ms)))
		ane->recover_tries++;
}

static void ane_recover_schedule(struct ane_device *ane)
{
	ane_recover_schedule_ms(ane, ANE_RECOVER_RETRY_MS);
}

void ane_recover_work_fn(struct work_struct *work)
{
	struct ane_device *ane = container_of(to_delayed_work(work),
					      struct ane_device, recover_work);
	long delay;

	if (READ_ONCE(ane->removed) || !atomic_read(&ane->wedged))
		return;

	/*
	 * Still waiting on the full power-off: take no runtime-PM
	 * reference and refresh no deadline — a mark_last_busy here would
	 * push the autosuspend out past every retry and por_pending would
	 * never set. Re-queue one retry past the live autosuspend window
	 * so the suspend has room to land before the next attempt.
	 */
	if (READ_ONCE(ane->quiesced) && !READ_ONCE(ane->por_pending)) {
		delay = READ_ONCE(ane->dev->power.autosuspend_delay);
		ane_recover_schedule_ms(ane,
			max_t(long, delay, ANE_RECOVER_RETRY_MS) +
			ANE_RECOVER_RETRY_MS);
		return;
	}

	if (pm_runtime_resume_and_get(ane->dev) < 0)
		return;

	mutex_lock(&ane->engine_lock);
	/* A work queued just before removal may outlive the first
	 * cancel in ane_platform_remove; re-check under the lock the
	 * remove path serializes against. */
	if (!ane->removed && atomic_read(&ane->wedged))
		ane_tm_recover(ane);
	mutex_unlock(&ane->engine_lock);

	pm_runtime_mark_last_busy(ane->dev);
	pm_runtime_put_autosuspend(ane->dev);
}

int ane_tm_recover(struct ane_device *ane)
{
	u32 status;
	int err;

	lockdep_assert_held(&ane->engine_lock);
	if (ane->scratch_retained)
		return -EBUSY;
	if (!atomic_read(&ane->wedged))
		return 0;

	if (READ_ONCE(ane->por_pending)) {
		/* The device went through runtime suspend since the cycle
		 * below failed, so the whole hierarchy, ane_sys and the
		 * DARTs included, powered off; runtime resume re-armed the
		 * task manager. Only the idle check is left. */
		WRITE_ONCE(ane->por_pending, false);
		dev_info(ane->dev,
			 "recovering: checking the task manager after a full power-off\n");
		err = ane_ps_verify_on(ane);
		if (err) {
			dev_err(ane->dev,
				"recovery: ane set islands not powered on: %d\n",
				err);
			return err;
		}
		goto check;
	}
	/* The cycle already ran and gated the engine once; repeating it
	 * cannot reach ane_sys. Wait for the autosuspend power-off. */
	if (ane->quiesced) {
		ane_recover_schedule(ane);
		return -EAGAIN;
	}

	dev_err(ane->dev, "recovering: power-cycling engine partitions\n");

	err = ane_pd_cycle(ane);
	if (err) {
		dev_err(ane->dev, "recovery: engine power cycle failed: %d\n",
			err);
		return err;
	}
	/* The set islands were gated: no DMA of the dead task survives. */
	ane->quiesced = true;

	/* No engine MMIO before the islands read powered on. */
	err = ane_ps_verify_on(ane);
	if (err) {
		dev_err(ane->dev,
			"recovery: ane set islands not powered on: %d\n", err);
		return err;
	}

	/* T6001 (tm_retention): the cycle did NOT clear the tm/tq file —
	 * the timed-out task's events and queue entry are still latched.
	 * Drain them, or the TM below never reads idle and recovery
	 * degrades to preserve-until-reboot. */
	if (ane->tm_retention)
		ane_tm_drain_retained(ane);

	/* Power-on reset cleared the tm register file; re-arm it exactly
	 * like the probe resume path does. */
	ane_tm_enable(ane, true);

check:
	err = readl_poll_timeout(ane->engine + ANE_TM_BASE + TM_STATUS,
				 status,
				 (status & TM_IS_IDLE) ||
				 status == ane->tm_status_fresh,
				 100, 1000000);
	status = ane_rec_read32(ane, "TM_STATUS tm+0x54",
				ane->engine + ANE_TM_BASE + TM_STATUS);
	if (err) {
		dev_err(ane->dev,
			"recovery: tm not idle after reset: %#x (fresh %#x); retrying after the next full power-off (autosuspend)\n",
			status, ane->tm_status_fresh);
		ane_recover_schedule(ane);
		return err;
	}

	ane->quiesced = false;
	ane->recover_tries = 0;
	cancel_delayed_work(&ane->recover_work);
	if (atomic_xchg(&ane->wedged, 0)) {
		module_put(THIS_MODULE); /* drop the wedge pin */
		/* The power cycle above quiesced every transaction, so the
		 * wedge-preserved mappings (dead BOs kept alive only to
		 * stop IOVA teardown under active DMA) can now be unmapped
		 * and their ranges handed back to the allocator. Without
		 * this reclaim the ranges would stay pinned for the whole
		 * module lifetime. */
		ane_reclaim_preserved(ane);
		dev_info(ane->dev, "tm recovered: idle, accepting work again\n");
	}
	return 0;
}

