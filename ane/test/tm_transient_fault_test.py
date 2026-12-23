#!/usr/bin/env python3
"""Exercise the real task-manager poll and execute functions with simulated MMIO."""
import pathlib
import subprocess
import tempfile

source = (pathlib.Path(__file__).resolve().parents[1] / 'src/ane_tm.c').read_text()
start = source.index('static int ane_tm_poll_step(')
end = source.index('\n/*\n * Bounded recovery', start)
helper = source.index('static bool ane_tm_slow_complete(')
functions = source[helper:source.index('\n}', helper) + 2] + source[start:end]
harness = r'''
#include <stdbool.h>
#include <stdint.h>
#include <errno.h>
#include <stdio.h>
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t s64;
typedef s64 ktime_t;
struct ane_device { int engine_lock; int wedged; int tm_retention; int dev; bool scratch_retained, quiesced; u32 last_overflow, last_info; };
struct ane_request { int qid; int nid; };
struct ane_dart_scratch { int unused; };
#define ANE_DART_SCRATCH_MAX 4
#define THIS_MODULE 0
#define TQ_NID1(qid) 0
#define TQ_STATUS(qid) 1
#define lockdep_assert_held(x) ((void)0)
#define wmb() ((void)0)
#define rmb() ((void)0)
#define dev_err(...) ((void)0)
static int warns;
#define dev_warn_ratelimited(...) do { warns++; } while (0)
#define __module_get(x) ((void)0)
#define atomic_xchg(ptr, value) (*(ptr) = (value), 0)
#define READ_ONCE(x) (x)
static unsigned int tm_timeout_ms = 1000;
static ktime_t now_us, submit_us, drain_us;
static int polls;
static ktime_t ktime_get(void) { return now_us; }
static ktime_t ktime_add_ms(ktime_t start, unsigned int ms) { return start + 1000 * (s64)ms; }
static s64 ktime_us_delta(ktime_t end, ktime_t start) { return end - start; }

static bool poll_ready(s64 timeout)
{
    polls++;
    if (submit_us > timeout) {
        now_us += timeout;
        return false;
    }
    now_us += submit_us;
    return true;
}
#define read_poll_timeout(op, status, cond, delay, timeout, sleep, ...) \
    (poll_ready(timeout) ? ((status) = op(__VA_ARGS__), 0) : -ETIMEDOUT)
static int reads, scenario, recovery, recovery_result, pages_released, released_before_recovery, drains;
static bool ane_dart_faulted(struct ane_device *ane, u64 *iova, u32 *status) {
    (void)ane; (void)iova; (void)status;
    if (scenario == 1) return reads++ == 0;
    if (scenario == 2 || scenario == 3) { int n = reads++; return n < (scenario == 2 ? 3 : 2); }
    if (scenario == 4) { int n = reads++; return n == 0 || n == 1 || n == 3; }
    if (scenario == 5) return reads++ < 10;
    return false;
}
static int ane_tm_collect_events(struct ane_device *ane, struct ane_request *req, u32 *finished) {
    (void)ane; if (!req) return 0; *finished = 3; return 1;
}
static void ane_dart_mask(struct ane_device *a) { (void)a; }
static void ane_dart_unmask(struct ane_device *a) { (void)a; }
/* The TQ base-address copy (tq_bar_cache): a job that did not complete cleanly must drop it. */
static int forgets;
static void ane_tq_bar_forget(struct ane_device *a) { (void)a; forgets++; }
static void ane_tm_push_tq(struct ane_device *a, struct ane_request *r) { (void)a; (void)r; }
static int ane_dart_drain_fault(struct ane_device *a, u64 i, struct ane_dart_scratch *s, int *p) {
    (void)a; (void)i; (void)s;
    drains++;
    if (scenario == 4 && drains == 2) return -ENOMEM;
    now_us += drain_us;
    (*p)++;
    return 0;
}
static void ane_dart_release_scratch(struct ane_device *a, struct ane_dart_scratch *s, int p) {
    (void)a; (void)s; pages_released += p;
    if (p && !recovery) released_before_recovery = 1;
}
static int ane_tm_recover(struct ane_device *a) { (void)a; recovery++; return recovery_result; }
static u32 tq_read32(struct ane_device *a, int r) { (void)a; (void)r; return 4 << 8; }
static void tq_write32(struct ane_device *a, int r, u32 v) { (void)a; (void)r; (void)v; }
'''
main = r'''
int main(void) {
    struct ane_device dev = {0};
    struct ane_request req = {.qid = 4, .nid = 4};
    int result;
    scenario = 0; reads = 0; recovery = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != 0 || recovery != 0) { fprintf(stderr, "normal completion failed: %d\n", result); return 1; }
    if (forgets) { fprintf(stderr, "a clean completion dropped the TQ base-address copy\n"); return 1; }
    scenario = 1; reads = 0; recovery = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result == 0 || recovery != 1) {
        fprintf(stderr, "transient DART fault returned %d; recovery=%d\n", result, recovery);
        return 1;
    }
    if (forgets != 1) { fprintf(stderr, "the wedge exit kept the TQ base-address copy (forgets=%d)\n", forgets); return 1; }
    scenario = 3; reads = 0; recovery = 0; pages_released = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -EIO || pages_released != 1 || recovery || dev.scratch_retained) {
        fprintf(stderr, "completed drain: rc=%d released=%d recovery=%d\n", result, pages_released, recovery);
        return 1;
    }
    if (forgets != 2) { fprintf(stderr, "the contained-fault exit kept the TQ base-address copy (forgets=%d)\n", forgets); return 1; }
    scenario = 2; reads = 0; recovery = 0; pages_released = 0; released_before_recovery = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -EIO || pages_released || recovery || !dev.scratch_retained) {
        fprintf(stderr, "fault after scratch: rc=%d released=%d recovery=%d retained=%d\n",
                result, pages_released, recovery, dev.scratch_retained);
        return 1;
    }
    dev.scratch_retained = false; dev.wedged = 0; scenario = 4; reads = drains = recovery = pages_released = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -ENOMEM || drains != 2 || pages_released || recovery || !dev.scratch_retained) {
        fprintf(stderr, "second drain failed: rc=%d drains=%d released=%d retained=%d\n",
                result, drains, pages_released, dev.scratch_retained);
        return 1;
    }
    dev.scratch_retained = false; dev.wedged = 0; scenario = 5; reads = drains = recovery = pages_released = 0;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -EIO || drains != ANE_DART_SCRATCH_MAX || pages_released || recovery || !dev.scratch_retained) {
        fprintf(stderr, "scratch cap: rc=%d drains=%d released=%d retained=%d\n",
                result, drains, pages_released, dev.scratch_retained);
        return 1;
    }
    dev = (struct ane_device){0}; scenario = 0; recovery = 0; submit_us = 2500000;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -ETIMEDOUT || recovery != 1) {
        fprintf(stderr, "default deadline: rc=%d recovery=%d\n", result, recovery);
        return 1;
    }
    dev = (struct ane_device){0}; recovery = 0; tm_timeout_ms = 5000;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result || recovery) {
        fprintf(stderr, "extended deadline: rc=%d recovery=%d\n", result, recovery);
        return 1;
    }
    if (warns) {
        fprintf(stderr, "fast completion warned: warns=%d\n", warns);
        return 1;
    }
    dev = (struct ane_device){0}; recovery = 0; warns = 0; tm_timeout_ms = 5000;
    submit_us = 4000000;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result || warns != 1) {
        fprintf(stderr, "slow completion: rc=%d warns=%d\n", result, warns);
        return 1;
    }
    dev = (struct ane_device){0}; tm_timeout_ms = 5000;
    scenario = 3; reads = polls = pages_released = 0; submit_us = 0;
    drain_us = 1000 * (s64)tm_timeout_ms;
    result = ane_tm_execute(&dev, &req, NULL);
    if (result != -ETIMEDOUT || polls != 1 || pages_released || !dev.scratch_retained) {
        fprintf(stderr, "expired retry: rc=%d polls=%d released=%d retained=%d\n",
                result, polls, pages_released, dev.scratch_retained);
        return 1;
    }
    puts("completion, deadline, transient fault and scratch lifetime: PASS");
    return 0;
}
'''
with tempfile.TemporaryDirectory() as tmp:
    binary = pathlib.Path(tmp) / 'tm-test'
    subprocess.run(['cc', '-std=gnu11', '-x', 'c', '-o', str(binary), '-'],
                   input=harness + functions + main, text=True, check=True)
    subprocess.run([str(binary)], check=True)
