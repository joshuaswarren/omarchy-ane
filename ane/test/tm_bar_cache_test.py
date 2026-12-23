#!/usr/bin/env python3
"""Compile the real ane_tm_enqueue with its TQ base-address shadow over a fake queue file; no device proof.

tq_bar_cache 0 writes all 32 TQ_BAR1 words for every job, 1 skips the channels that were unused and stay unused,
2 skips every word equal to the driver's copy, 3 writes all and reads back the ones 2 would skip. The checks:

- at 0 and 3 the engine sees the same 36 writes per job as before the parameter existed;
- at 1 every non-zero word is written for every job and only zero-on-zero words are skipped;
- at 2 the write count is the number of changed words;
- at 1 and 2 the first job after a forget, or on another queue, writes all 32;
- with a queue file that keeps its values, the registers equal the request after every enqueue, in every mode, for
  a long random sequence of requests, forgets, queue changes and mode switches;
- at 3 a register changed behind the driver is counted as a mismatch and still ends right;
- at 2 the same change is NOT seen (that is what 3 is for); at 1 a used channel is rewritten anyway;
- the parameter refuses anything but 0, 1, 2, 3;
- every function that arms, cycles or quiesces the task manager, and both failure exits of ane_tm_execute, drop
  the copy.
"""
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]


def function(text, signature):
    start = text.index(signature)
    end = text.index('\n}', start) + 2
    return text[start:end]


tm = (ROOT / 'ane/src/ane_tm.c').read_text()
uapi = (ROOT / 'ane/src/uapi/drm/ane_accel.h').read_text()
tiles = re.search(r'#define ANE_TILE_COUNT\s+(\S+)', uapi).group(1)
defines = '\n'.join(re.findall(r'^#define (?:TQ_(?:STATUS|BAR1|NID1|SIZE1|ADDR1)\(.*|ANE_TQ_BAR_\w+\s.*)$', tm, re.MULTILINE))
parts = [
    'static unsigned int tq_bar_cache = ANE_TQ_BAR_ALL;',
    function(tm, 'static int ane_tq_bar_cache_set('),
    function(tm, 'static void ane_tq_bar_forget('),
    function(tm, 'int ane_tm_enqueue('),
]

failures = 0


def check(cond, what):
    global failures
    if not cond:
        print(f'FAIL: {what}')
        failures += 1


# Source-level: the copy is dropped wherever the queue file can change behind the driver.
for sig, want in (('void ane_tm_enable(', 1), ('static int ane_pd_cycle(', 1), ('int ane_tm_quiesce(', 1),
                  ('int ane_tm_execute(', 2)):
    body = function(tm, sig)
    check(body.count('ane_tq_bar_forget(ane);') == want, f'{sig.strip("(")} drops the copy {want} time(s)')
execute = function(tm, 'int ane_tm_execute(')
check(execute.split('\nwedge:\n', 1)[-1].lstrip().startswith('ane_tq_bar_forget(ane);'),
      'the wedge exit drops the copy first')
check('ane_tq_bar_forget(ane);' in execute[execute.index('if (faulted) {'):execute.index('if (err)\n\t\tgoto wedge;')],
      'the contained DART fault exit drops the copy')
check(re.search(r'static unsigned int tq_bar_cache = ANE_TQ_BAR_ALL;', tm) is not None, 'the default is 0 (write all)')

HARNESS = r'''
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define EINVAL 22
#define ANE_TILE_COUNT %(tiles)s
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
%(defines)s
struct kernel_param { void *arg; };
struct ane_tq_bar { u32 val[ANE_TILE_COUNT]; int qid; bool valid; u64 written, skipped, skipped_nonzero, verified, verified_nonzero, mismatch; };
struct ane_device { struct ane_tq_bar tq_bar; void *dev; };
struct ane_request { int qid; u32 nid, td_size, td_count, btsp_iova; u32 bar[ANE_TILE_COUNT]; };

static u32 file[0x1000 / 4];	/* the fake queue file, one word per register */
static unsigned int writes, bar_writes, reads, warns;
static int is_bar(u32 off)
{
	for (int qid = 0; qid < 8; qid++)
		if (off >= (u32)TQ_BAR1(qid, 0) && off < (u32)TQ_BAR1(qid, ANE_TILE_COUNT))
			return 1;
	return 0;
}
static void fake_write(u32 off, u32 v) { file[off / 4] = v; writes++; bar_writes += is_bar(off); }
static u32 fake_read(u32 off) { reads++; return file[off / 4]; }
#define tq_write32(ane, off, val) fake_write(off, val)
#define tq_read32(ane, off) fake_read(off)
#define dev_warn_ratelimited(dev, ...) (warns++)
static int kstrtouint(const char *s, unsigned int base, unsigned int *out)
{
	char *end;
	unsigned long v = strtoul(s, &end, base);

	if (end == s || (*end && *end != '\n'))
		return -EINVAL;
	*out = (unsigned int)v;
	return 0;
}
%(code)s

static int failures;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL: " __VA_ARGS__); puts(""); failures++; } } while (0)
static void reset_counts(void) { writes = bar_writes = reads = warns = 0; }
static int file_matches(const struct ane_request *r)
{
	for (int b = 0; b < ANE_TILE_COUNT; b++)
		if (file[TQ_BAR1(r->qid, b) / 4] != r->bar[b])
			return 0;
	return 1;
}
static u32 rnd_state = 20261223;
static u32 rnd(void) { rnd_state = rnd_state * 1664525u + 1013904223u; return rnd_state >> 8; }

int main(void)
{
	struct ane_device ane;
	struct ane_request a, b;
	struct kernel_param kp = { .arg = &tq_bar_cache };

	memset(&ane, 0, sizeof(ane));
	memset(&a, 0, sizeof(a));
	a.qid = 4; a.nid = 0x40; a.td_size = 0x274; a.td_count = 1; a.btsp_iova = 0x4000;
	for (int i = 0; i < ANE_TILE_COUNT; i++)
		a.bar[i] = i < 6 ? 0x10000u * (i + 1) : 0;
	b = a;
	b.bar[0] = 0x900000; b.bar[4] = 0x910000; b.bar[5] = 0;

	/* 0: every job is the 36 writes of the code before the parameter, and no read. */
	tq_bar_cache = ANE_TQ_BAR_ALL;
	for (int i = 0; i < 3; i++) {
		reset_counts();
		ane_tm_enqueue(&ane, i & 1 ? &b : &a);
		CHECK(writes == ANE_TILE_COUNT + 4 && bar_writes == ANE_TILE_COUNT && reads == 0, "mode 0 job %%d: %%u writes, %%u reads", i, writes, reads);
	}
	CHECK(ane.tq_bar.skipped == 0 && ane.tq_bar.verified == 0 && ane.tq_bar.written == 3 * ANE_TILE_COUNT, "mode 0 counts");

	/* 1: only a word that was 0 and stays 0 is skipped. a has 6 channels in use, b has 5 (two moved, one dropped). */
	tq_bar_cache = ANE_TQ_BAR_UNUSED;
	ane_tq_bar_forget(&ane);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == ANE_TILE_COUNT && writes == ANE_TILE_COUNT + 4, "mode 1 after forget: %%u BAR writes", bar_writes);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == 6 && writes == 10 && reads == 0 && file_matches(&a), "mode 1 repeat: %%u BAR writes, %%u reads", bar_writes, reads);
	reset_counts(); ane_tm_enqueue(&ane, &b);
	CHECK(bar_writes == 6 && file_matches(&b), "mode 1, a to b (the dropped channel is written to 0): %%u BAR writes", bar_writes);
	reset_counts(); ane_tm_enqueue(&ane, &b);
	CHECK(bar_writes == 5 && file_matches(&b), "mode 1, b again: %%u BAR writes", bar_writes);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == 6 && file_matches(&a), "mode 1, b to a (the channel comes back): %%u BAR writes", bar_writes);
	CHECK(ane.tq_bar.skipped_nonzero == 0, "mode 1 never skips a non-zero word");
	/* a used channel changed behind the driver is rewritten anyway */
	file[TQ_BAR1(4, 2) / 4] = 0;
	ane_tm_enqueue(&ane, &a);
	CHECK(file_matches(&a), "mode 1 rewrites a used channel whatever the register held");

	/* 2: the first job after a forget writes all 32, a repeat writes none, a job with 3 changed words writes 3. */
	tq_bar_cache = ANE_TQ_BAR_UNCHANGED;
	ane_tq_bar_forget(&ane);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == ANE_TILE_COUNT && writes == ANE_TILE_COUNT + 4, "mode 2 after forget: %%u BAR writes", bar_writes);
	{
		u64 nz0 = ane.tq_bar.skipped_nonzero;

		reset_counts(); ane_tm_enqueue(&ane, &a);
		CHECK(bar_writes == 0 && writes == 4 && reads == 0, "mode 2 repeat: %%u BAR writes, %%u writes, %%u reads", bar_writes, writes, reads);
		CHECK(ane.tq_bar.skipped_nonzero == nz0 + 6, "mode 2 repeat counts 6 non-zero skips");
	}
	reset_counts(); ane_tm_enqueue(&ane, &b);
	CHECK(bar_writes == 3 && file_matches(&b), "mode 2, 3 changed words: %%u BAR writes", bar_writes);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == 3 && file_matches(&a), "mode 2, back: %%u BAR writes", bar_writes);
	ane_tq_bar_forget(&ane);
	reset_counts(); ane_tm_enqueue(&ane, &a);
	CHECK(bar_writes == ANE_TILE_COUNT, "mode 2 after a second forget: %%u BAR writes", bar_writes);
	/* another queue is another set of registers: nothing of the copy applies */
	b.qid = 5;
	reset_counts(); ane_tm_enqueue(&ane, &b);
	CHECK(bar_writes == ANE_TILE_COUNT && file_matches(&b), "mode 2 on another queue: %%u BAR writes", bar_writes);
	tq_bar_cache = ANE_TQ_BAR_UNUSED;
	b.qid = 4;
	ane_tm_enqueue(&ane, &b);
	b.qid = 5;
	reset_counts(); ane_tm_enqueue(&ane, &b);
	CHECK(bar_writes == ANE_TILE_COUNT && file_matches(&b), "mode 1 on another queue: %%u BAR writes", bar_writes);
	b.qid = 4;

	/* 3: writes all 32 like 0, reads back the words 2 would skip, and sees a register changed behind it. */
	tq_bar_cache = ANE_TQ_BAR_AUDIT;
	ane_tq_bar_forget(&ane);
	ane_tm_enqueue(&ane, &a);
	file[TQ_BAR1(4, 2) / 4] = 0;	/* the hardware drops one word after the job */
	{
		u64 v0 = ane.tq_bar.verified, m0 = ane.tq_bar.mismatch, n0 = ane.tq_bar.verified_nonzero;

		reset_counts(); ane_tm_enqueue(&ane, &a);
		CHECK(bar_writes == ANE_TILE_COUNT && reads == ANE_TILE_COUNT, "mode 3: %%u BAR writes, %%u reads", bar_writes, reads);
		CHECK(ane.tq_bar.mismatch == m0 + 1 && ane.tq_bar.verified == v0 + ANE_TILE_COUNT - 1 && warns == 1,
		      "mode 3 counts one mismatch (%%llu) and 31 verified (%%llu)", (unsigned long long)(ane.tq_bar.mismatch - m0),
		      (unsigned long long)(ane.tq_bar.verified - v0));
		CHECK(ane.tq_bar.verified_nonzero == n0 + 5, "mode 3 counts the 5 non-zero words that agreed");
		CHECK(file_matches(&a), "mode 3 leaves the registers right");
		reset_counts(); ane_tm_enqueue(&ane, &b);
		CHECK(bar_writes == ANE_TILE_COUNT && reads == ANE_TILE_COUNT - 3, "mode 3 reads only the unchanged words: %%u", reads);
	}

	/* 2 cannot see the same change: this is the hazard 3 exists to rule out on a chip. */
	tq_bar_cache = ANE_TQ_BAR_UNCHANGED;
	ane_tq_bar_forget(&ane);
	ane_tm_enqueue(&ane, &a);
	file[TQ_BAR1(4, 2) / 4] = 0;
	ane_tm_enqueue(&ane, &a);
	CHECK(!file_matches(&a), "mode 2 does not notice a register changed behind the driver");

	/* With a queue file that keeps its values, the registers equal the request after every enqueue. */
	memset(file, 0xff, sizeof(file));
	ane_tq_bar_forget(&ane);
	{
		struct ane_request r = a;
		u64 skipped0 = ane.tq_bar.skipped;

		for (int step = 0; step < 200000; step++) {
			u32 x = rnd();

			tq_bar_cache = x %% 16 == 0 ? rnd() %% 4 : tq_bar_cache;
			if (x %% 97 == 0)
				ane_tq_bar_forget(&ane);
			if (x %% 211 == 0)
				r.qid = 4 + (int)(rnd() %% 2);
			for (int k = (int)(rnd() %% 5); k > 0; k--)
				r.bar[rnd() %% ANE_TILE_COUNT] = rnd() %% 4 ? rnd() & ~0x3fffu : 0;
			ane_tm_enqueue(&ane, &r);
			if (!file_matches(&r)) {
				CHECK(0, "step %%d mode %%u: the registers differ from the request", step, tq_bar_cache);
				break;
			}
		}
		CHECK(ane.tq_bar.skipped > skipped0, "the random run skipped some words");
	}

	/* The parameter. */
	tq_bar_cache = ANE_TQ_BAR_ALL;
	CHECK(ane_tq_bar_cache_set("1", &kp) == 0 && tq_bar_cache == 1, "set 1");
	CHECK(ane_tq_bar_cache_set("2\n", &kp) == 0 && tq_bar_cache == 2, "set 2");
	CHECK(ane_tq_bar_cache_set("3", &kp) == 0 && tq_bar_cache == 3, "set 3");
	CHECK(ane_tq_bar_cache_set("4", &kp) == -EINVAL && tq_bar_cache == 3, "4 is refused and nothing changes");
	CHECK(ane_tq_bar_cache_set("on", &kp) == -EINVAL && tq_bar_cache == 3, "a word is refused");
	CHECK(ane_tq_bar_cache_set("0", &kp) == 0 && tq_bar_cache == 0, "set 0");

	printf("RESULT: %%d failures\n", failures);
	return failures != 0;
}
'''
with tempfile.TemporaryDirectory(prefix='ane-tm-bar-cache-') as work:
    work = pathlib.Path(work)
    source = work / 'test.c'
    source.write_text(HARNESS % {'tiles': tiles, 'defines': defines, 'code': '\n\n'.join(parts)})
    build = subprocess.run(['gcc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                            '-o', str(work / 'test'), str(source)], capture_output=True, text=True, check=False)
    if build.returncode:
        print(build.stderr, file=sys.stderr)
        raise SystemExit(2)
    rc = subprocess.run([str(work / 'test')], check=False).returncode
print(f'SOURCE: {failures} failures')
raise SystemExit(1 if rc or failures else 0)
