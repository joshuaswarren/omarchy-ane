"""dvfs_model_test.py: userspace model test of the REAL ane/src/ane_dvfs.c with fake kernel headers (no hardware).
usage: python3 ane/test/dvfs_model_test.py   (from the repo root; needs gcc)
Checks: the exact write sequence up and down; the refusal paths write nothing; the PS-ACK timeout unwinds in the macOS order;
only bit 10 of PS-REQ is this driver's: a set bit 9 (the AGX vote) or any other bit at resume still reaches the level and is kept."""
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
T = os.path.join(ROOT, "ane", "test", "_build")
os.makedirs(T + "/inc/linux", exist_ok=True)

COMMON = r"""
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
typedef uint32_t u32;
typedef unsigned long long u64;
typedef unsigned long long resource_size_t;
#define __iomem
#define BIT_ULL(n) (1ULL << (n))
#define ETIMEDOUT 110
struct device_node { int x; };
struct device { int x; struct device_node *of_node; };
struct device_attribute { int x; };
struct resource { u64 start, end; };
#define resource_size(r) ((r)->end - (r)->start + 1)
#define DEVICE_ATTR_RO(n) struct device_attribute dev_attr_##n
extern int files, create_err;
#define device_create_file(d, a) (create_err ? create_err : (files ? -17 : (files++, 0)))
#define device_remove_file(d, a) (files--)
#define dev_get_drvdata(d) ((void *)0)
#define dev_dbg(d, ...) ((void)0)
#define dev_warn(d, ...) ((void)0)
#define sysfs_emit(b, ...) 0
#define ssize_t long
#define module_param(n, t, p)
#define MODULE_PARM_DESC(n, d)
#define READ_ONCE(x) (x)
#define min(a, b) ((a) < (b) ? (a) : (b))
extern int log_n;
extern char log_buf[8192];
void fake_usleep(void);
#define usleep_range(a, b) fake_usleep()
u32 fake_readl(void *p);
u64 fake_readq(void *p);
void fake_writel(u32 v, void *p);
void fake_writeq(u64 v, void *p);
#define readl fake_readl
#define readq fake_readq
#define writel fake_writel
#define writeq fake_writeq
extern int maps;
#define iounmap(p) (maps--)
int fake_match(struct device_node *np, const char *prop, const char *name);
int fake_addr(struct device_node *np, int idx, struct resource *res);
void *fake_iomap(struct device_node *np, int idx);
#define of_property_match_string fake_match
#define of_address_to_resource fake_addr
#define of_iomap fake_iomap
extern int export_mode, puts_n, node_puts, is_t6002, rep_avail;
void *fake_symbol_get(void);
#define symbol_get(x) ((int (*)(const struct device_node *, unsigned int, bool, bool))fake_symbol_get())
#define symbol_put(x) (puts_n++)
struct device_node *fake_find_compat(void);
#define of_find_compatible_node(a, b, c) fake_find_compat()
#define of_node_put(n) (node_puts++)
#define of_machine_is_compatible(s) (is_t6002 && !strcmp((s), "apple,t6002"))
#define of_device_is_available(n) (rep_avail != 0)
void *fake_ioremap_np(u64 pa, resource_size_t sz);
#define ioremap_np fake_ioremap_np
#define EINVAL 22
#define ENODEV 19
#define read_poll_timeout(op, val, cond, sleep_us, timeout_us, sleep_before_read, args...) \
	({ int __i, __r = -ETIMEDOUT; for (__i = 0; __i < 5; __i++) { (val) = op(args); if (cond) { __r = 0; break; } } __r; })
/* The driver serializes its fallback PS-REQ RMW on a spinlock. In this
 * model the lock is a real mutex, so case 10 runs actual concurrent
 * threads through it; -DUNLOCKED_SPIN rebuilds with the lock removed as
 * the negative control (the torn-write detector must fire there). */
#include <pthread.h>
#include <sched.h>
#include <unistd.h>
typedef pthread_mutex_t spinlock_t;
typedef pthread_mutex_t mutex_t;
#define DEFINE_SPINLOCK(l) pthread_mutex_t l = PTHREAD_MUTEX_INITIALIZER
#define DEFINE_MUTEX(l) pthread_mutex_t l = PTHREAD_MUTEX_INITIALIZER
#ifdef UNLOCKED_SPIN
#define spin_lock_irqsave(l, f) do { (void)(l); (void)(f); } while (0)
#define spin_unlock_irqrestore(l, f) do { (void)(l); (void)(f); } while (0)
#define mutex_lock(l) do { (void)(l); } while (0)
#define mutex_unlock(l) do { (void)(l); } while (0)
#else
#define spin_lock_irqsave(l, f) do { (void)(f); pthread_mutex_lock(l); } while (0)
#define spin_unlock_irqrestore(l, f) do { (void)(f); pthread_mutex_unlock(l); } while (0)
#define mutex_lock(l) pthread_mutex_lock(l)
#define mutex_unlock(l) pthread_mutex_unlock(l)
#endif
"""
for n in ("delay", "device", "io", "iopoll", "module", "moduleparam", "mutex", "of", "of_address", "spinlock", "types"):
    with open(T + "/inc/linux/%s.h" % n, "w") as f:
        f.write('#include "../common.h"\n')
with open(T + "/inc/common.h", "w") as f:
    f.write(COMMON)
shutil.copy(os.path.join(ROOT, "ane", "src", "ane_dvfs.c"), T + "/ane_dvfs.c")
shutil.copy(os.path.join(ROOT, "ane", "src", "ane_dvfs_req.h"), T + "/ane_dvfs_req.h")
with open(T + "/ane.h", "w") as f:
    f.write(r"""
#include "inc/common.h"
struct ane_device {
	struct device *dev;
	struct ane_dvfs { void __iomem *dvfs; void __iomem *ptd; bool active; unsigned int level; unsigned int ack_timeouts; unsigned int ps_req_id; u32 level_reg; const char *state; const struct device_node *report_np; int (*set_request)(const struct device_node *, unsigned int, bool, bool); } dvfs;
};
int ane_dvfs_init(struct ane_device *ane);
void ane_dvfs_exit(struct ane_device *ane);
void ane_dvfs_up(struct ane_device *ane);
void ane_dvfs_down(struct ane_device *ane);
""")

TEST = r"""
#include "ane_dvfs.c"

int log_n;
char log_buf[8192];
int files, create_err, maps;
int export_mode, puts_n, node_puts, is_t6002, rep_avail = 1;
static int die1_node;
static int export_arm, export_ret, export_calls;
int fake_set_request(const struct device_node *np, unsigned int id, bool enable, bool no_ack);
static int perturb_cmd, perturb_psreq;
static u64 mem_pa[64], mem_val[64];
static int mem_n;
static int ack_mode = 1;	/* 1: PS-ACK follows PS-REQ, 0: never */
static int no_regs;
static struct device dev0;
static struct device_node np0;
#define DVFS_BASE 0x285868000ULL
#define DIE1_DVFS_BASE 0x2285868000ULL
#define PTD_BASE 0x28e3c0000ULL

static u64 get(u64 pa) { int i; for (i = 0; i < mem_n; i++) if (mem_pa[i] == pa) return mem_val[i]; return 0; }
static void put(u64 pa, u64 v) { int i; for (i = 0; i < mem_n; i++) if (mem_pa[i] == pa) { mem_val[i] = v; return; } mem_pa[mem_n] = pa; mem_val[mem_n++] = v; }
void fake_usleep(void) { }
void *fake_symbol_get(void) { return export_mode ? (void *)fake_set_request : NULL; }
struct device_node *fake_find_compat(void) { return export_mode == 2 ? NULL : &np0; }
u32 fake_readl(void *p) { return (u32)get((u64)(uintptr_t)p); }
int threaded_ps, torn_writes, ps_stale_window;
u64 psreq_shared;
int async_ptd, async_clobbers;
u64 async_update_word, async_report_word;
int async_poll_ticks;
u64 fake_readq(void *p)
{
	u64 pa = (u64)(uintptr_t)p;

	if (async_ptd && (pa == PTD_BASE + 0xf8 * 16 || pa == PTD_BASE + 0x100 * 16)) {
		if (pa == PTD_BASE + 0x100 * 16) {
			/* Simulate PMP firmware asynchronously mirroring update -> report after a brief lag */
			usleep(500);
			__atomic_store_n(&async_report_word,
					 __atomic_load_n(&async_update_word, __ATOMIC_SEQ_CST),
					 __ATOMIC_SEQ_CST);
		}
		return __atomic_load_n(&async_report_word, __ATOMIC_SEQ_CST);
	}
	if (threaded_ps && pa == PTD_BASE + 0xf8 * 16) {
		volatile int i;
		u64 v = __atomic_load_n(&psreq_shared, __ATOMIC_SEQ_CST);
		if (!(v & (1ULL << 9)))
			__atomic_store_n(&ps_stale_window, 1, __ATOMIC_SEQ_CST);
		/* the vulnerable point: another client's write can land between this read and the driver's write; a bounded spin widens it enough for the scheduler to act */
		for (i = 0; i < 4000; i++)
			sched_yield();
		return v;
	}
	return get(pa);
}
void fake_writel(u32 v, void *p)
{
	log_n += sprintf(log_buf + log_n, "W32 %llx %08x\n", (u64)(uintptr_t)p, v);
	put((u64)(uintptr_t)p, v);
	if (perturb_cmd && v == 0x80000000U && get(DVFS_BASE + 0x2000) == 1)
		put(PTD_BASE + 0xf8 * (16), perturb_cmd == 1 ? 0x60003400ULL : 0x60003001ULL);	/* 1: another owner sets OUR bit during the 2 ms; 2: it sets another bit */
}
void fake_writeq(u64 v, void *p)
{
	u64 pa = (u64)(uintptr_t)p;

	if (async_ptd && pa == PTD_BASE + 0x10000 + 0xf8 * 8) {
		/* Write hits update space immediately, but report entity lags until PMP mirrors it */
		u64 prev = __atomic_exchange_n(&async_update_word, v, __ATOMIC_SEQ_CST);
		/* Both clients only ever set bits here; dropping an already-set bit means a stale read clobbered the other die */
		if ((prev & ~v) != 0)
			__atomic_add_fetch(&async_clobbers, 1, __ATOMIC_SEQ_CST);
		return;
	}
	if (threaded_ps && pa == PTD_BASE + 0x10000 + 0xf8 * 8) {
		u64 before = __atomic_load_n(&psreq_shared, __ATOMIC_SEQ_CST);
		/* the foreign client only ever sets bit 9; a write that clears it restored a stale word */
		if ((before & (1ULL << 9)) && !(v & (1ULL << 9)))
			torn_writes++;
		__atomic_store_n(&psreq_shared, v, __ATOMIC_SEQ_CST);
		return;
	}
	log_n += sprintf(log_buf + log_n, "W64 %llx %016llx\n", pa, v);
	/* update space reg*8 shows in the read entity reg*16; PS-ACK follows PS-REQ */
	put(PTD_BASE + (pa - PTD_BASE - 0x10000) / 8 * 16, v);
	if (pa == PTD_BASE + 0x10000 + 0xf8 * 8 && ack_mode) {
		if (ack_mode == 1)
			put(PTD_BASE + 0x100 * 16, v);
		else if (ack_mode == 2)
			ack_mode = 1;	/* swallow the first write edge; ACK on the next write */
	}
	if (pa == PTD_BASE + 0x10000 + 0xf8 * 8 && perturb_psreq && (v & 0x400))
		put(PTD_BASE + 0xf8 * 16, v & ~0x400ULL);	/* readback has lost our bit */
}
int fake_match(struct device_node *np, const char *prop, const char *name)
{
	if (!strcmp(name, "engine"))
		return 0;
	if (no_regs)
		return -22;
	return !strcmp(name, "dvfs") ? 1 : 2;
}
int fake_addr(struct device_node *np, int idx, struct resource *res)
{
	if (np == &np0) {
		res->start = PTD_BASE;
		res->end = PTD_BASE + 0x1ffff;
		return 0;
	}
	if (idx == 0) {
		res->start = die1_node ? T6002_DIE1_ENGINE_BASE : 0x285c04000ULL;
		res->end = res->start + 0x23fff;
	} else if (idx == 1) {
		res->start = DVFS_BASE;
		res->end = DVFS_BASE + 0x3fff;
	} else {
		res->start = PTD_BASE;
		res->end = PTD_BASE + 0x1ffff;
	}
	return 0;
}
void *fake_iomap(struct device_node *np, int idx)
{
	maps++;
	if (np == &np0)
		return (void *)(uintptr_t)PTD_BASE;
	return (void *)(uintptr_t)(idx == 1 ? DVFS_BASE : PTD_BASE);
}
void *fake_ioremap_np(u64 pa, resource_size_t sz)
{
	(void)sz;
	maps++;
	return (void *)(uintptr_t)pa;
}

int fake_set_request(const struct device_node *np, unsigned int id, bool enable, bool no_ack)
{
	u64 req;

	export_calls++;
	log_n += sprintf(log_buf + log_n, "EXPORT %u %d %d\n", id, enable, no_ack);
	if (export_ret)
		return export_ret;
	req = get(PTD_BASE + 0xf8 * 16);
	req = enable ? (req | (1ULL << id)) : (req & ~(1ULL << id));
	fake_writeq(req, (void *)(uintptr_t)(PTD_BASE + 0x10000 + 0xf8 * 8));
	if (!ack_mode && !no_ack)
		return -ETIMEDOUT;
	return 0;
}

static struct ane_device ane;
static int fails;
#define EXPECT(c, m) do { if (!(c)) { printf("FAIL: %s\n", m); fails++; } } while (0)

static void fresh(void)
{
	dvfs_level = 1;	/* the older cases below are the level 1 sequence; level 5 (the default) has its own cases at the end */
	mem_n = 0; log_n = 0; log_buf[0] = 0; ack_mode = 1; no_regs = 0; perturb_cmd = perturb_psreq = 0; files = maps = create_err = 0;
	is_t6002 = 0; die1_node = 0; rep_avail = 1;
	memset(&ane, 0, sizeof(ane));
	export_mode = export_arm; export_arm = 0; export_calls = puts_n = node_puts = 0;
	ane.dev = &dev0;
	dev0.x = 0;
	((struct device *)&dev0)->x = 0;
	put(PTD_BASE + 1 * 16, 1);			/* PMP-STATUS running */
	put(PTD_BASE + 0xf8 * 16, 0x60003000ULL);	/* PS-REQ as booted */
	put(PTD_BASE + 0x100 * 16, 0x60003000ULL);	/* PS-ACK */
	ane_dvfs_init(&ane);
}

static int stop_foreign;
static void *foreign_client(void *a)
{
	unsigned long i;

	/* a torn write needs this client's first bit-9 store to land inside an RMW that read a word without bit 9; waiting on the stale-read window instead of racing thread start makes the negative control deterministic */
	for (i = 0; i < 50000000UL && !__atomic_load_n(&ps_stale_window, __ATOMIC_SEQ_CST); i++)
		sched_yield();
	/* another client of the word's locked read-modify-write: the AGX vote, bit 9.
	 * It takes the same lock the driver's fallback RMW does — an unlocked
	 * foreign client would legitimately still tear the word, which is the
	 * residual the driver's comment names (foreign clients are covered only
	 * through pmp-report's locked writer). Runs until the ane threads end. */
	while (!__atomic_load_n(&stop_foreign, __ATOMIC_SEQ_CST)) {
		mutex_lock(&ps_req_mutex);
		__atomic_store_n(&psreq_shared, __atomic_load_n(&psreq_shared, __ATOMIC_SEQ_CST) | (1ULL << 9), __ATOMIC_SEQ_CST);
		mutex_unlock(&ps_req_mutex);
	}
	return 0;
}

static int async_ret[2];
static void *async_up_client(void *a)
{
	struct ane_device *ane = (struct ane_device *)a;
	int idx = (ane->dvfs.ps_req_id == PS_ANE_SYS_DIE1_ID) ? 1 : 0;

	async_ret[idx] = ps_req_request(ane, true, false);
	return 0;
}

static void *ane_client(void *a)
{
	int i;

	for (i = 0; i < 400; i++)
		ps_req_request((struct ane_device *)a, (i & 1) != 0, true);
	return 0;
}

int main(void)
{
	static const char *const up = "W32 28586a000 00000001\nW32 285868a00 80000000\nW64 28e3d07c0 0000000060003400\nW32 285868a00 80000001\nW64 28e3d0860 2000000000000001\n";
	static const char *const dn = "W32 285868a00 80000010\nW64 28e3d0860 2000000000000000\nW64 28e3d07c0 0000000060003000\nW32 285868a00 80000000\nW32 28586a000 00000000\n";
	char want[1024];

	EXPECT(dvfs_level == 5, "the module parameter defaults to level 5");
	np0.x = 0;
	dev0.x = 0;
	/* 1: the full cycle, twice */
	fresh();
	EXPECT(ane.dvfs.dvfs && ane.dvfs.ptd, "both windows mapped");
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, up), "up sequence is exactly the D2c one");
	EXPECT(ane.dvfs.active && !strcmp(ane.dvfs.state, "level-1"), "active, level-1");
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, up), "a second up writes nothing");
	ane_dvfs_down(&ane);
	snprintf(want, sizeof(want), "%s%s", up, dn);
	EXPECT(!strcmp(log_buf, want), "down sequence is exactly the D2c release");
	EXPECT(!ane.dvfs.active && !strcmp(ane.dvfs.state, "level-0"), "inactive, level-0");
	ane_dvfs_down(&ane);
	EXPECT(!strcmp(log_buf, want), "a second down writes nothing");
	log_n = 0; log_buf[0] = 0;
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, up), "the cycle repeats");
	/* 2: PMP not running */
	fresh(); put(PTD_BASE + 16, 0);
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !strcmp(ane.dvfs.state, "pmp-not-running") && !ane.dvfs.active, "PMP off: nothing written");
	/* 3: DVFS_ON already set */
	fresh(); put(DVFS_BASE + 0x2000, 1);
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !strcmp(ane.dvfs.state, "dvfs-busy"), "DVFS_ON set: nothing written");
	/* 4: PS-REQ bit already set by somebody else */
	fresh(); put(PTD_BASE + 0xf8 * 16, 0x60003400ULL);
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !strcmp(ane.dvfs.state, "ps-req-already-set"), "PS-REQ bit set: nothing written");
	/* 5: no PS-ACK: 5 re-poke attempts across 50 ms budget, then unwind in the macOS order, level 0 */
	fresh(); ack_mode = 0;
	ane_dvfs_up(&ane);
	snprintf(want, sizeof(want),
		"W32 28586a000 00000001\nW32 285868a00 80000000\n"
		"W64 28e3d07c0 0000000060003400\nW64 28e3d07c0 0000000060003400\nW64 28e3d07c0 0000000060003400\nW64 28e3d07c0 0000000060003400\nW64 28e3d07c0 0000000060003400\n"
		"W64 28e3d07c0 0000000060003000\nW32 285868a00 80000000\nW32 28586a000 00000000\n");
	EXPECT(!strcmp(log_buf, want), "ACK timeout unwinds: 5 re-pokes then psreq clear, cmd 0, DVFS_ON 0");
	EXPECT(!ane.dvfs.active && !strcmp(ane.dvfs.state, "ps-ack-timeout"), "state ps-ack-timeout");
	/* 6: DT without the windows */
	fresh(); memset(&ane, 0, sizeof(ane)); ane.dev = &dev0; no_regs = 1; ane_dvfs_init(&ane);
	log_n = 0; ane_dvfs_up(&ane); ane_dvfs_down(&ane);
	EXPECT(!ane.dvfs.dvfs && log_n == 0 && !strcmp(ane.dvfs.state, "not-configured"), "no DT windows: driver does nothing");
	/* 7: PS-REQ with another bit set (not ours): the level is still requested, the other bit is kept in every write */
	fresh(); put(PTD_BASE + 0xf8 * 16, 0x60003001ULL);
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && strstr(log_buf, "W64 28e3d07c0 0000000060003401\n") && !strstr(log_buf, "0000000060003400\n"), "PS-REQ 0x60003001: bit 10 added, bit 0 kept");
	ane_dvfs_down(&ane);
	EXPECT(strstr(log_buf, "W64 28e3d07c0 0000000060003001\n") != NULL && !ane.dvfs.active, "release clears bit 10 only: 0x60003001 again");
	/* 7a: the AGX vote (bit 9) is set when the ANE powers up: the level is still reached at level 1 (and at the default 5, below), bit 9 is kept */
	fresh(); put(PTD_BASE + 0xf8 * 16, 0x60003200ULL);
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, "W32 28586a000 00000001\nW32 285868a00 80000000\nW64 28e3d07c0 0000000060003600\nW32 285868a00 80000001\nW64 28e3d0860 2000000000000001\n") && ane.dvfs.active && !strcmp(ane.dvfs.state, "level-1"), "bit 9 set at resume: still level-1, PS-REQ written 0x60003600");
	ane_dvfs_down(&ane);
	EXPECT(strstr(log_buf, "W64 28e3d07c0 0000000060003200\n") != NULL, "bit 9 set at resume: the release writes 0x60003200 back (bit 9 kept)");
	fresh(); dvfs_level = 5; put(PTD_BASE + 0xf8 * 16, 0x60003200ULL);
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && !strcmp(ane.dvfs.state, "level-5") && strstr(log_buf, "W64 28e3d07c0 0000000060003600\n") && strstr(log_buf, "W32 285868a00 80000005\n"), "bit 9 set at resume: the default level 5 is reached");
	/* 7b0: bits 9, 12 and 13 and the video-decode and USB4 bits all set together */
	fresh(); put(PTD_BASE + 0xf8 * 16, 0x60043200ULL | (1ULL << 17) | (1ULL << 29));
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active, "several other bits set: level reached");
	/* 7b: DVFS[4] holds something that is not 0 or a level word */
	fresh(); put(PTD_BASE + 0x10c * 16, 0xdeadULL);
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !strcmp(ane.dvfs.state, "level-word-unexpected"), "DVFS[4] unexpected: nothing written");
	/* 7c: DVFS[4] holding a level word (a previous owner) is accepted */
	fresh(); put(PTD_BASE + 0x10c * 16, 0x2000000000000002ULL);
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active, "a leftover level word is accepted");
	/* 7d: another owner sets OUR bit during the 2 ms: unwind without touching PS-REQ */
	fresh(); perturb_cmd = 1;
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, "W32 28586a000 00000001\nW32 285868a00 80000000\nW32 285868a00 80000000\nW32 28586a000 00000000\n") && !strcmp(ane.dvfs.state, "ps-req-changed"), "PS-REQ changed: undo DVFS_CMD and DVFS_ON only");
	/* 7d2: another owner sets a different bit during the 2 ms: the write keeps it (the word is re-read right before) */
	fresh(); perturb_cmd = 2;
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && strstr(log_buf, "W64 28e3d07c0 0000000060003401\n") != NULL, "another bit changed meanwhile: it is kept, level reached");
	/* 7e: PS-REQ readback has lost our bit after the ACK */
	fresh(); perturb_psreq = 1;
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(ane.dvfs.state, "ps-req-readback-unexpected") && !ane.dvfs.active && !strstr(log_buf, "80000001"), "PS-REQ readback wrong: no level written, unwound");
	/* 7f: three ACK timeouts disable the driver until reload */
	fresh(); ack_mode = 0;
	ane_dvfs_up(&ane); ane_dvfs_up(&ane); ane_dvfs_up(&ane);
	log_n = 0; log_buf[0] = 0; ack_mode = 1;
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !strcmp(ane.dvfs.state, "disabled-after-ps-ack-timeouts") && !ane.dvfs.active, "after 3 timeouts nothing is written");
	/* 7g: probe, defer (exit), re-probe: no stale sysfs file, no leaked mapping; create_file failure unmaps */
	fresh();
	EXPECT(files == 1 && maps == 2, "init: one sysfs file, two mappings");
	ane_dvfs_exit(&ane);
	EXPECT(files == 0 && maps == 0 && !ane.dvfs.dvfs, "exit removes the file and both mappings");
	EXPECT(ane_dvfs_init(&ane) == 0 && files == 1 && maps == 2, "re-probe after exit works");
	ane_dvfs_exit(&ane);
	memset(&ane, 0, sizeof(ane)); ane.dev = &dev0; files = maps = 0; create_err = -17;
	EXPECT(ane_dvfs_init(&ane) == -17 && files == 0 && maps == 0 && !ane.dvfs.dvfs, "create_file failure releases both mappings");
	create_err = 0;
	fresh(); ane_dvfs_up(&ane); ane_dvfs_exit(&ane);
	EXPECT(strstr(log_buf, "W32 28586a000 00000000") && files == 0 && maps == 0, "exit while up releases the hardware first");
	fresh(); ane_dvfs_up(&ane); ane_dvfs_down(&ane);
		/* 8: nothing but the allowed words and addresses, ever */
	{
		char *p = log_buf;

		while ((p = strstr(p, "W32 ")) != 0) {
			unsigned long long a; unsigned v;

			sscanf(p, "W32 %llx %x", &a, &v);
			EXPECT((a == DVFS_BASE + 0x2000 && v <= 1) || (a == DVFS_BASE + 0xa00 && (v == 0x80000000U || v == 0x80000001U || v == 0x80000010U)), "W32 only allowed words");
			p++;
		}
	}
	/* 8: the default level 5: up writes 0x80000005 and the level word 5, down undoes 0x50; 9 is clamped to 5; 0 asks for nothing */
	fresh(); dvfs_level = 5;
	ane_dvfs_up(&ane);
	EXPECT(strstr(log_buf, "W32 285868a00 80000005\nW64 28e3d0860 2000000000000005\n") && ane.dvfs.active && !strcmp(ane.dvfs.state, "level-5"), "level 5: up words and state");
	ane_dvfs_down(&ane);
	EXPECT(strstr(log_buf, "W32 285868a00 80000050\nW64 28e3d0860 2000000000000000\n") != NULL, "level 5: the release undoes the level that was requested");
	fresh(); dvfs_level = 9;
	ane_dvfs_up(&ane);
	EXPECT(strstr(log_buf, "80000005") && !strstr(log_buf, "80000009") && !strcmp(ane.dvfs.state, "level-5"), "a value above the maximum is clamped to 5");
	fresh(); dvfs_level = 0;
	ane_dvfs_up(&ane);
	EXPECT(log_n == 0 && !ane.dvfs.active && !strcmp(ane.dvfs.state, "level-0-by-parameter"), "level 0 by parameter: nothing written");
	/* 9: the locked writer exported by pmp-report: the request goes through it (one call per edge), bit 9 and every other bit is left to its read-modify-write */
	fresh(); export_arm = 1; fresh(); dvfs_level = 1; export_ret = 0;
	EXPECT(ane.dvfs.set_request == fake_set_request && ane.dvfs.report_np == &np0, "export present: resolved at init with the report node");
	ane_dvfs_up(&ane);
	EXPECT(!strcmp(log_buf, "W32 28586a000 00000001\nW32 285868a00 80000000\nEXPORT 10 1 0\nW64 28e3d07c0 0000000060003400\nW32 285868a00 80000001\nW64 28e3d0860 2000000000000001\n") && export_calls == 1 && ane.dvfs.active, "export present: up asks for bit 10 through the export, with the ack wait; no other PS-REQ write");
	ane_dvfs_down(&ane);
	EXPECT(strstr(log_buf, "EXPORT 10 0 0\n") != NULL && export_calls == 2 && !ane.dvfs.active, "export present: down withdraws bit 10 through the export, waiting for PS-ACK clear");
	fresh(); export_arm = 1; fresh(); dvfs_level = 1; put(PTD_BASE + 0xf8 * 16, 0x60003200ULL);
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && strstr(log_buf, "EXPORT 10 1 0\nW64 28e3d07c0 0000000060003600\n") != NULL, "export present and bit 9 set at resume: level reached, bit 9 kept");
	ane_dvfs_exit(&ane);
	EXPECT(puts_n == 1 && node_puts == 1 && !ane.dvfs.set_request, "exit gives the symbol and the node back");
	/* 9b: the export times out (-ETIMEDOUT, bit 10 not acknowledged): unwind, level 0, two export calls (the set and the release) */
	fresh(); export_arm = 1; fresh(); dvfs_level = 1; ack_mode = 0;
	ane_dvfs_up(&ane);
	EXPECT(!ane.dvfs.active && !strcmp(ane.dvfs.state, "ps-ack-timeout") && ane.dvfs.ack_timeouts == 1 && export_calls == 2 && strstr(log_buf, "EXPORT 10 0 0\n") != NULL, "export ack timeout: unwinds through the export, state ps-ack-timeout");
	/* 9c: the export exists but no report is bound (-ENODEV): the masked read-modify-write here does the job */
	fresh(); export_arm = 1; fresh(); dvfs_level = 1; export_ret = -ENODEV;
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && export_calls == 1 && strstr(log_buf, "EXPORT 10 1 0\nW64 28e3d07c0 0000000060003400\nW32 285868a00 80000001\n") != NULL, "export reports -ENODEV: falls back to the masked read-modify-write");
	export_ret = 0;
	/* 9e is below; 10 follows it */
	/* 9d: no report node in the device tree: the export symbol is given back at once and nothing is called */
	fresh(); export_arm = 2; fresh(); dvfs_level = 1;
	EXPECT(!ane.dvfs.set_request && puts_n == 1, "no report node: symbol given back, no export in use");
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && export_calls == 0 && !strstr(log_buf, "EXPORT"), "no report node: the masked read-modify-write is used");
	export_ret = 0;
	/* 10: the fallback RMW is serialized across instances: two ANE devices and a foreign AGX-vote client (its own lock) race on one word. fake_readq loads then yields, so an unserialized RMW restores a stale word and clears bit 9 — the fake counts each lost bit as torn_writes. Under UNLOCKED_SPIN the same run must tear. */
	{
		pthread_t ta, tb, tf;
		struct ane_device a0, a1;

		threaded_ps = 1; torn_writes = 0; ps_stale_window = 0;
		psreq_shared = 0x60003000ULL;
		memset(&a0, 0, sizeof(a0)); memset(&a1, 0, sizeof(a1));
		a0.dvfs.ptd = (void *)(uintptr_t)PTD_BASE;
		a0.dvfs.ps_req_id = PS_ANE_SYS_ID;
		a1.dvfs.ptd = (void *)(uintptr_t)PTD_BASE;
		a1.dvfs.ps_req_id = PS_ANE_SYS_DIE1_ID;
		stop_foreign = 0;
		pthread_create(&tf, 0, foreign_client, 0);
		pthread_create(&ta, 0, ane_client, &a0);
		pthread_create(&tb, 0, ane_client, &a1);
		pthread_join(ta, 0); pthread_join(tb, 0);
		__atomic_store_n(&stop_foreign, 1, __ATOMIC_SEQ_CST);
		pthread_join(tf, 0);
		threaded_ps = 0;
#ifdef UNLOCKED_SPIN
		EXPECT(torn_writes > 0, "negative control: without the spinlock the detector must see torn writes");
#else
		EXPECT(torn_writes == 0, "two instances racing the fallback RMW never lose the foreign client's bit");
#endif
	}
	threaded_ps = 0;
	/* 11: T6002 (M1 Ultra) Die 1 (ANE2): maps Die 1 DVFS (0x2285868000) and shared Die 0 PTD (0x28e3c0000), uses PS-REQ bit 43 and PTD reg 0x120, preserves Die 0 bit 10 and AGX bit 9 */
	fresh();
	memset(&ane, 0, sizeof(ane)); ane.dev = &dev0; files = maps = node_puts = 0;
	is_t6002 = 1; die1_node = 1; no_regs = 1; rep_avail = 1; dvfs_level = 5;
	put(PTD_BASE + 1 * 16, 1);
	put(PTD_BASE + 0xf8 * 16, 0x60003600ULL);	/* AGX bit 9 + Die 0 bit 10 already set */
	put(PTD_BASE + 0x100 * 16, 0x60003600ULL);
	EXPECT(ane_dvfs_init(&ane) == 0 && ane.dvfs.dvfs == (void *)(uintptr_t)DIE1_DVFS_BASE && ane.dvfs.ptd == (void *)(uintptr_t)PTD_BASE, "T6002 Die 1: maps Die 1 DVFS and shared Die 0 PTD");
	EXPECT(ane.dvfs.ps_req_id == 43 && ane.dvfs.level_reg == 0x120 && maps == 2 && node_puts == 1, "T6002 Die 1: ps_req_id=43, level_reg=0x120, report node released");
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && !strcmp(ane.dvfs.state, "level-5"), "T6002 Die 1: reaches level-5 with Die 0 and AGX active");
	EXPECT(!strcmp(log_buf,
		"W32 228586a000 00000001\n"
		"W32 2285868a00 80000000\n"
		"W64 28e3d07c0 0000080060003600\n"
		"W32 2285868a00 80000005\n"
		"W64 28e3d0900 2000000000000005\n"), "T6002 Die 1: exact up sequence on Die 1 DVFS, PS-REQ bit 43, and PTD reg 0x120");
	log_n = 0; log_buf[0] = 0;
	ane_dvfs_down(&ane);
	EXPECT(!ane.dvfs.active && !strcmp(ane.dvfs.state, "level-0"), "T6002 Die 1: down returns to level-0");
	EXPECT(!strcmp(log_buf,
		"W32 2285868a00 80000050\n"
		"W64 28e3d0900 2000000000000000\n"
		"W64 28e3d07c0 0000000060003600\n"
		"W32 2285868a00 80000000\n"
		"W32 228586a000 00000000\n"), "T6002 Die 1: down clears bit 43 only and preserves Die 0 bit 10 + AGX bit 9");
	ane_dvfs_exit(&ane);
	EXPECT(files == 0 && maps == 0, "T6002 Die 1: exit unmaps both windows");
	/* 11b: T6002 Die 1 export path passes bit 43 */
	fresh();
	memset(&ane, 0, sizeof(ane)); ane.dev = &dev0; files = maps = node_puts = puts_n = export_calls = 0;
	is_t6002 = 1; die1_node = 1; no_regs = 1; rep_avail = 1; export_mode = 1; dvfs_level = 5;
	put(PTD_BASE + 1 * 16, 1);
	put(PTD_BASE + 0xf8 * 16, 0x60003600ULL);
	put(PTD_BASE + 0x100 * 16, 0x60003600ULL);
	ane_dvfs_init(&ane);
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && export_calls == 1 && strstr(log_buf, "EXPORT 43 1 0\n") != NULL, "T6002 Die 1 export: asks for bit 43");
	ane_dvfs_down(&ane);
	EXPECT(!ane.dvfs.active && export_calls == 2 && strstr(log_buf, "EXPORT 43 0 0\n") != NULL, "T6002 Die 1 export: withdraws bit 43 waiting for PS-ACK clear");
	ane_dvfs_exit(&ane);
	/* 11c: T6002 Die 1 with pmp_report disabled stays not-configured and releases dvfs mapping */
	fresh();
	memset(&ane, 0, sizeof(ane)); ane.dev = &dev0; files = maps = node_puts = 0;
	is_t6002 = 1; die1_node = 1; no_regs = 1; rep_avail = 0;
	EXPECT(ane_dvfs_init(&ane) == 0 && !ane.dvfs.dvfs && !ane.dvfs.ptd && maps == 0 && !strcmp(ane.dvfs.state, "not-configured"), "T6002 Die 1: unavailable pmp_report leaves not-configured with no leaked map");
	/* 12: async PTD update-to-report lag across simultaneous Die 0 + Die 1 wakes */
	{
		struct ane_device a0, a1;
		int iter, async_errs = 0;
		u64 want_bits = (1ULL << PS_ANE_SYS_ID) | (1ULL << PS_ANE_SYS_DIE1_ID);

		memset(&a0, 0, sizeof(a0)); memset(&a1, 0, sizeof(a1));
		a0.dvfs.ptd = (void *)(uintptr_t)PTD_BASE;
		a0.dvfs.ps_req_id = PS_ANE_SYS_ID;
		a1.dvfs.ptd = (void *)(uintptr_t)PTD_BASE;
		a1.dvfs.ps_req_id = PS_ANE_SYS_DIE1_ID;
		async_ptd = 1;
		async_clobbers = 0;
		for (iter = 0; iter < 20; iter++) {
			pthread_t t0, t1;
			async_update_word = 0x60003000ULL;
			async_report_word = 0x60003000ULL;
			async_ret[0] = async_ret[1] = -1;
			pthread_create(&t0, 0, async_up_client, &a0);
			pthread_create(&t1, 0, async_up_client, &a1);
			pthread_join(t0, 0);
			pthread_join(t1, 0);
			if (async_ret[0] != 0 || async_ret[1] != 0 ||
			    (async_report_word & want_bits) != want_bits)
				async_errs++;
		}
		async_ptd = 0;
#ifdef UNLOCKED_SPIN
		EXPECT(async_errs > 0 || async_clobbers > 0, "negative control: unlocked async PTD wake clobbers or loses a die's PS-REQ bit");
#else
		EXPECT(async_errs == 0 && async_clobbers == 0, "mutex across write + ACK prevents async PTD clobber between Die 0 and Die 1");
#endif
	}
	/* 13: ack_timeouts resets on a successful up; 3 consecutive timeouts still disable */
	fresh(); ack_mode = 0;
	ane_dvfs_up(&ane); ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.ack_timeouts == 2 && !ane.dvfs.active, "2 timeouts counted");
	ack_mode = 1;
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && ane.dvfs.ack_timeouts == 0, "successful up resets ack_timeouts to 0");
	ane_dvfs_down(&ane);
	ack_mode = 0;
	ane_dvfs_up(&ane); ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.ack_timeouts == 2 && !strcmp(ane.dvfs.state, "ps-ack-timeout"), "2 fresh timeouts after reset do not disable");
	ane_dvfs_up(&ane);
	ack_mode = 1;
	ane_dvfs_up(&ane);
	EXPECT(!ane.dvfs.active && !strcmp(ane.dvfs.state, "disabled-after-ps-ack-timeouts"), "3 consecutive timeouts still disable DVFS");
	/* 14: swallowed PMP write edge: first PS-REQ write gets no ACK, second re-poke succeeds cleanly */
	fresh(); ack_mode = 2; dvfs_level = 5;
	ane_dvfs_up(&ane);
	EXPECT(ane.dvfs.active && !strcmp(ane.dvfs.state, "level-5") && ane.dvfs.ack_timeouts == 0, "swallowed PTD write edge recovers on retry 1 and reaches level-5");
	printf(fails ? "RESULT: %d FAILURES\n" : "RESULT: all checks passed\n", fails);
	return fails != 0;
}
"""
with open(T + "/test.c", "w") as f:
    f.write(TEST)
r = subprocess.run(["gcc", "-Wall", "-pthread", "-I" + T + "/inc", "-I" + T, "-o", T + "/t", T + "/test.c"], capture_output=True, text=True)
errs = [line for line in r.stderr.splitlines() if "error" in line]
if errs:
    print("\n".join(errs))
    sys.exit(2)
main_rc = subprocess.run([T + "/t"]).returncode
if main_rc:
    sys.exit(main_rc)
# negative control: same test with the driver's spinlock compiled out —
# the torn-write detector must fire, proving the check has teeth.
r = subprocess.run(["gcc", "-Wall", "-pthread", "-DUNLOCKED_SPIN", "-I" + T + "/inc", "-I" + T, "-o", T + "/t_nolock", T + "/test.c"], capture_output=True, text=True)
errs = [line for line in r.stderr.splitlines() if "error" in line]
if errs:
    print("\n".join(errs))
    sys.exit(2)
nc = subprocess.run([T + "/t_nolock"], capture_output=True, text=True)
print(nc.stdout.strip().splitlines()[-1] if nc.stdout.strip() else "(no output)")
sys.exit(0 if nc.returncode == 0 else 2)
