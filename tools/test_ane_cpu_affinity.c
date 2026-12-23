// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/* Host unit suite for ane_cpu_affinity.h: fast-cluster selection and the
 * pin() contract over fake cpufreq trees (no device, no root).
 *
 * The cases that need their own mask checked run in forked children: a mask
 * applied in the parent would leak into every later case of this process.
 *
 * The running context decides which side of case 1/4 executes: where the
 * caller's cpuset contains every fast CPU (a lab Mac, a full-machine
 * container) the pin applies in full; where it does not (a cpuset-restricted
 * container), the kernel narrows the request and the header must restore the
 * caller's mask instead of keeping a partial pin. Both behaviors are
 * correct; this suite asserts the one the host can produce and says which.
 *
 * usage: ./test_ane_cpu_affinity
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "ane_cpu_affinity.h"

static int checks;
static int fails;

static int dbg_lo = -1, dbg_hi = -1, dbg_count = -1, dbg_r = -2;

static void expect(int c, const char *m)
{
	checks++;
	if (!c) {
		printf("FAIL: %s (lo=%d hi=%d count=%d r=%d)\n", m,
		       dbg_lo, dbg_hi, dbg_count, dbg_r);
		fails++;
	}
}

static void io_or_die(int ok)
{
	if (!ok)
		_exit(3);
}

static void mkdirs(const char *path)
{
	char tmp[512];
	char *p;

	snprintf(tmp, sizeof(tmp), "%s", path);
	for (p = tmp + 1; *p; p++) {
		if (*p == '/') {
			*p = 0;
			mkdir(tmp, 0755);
			*p = '/';
		}
	}
	mkdir(tmp, 0755);
}

static void put(const char *root, const char *rel, const char *text)
{
	char path[600];
	FILE *f;

	snprintf(path, sizeof(path), "%s/%s", root, rel);
	f = fopen(path, "w");
	if (!f) {
		perror(path);
		_exit(3);
	}
	fputs(text, f);
	fclose(f);
}

/* policy<N> with cpuinfo_max_freq=freq and related_cpus [lo, hi]. */
static void put_policy(const char *root, int n, unsigned long freq,
		       int lo, int hi)
{
	char rel[96], text[64], cpus[512];
	int i, off = 0;

	snprintf(text, sizeof(text), "%lu\n", freq);
	for (i = lo; i <= hi && off < (int)sizeof(cpus) - 12; i++)
		off += snprintf(cpus + off, sizeof(cpus) - off, "%d ", i);
	snprintf(rel, sizeof(rel), "%s/cpufreq/policy%d", root, n);
	mkdirs(rel);
	snprintf(rel, sizeof(rel), "cpufreq/policy%d/cpuinfo_max_freq", n);
	put(root, rel, text);
	snprintf(rel, sizeof(rel), "cpufreq/policy%d/related_cpus", n);
	put(root, rel, cpus);
}

/* Fresh fake tree: E-cores 0-3, P-cores 4-11 (the M2 Max split). */
static void make_tree(char *buf, size_t len, unsigned long ef,
		      unsigned long pf)
{
	snprintf(buf, len, "/tmp/ane-aff-test-%d", (int)getpid());
	mkdirs(buf);
	put_policy(buf, 0, ef, 0, 3);
	put_policy(buf, 4, pf, 4, 11);
}

static void rm_tree(const char *root)
{
	char path[600];
	int i;

	for (i = 0; i < 16; i++) {
		snprintf(path, sizeof(path),
			 "%s/cpufreq/policy%d/cpuinfo_max_freq", root, i);
		unlink(path);
		snprintf(path, sizeof(path),
			 "%s/cpufreq/policy%d/related_cpus", root, i);
		unlink(path);
		snprintf(path, sizeof(path), "%s/cpufreq/policy%d", root, i);
		rmdir(path);
	}
	snprintf(path, sizeof(path), "%s/cpufreq", root);
	rmdir(path);
	snprintf(path, sizeof(path), "%s/compat-t6001", root);
	unlink(path);
	snprintf(path, sizeof(path), "%s/compat-t6021", root);
	unlink(path);
	snprintf(path, sizeof(path), "%s/compat-near", root);
	unlink(path);
	rmdir(root);
}

/* The calling process's mask, as lo/hi/count. */
static void self_mask(int *lo, int *hi, int *count)
{
	cpu_set_t cur;
	int c;

	*lo = -1;
	*hi = -1;
	*count = 0;
	if (sched_getaffinity(0, sizeof(cur), &cur) != 0)
		_exit(8);
	for (c = 0; c < CPU_SETSIZE; c++) {
		if (!CPU_ISSET(c, &cur))
			continue;
		if (*lo < 0)
			*lo = c;
		*hi = c;
		(*count)++;
	}
}

/* Does the caller's cpuset contain every CPU in [lo, hi]? */
static int all_allowed(int lo, int hi)
{
	cpu_set_t cur;
	int c, ok = 1;

	if (sched_getaffinity(0, sizeof(cur), &cur) != 0)
		_exit(8);
	for (c = lo; c <= hi; c++)
		if (!CPU_ISSET(c, &cur))
			ok = 0;
	return ok;
}

/* fork a child that (optionally) narrows its own mask, pins, and reports the
 * resulting lo/hi/count over a pipe; the exit code is pin()'s return. */
static const char *child_dt = "/dev/null";	/* no chip named */
/* When set, the child narrows itself to exactly these two CPUs first (the
 * pre_lo/pre_hi range of child_pin needs neighbours; a cpuset may be sparse). */
static int child_pair[2] = { -1, -1 };

static int child_pin(const char *root, const char *kill_env,
		     int pre_lo, int pre_hi, int *out_lo, int *out_hi,
		     int *out_count)
{
	int fds[2];
	pid_t pid;
	int status;

	if (pipe(fds))
		_exit(3);
	pid = fork();
	if (pid < 0)
		_exit(3);
	if (pid == 0) {
		char v[8];
		int r;

		close(fds[0]);
		if (kill_env) {
			snprintf(v, sizeof(v), "%s", kill_env);
			setenv("ANE_PIN_FAST", v, 1);
		} else {
			unsetenv("ANE_PIN_FAST");
		}
		setenv(ANE_AFFINITY_SYSFS_ENV, root, 1);
		setenv(ANE_AFFINITY_DT_ENV, child_dt, 1);
		if (pre_lo >= 0) {
			cpu_set_t want;
			int c;

			CPU_ZERO(&want);
			for (c = pre_lo; c <= pre_hi; c++)
				CPU_SET(c, &want);
			if (sched_setaffinity(0, sizeof(want), &want) != 0)
				_exit(9);
		}
		if (child_pair[0] >= 0) {
			cpu_set_t want;

			CPU_ZERO(&want);
			CPU_SET(child_pair[0], &want);
			CPU_SET(child_pair[1], &want);
			if (sched_setaffinity(0, sizeof(want), &want) != 0)
				_exit(9);
		}
		r = ane_cpu_affinity_pin();
		{
			cpu_set_t got;
			int lo = -1, hi = -1, count = 0, c;

			if (sched_getaffinity(0, sizeof(got), &got) != 0)
				_exit(8);
			for (c = 0; c < CPU_SETSIZE; c++) {
				if (!CPU_ISSET(c, &got))
					continue;
				if (lo < 0)
					lo = c;
				hi = c;
				count++;
			}
			io_or_die(write(fds[1], &lo, sizeof(lo)) == sizeof(lo));
			io_or_die(write(fds[1], &hi, sizeof(hi)) == sizeof(hi));
			io_or_die(write(fds[1], &count,
					sizeof(count)) == sizeof(count));
		}
		close(fds[1]);
		_exit(r);
	}
	close(fds[1]);
	{
		int lo = -1, hi = -1, count = -1;

		io_or_die(read(fds[0], &lo, sizeof(lo)) == sizeof(lo));
		io_or_die(read(fds[0], &hi, sizeof(hi)) == sizeof(hi));
		io_or_die(read(fds[0], &count, sizeof(count)) == sizeof(count));
		close(fds[0]);
		waitpid(pid, &status, 0);
		*out_lo = lo;
		*out_hi = hi;
		*out_count = count;
		if (WIFEXITED(status))
			return WEXITSTATUS(status);
		return -2;
	}
}

int main(void)
{
	char root[128];
	int lo, hi, count, r;
	int self_lo, self_hi, self_count;
	int full_pin_possible;

	self_mask(&self_lo, &self_hi, &self_count);
	make_tree(root, sizeof(root), 2064000UL, 3456000UL);
	full_pin_possible = all_allowed(4, 11);

	/* 1: two-class tree. Full-cpuset host: every fast CPU is pinned.
	 * Restricted host: the kernel narrows {4-11} to a subset, the header
	 * detects the loss and restores the caller's mask. */
	r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
	if (full_pin_possible) {
		expect(r == 1, "case1 pin returns 1 (full cpuset)");
		expect(lo == 4 && hi == 11 && count == 8,
		       "case1 mask is exactly CPUs 4-11");
	} else {
		expect(r == 0,
		       "case1 narrowed pin refused (returns 0, restored)");
		expect(lo == self_lo && hi == self_hi &&
		       count == self_count,
		       "case1 caller mask restored exactly");
	}

	/* 2: uniform tree (every policy at one maximum) is a no-op. */
	put_policy(root, 8, 3456000UL, 8, 15);
	put_policy(root, 0, 3456000UL, 0, 3);
	r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
	expect(r == 0, "case2 uniform tree returns 0");
	expect(lo == self_lo && hi == self_hi && count == self_count,
	       "case2 mask untouched");

	/* 3: missing tree is a no-op. */
	rm_tree(root);
	r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
	expect(r == 0, "case3 missing tree returns 0");
	expect(lo == self_lo && hi == self_hi && count == self_count,
	       "case3 mask untouched");

	/* 4: ANE_PIN_FAST=0 is the kill switch; a nonzero value is not. */
	make_tree(root, sizeof(root), 2064000UL, 3456000UL);
	r = child_pin(root, "0", -1, -1, &lo, &hi, &count);
	expect(r == 0, "case4 kill switch returns 0");
	expect(lo == self_lo && hi == self_hi && count == self_count,
	       "case4 kill-switch mask untouched");
	r = child_pin(root, "1", -1, -1, &lo, &hi, &count);
	if (full_pin_possible) {
		expect(r == 1, "case4 ANE_PIN_FAST=1 still pins");
		expect(lo == 4 && count == 8, "case4 pinned mask");
	} else {
		expect(r == 0, "case4 ANE_PIN_FAST=1 refused on restricted host");
		expect(lo == self_lo && hi == self_hi &&
		       count == self_count, "case4 restore on restricted host");
	}

	/* 5: a narrower caller mask is never widened. The probe set is chosen
	 * from the caller's own allowed CPUs so sched_setaffinity succeeds
	 * here; its two CPUs are fewer than the 8 fast CPUs, so the pin must
	 * keep the caller's mask whatever the topology says. */
	{
		cpu_set_t cur;
		int a = -1, b = -1, c;

		sched_getaffinity(0, sizeof(cur), &cur);
		for (c = 0; c < CPU_SETSIZE && b < 0; c++) {
			if (!CPU_ISSET(c, &cur))
				continue;
			if (a < 0)
				a = c;
			else
				b = c;
		}
		if (a >= 0 && b >= 0) {
			r = child_pin(root, NULL, a, b, &lo, &hi, &count);
			expect(r == 0, "case5 narrower caller returns 0");
			expect(lo == a && hi == b && count == 2,
			       "case5 caller mask kept exactly");
		}
	}

	/* 6: a deliberate 4-CPU caller mask (fewer than the 8 fast CPUs) is
	 * also kept: pinning is for scheduler luck, not for overriding a
	 * caller's own narrower choice. */
	{
		cpu_set_t cur;
		int pick[4], np = 0, c, plo, phi;

		sched_getaffinity(0, sizeof(cur), &cur);
		for (c = 0; c < CPU_SETSIZE && np < 4; c++)
			if (CPU_ISSET(c, &cur))
				pick[np++] = c;
		if (np == 4) {
			r = child_pin(root, NULL, pick[0], pick[3],
				      &lo, &hi, &count);
			plo = pick[0];
			phi = pick[3];
			expect(r == 0, "case6 4-CPU caller returns 0");
			expect(lo == plo && hi == phi && count == 4,
			       "case6 4-CPU caller mask kept");
		}
	}

	/* 7: the full-pin path itself, on any host: a tree whose fast policy
	 * lists only CPUs the caller's cpuset already allows. Pin must apply
	 * in full and the mask must read back exactly. The allowed CPUs are
	 * taken in order, the slow policy holds the first four CPU numbers
	 * the caller does NOT hold (or 0-3 when every CPU is allowed and the
	 * two classes still differ by frequency). */
	{
		cpu_set_t cur;
		int allowed[CPU_SETSIZE], na = 0, c, k;
		char buf[256], rel[200];
		int off = 0;

		sched_getaffinity(0, sizeof(cur), &cur);
		for (c = 0; c < CPU_SETSIZE && na < 4; c++)
			if (CPU_ISSET(c, &cur))
				allowed[na++] = c;
		if (na == 4) {
			make_tree(root, sizeof(root), 2064000UL, 2064000UL);
			for (k = 0; k < na; k++)
				off += snprintf(buf + off, sizeof(buf) - off,
						"%d ", allowed[k]);
			snprintf(rel, sizeof(rel),
				 "cpufreq/policy4/related_cpus");
			put(root, rel, buf);
			/* policy0 and policy4 now share a maximum with
			 * overlapping CPUs; give the fast policy a higher
			 * maximum so it is the only fast class. */
			put_policy(root, 0, 2064000UL, allowed[0],
				   allowed[3]);
			snprintf(rel, sizeof(rel),
				 "cpufreq/policy4/cpuinfo_max_freq");
			put(root, rel, "3456000\n");
		r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
		dbg_lo = lo;
		dbg_hi = hi;
		dbg_count = count;
		dbg_r = r;
		expect(r == 1, "case7 allowed fast set pins");
		expect(lo == allowed[0] && hi == allowed[3] &&
		       count == 4, "case7 mask is the fast set");
		}
	}

	/* 8-15: two tied fast policies (the M1 Max split: 2-5 and 6-9), built
	 * from four CPUs the caller holds. The chip named by the device tree
	 * decides between every tied policy and the one that holds the lowest
	 * CPU number; ANE_PIN_FAST=all and =first override the chip. */
	{
		cpu_set_t cur;
		int al[4], na = 0, c, whole;
		char t6001[160], other[160], near[160];

		sched_getaffinity(0, sizeof(cur), &cur);
		for (c = 0; c < CPU_SETSIZE && na < 4; c++)
			if (CPU_ISSET(c, &cur))
				al[na++] = c;
		if (na == 4) {
			/* A caller that holds exactly these four CPUs is
			 * already on the whole fast set: pin() then has
			 * nothing to do and returns 0. */
			whole = self_count == 4 ? 0 : 1;
			rm_tree(root);
			snprintf(root, sizeof(root), "/tmp/ane-aff-test-%d",
				 (int)getpid());
			mkdirs(root);
			put_policy(root, 0, 2064000UL, al[0], al[0]);
			/* The policy with the higher number holds the lowest
			 * CPUs: the choice is by CPU, not by name or by the
			 * order readdir returns. */
			put_policy(root, 6, 3228000UL, al[0], al[0]);
			{
				char cpus[64];

				snprintf(cpus, sizeof(cpus), "%d %d ",
					 al[0], al[1]);
				put(root, "cpufreq/policy6/related_cpus", cpus);
				put_policy(root, 2, 3228000UL, al[2], al[2]);
				snprintf(cpus, sizeof(cpus), "%d %d ",
					 al[2], al[3]);
				put(root, "cpufreq/policy2/related_cpus", cpus);
			}
			snprintf(t6001, sizeof(t6001), "%s/compat-t6001", root);
			snprintf(other, sizeof(other), "%s/compat-t6021", root);
			snprintf(near, sizeof(near), "%s/compat-near", root);
			{
				static const char a[] =
					"apple,j316c\0apple,t6001\0apple,arm-platform";
				static const char b[] =
					"apple,j414c\0apple,t6021\0apple,arm-platform";
				static const char n[] =
					"apple,t60010\0xapple,t6001\0apple,t600";
				FILE *f;

				f = fopen(t6001, "wb");
				io_or_die(f && fwrite(a, 1, sizeof(a), f) == sizeof(a));
				fclose(f);
				f = fopen(other, "wb");
				io_or_die(f && fwrite(b, 1, sizeof(b), f) == sizeof(b));
				fclose(f);
				f = fopen(near, "wb");
				io_or_die(f && fwrite(n, 1, sizeof(n), f) == sizeof(n));
				fclose(f);
			}

			child_dt = t6001;
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == 1, "case8 T6001 pins");
			expect(lo == al[0] && hi == al[1] && count == 2,
			       "case8 T6001 mask is the tied policy with the lowest CPU");

			child_dt = other;
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == whole, "case9 another chip pins every tied policy");
			expect(lo == al[0] && hi == al[3] && count == 4,
			       "case9 another chip mask is both tied policies");

			child_dt = t6001;
			r = child_pin(root, "all", -1, -1, &lo, &hi, &count);
			expect(r == whole, "case10 ANE_PIN_FAST=all on T6001");
			expect(lo == al[0] && hi == al[3] && count == 4,
			       "case10 all: both tied policies");

			child_dt = other;
			r = child_pin(root, "first", -1, -1, &lo, &hi, &count);
			expect(r == 1, "case11 ANE_PIN_FAST=first on another chip");
			expect(lo == al[0] && hi == al[1] && count == 2,
			       "case11 first: one tied policy");

			/* A caller on the other tied policy is not moved. */
			child_dt = t6001;
			child_pair[0] = al[2];
			child_pair[1] = al[3];
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == 0, "case12 caller on the other cluster returns 0");
			expect(lo == al[2] && hi == al[3] && count == 2,
			       "case12 caller on the other cluster keeps its mask");
			/* One CPU of each tied policy: not a superset of the
			 * target either, so it is kept too. */
			child_pair[0] = al[1];
			child_pair[1] = al[2];
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == 0, "case12 caller across both clusters returns 0");
			expect(lo == al[1] && hi == al[2] && count == 2,
			       "case12 caller across both clusters keeps its mask");
			child_pair[0] = child_pair[1] = -1;

			/* A name that only starts like, ends like or is a
			 * prefix of the chip's is another chip. */
			child_dt = near;
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == whole, "case13 near-miss chip name");
			expect(lo == al[0] && hi == al[3] && count == 4,
			       "case13 near miss: both tied policies");

			child_dt = t6001;
			r = child_pin(root, "0", -1, -1, &lo, &hi, &count);
			expect(r == 0, "case14 kill switch on T6001 returns 0");
			expect(lo == self_lo && hi == self_hi &&
			       count == self_count, "case14 kill switch mask untouched");

			/* An unreadable compatible file names no chip. */
			child_dt = "/nonexistent/compatible";
			r = child_pin(root, NULL, -1, -1, &lo, &hi, &count);
			expect(r == whole, "case15 unreadable device tree");
			expect(lo == al[0] && hi == al[3] && count == 4,
			       "case15 unreadable device tree: both tied policies");
			child_dt = "/dev/null";
		}
	}

	rm_tree(root);
	printf("%d checks, %d failures\n", checks, fails);
	return fails ? 1 : 0;
}
