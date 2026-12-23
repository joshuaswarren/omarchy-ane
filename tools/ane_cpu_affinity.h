// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#ifndef ANE_CPU_AFFINITY_H
#define ANE_CPU_AFFINITY_H

/*
 * ane_cpu_affinity.h -- keep an ANE serving process on the fast CPU clusters.
 *
 * On Apple Silicon under Linux the scheduler may place a task that sleeps for
 * most of each ANE step on an efficiency core. On the M2 Max a decode thread
 * and its ane-session child moved there mid-run once and every ANE call then
 * cost 0.72 ms more (receipts/2026-10-15-m2-qwen-pin-pcores): 11 of the run's
 * steps had all 38 calls on an efficiency core and all 11 were slower in the
 * ANE phase than every step that ran none. The exec time did not change, so
 * the loss is host-side placement, not the device.
 *
 * This header pins the calling thread to the CPUs of the cpufreq policies
 * that share the highest cpuinfo_max_freq (the fast cluster, every tied
 * policy -- on the M2 Max policies 4 and 8, CPUs 4-11). Threads and child
 * processes created afterwards inherit the mask, so an ane-session child of
 * a pinned launcher and the worker threads of a pinned session inherit it.
 *
 * On the M1 Max (T6001) the mask is one of the two tied policies, the one
 * that holds the lowest CPU number (policy2, CPUs 2-5). Measured on the
 * 16-inch M1 Max, receipts/2026-12-23-m1max-submitter-cluster: a 20-program
 * chain pass takes 1.18 ms of device time when the submitting thread runs on
 * CPUs 2-5 and 1.33 ms when it runs on CPUs 6-9 (20 legs of 200 passes under
 * taskset: 1.17 to 1.19 ms against 1.32 to 1.33 ms), and under the eight-CPU
 * mask the scheduler moves the thread between the two clusters every few
 * milliseconds. The clock of the two clusters differed by 3 percent; the
 * cause is not known. No other chip has been measured, so every other chip
 * keeps every tied policy.
 * ANE_PIN_FAST=all asks for every tied policy on any chip and
 * ANE_PIN_FAST=first for the first one on any chip.
 *
 * The kill switch is ANE_PIN_FAST=0 (any other value or an unset variable
 * leaves pinning on). A no-op where there is no cpufreq tree, where every
 * policy has the same maximum (one CPU class, nothing to prefer), where
 * sched_setaffinity is unavailable (a libc without it), or where the caller's
 * own mask does not hold every CPU of the target: a caller pinned with
 * taskset, a cpuset or an existing narrower pin (tools/pcore_mask.py,
 * tools/qwen4/ane_direct.py _pin_fast_once) keeps its mask -- this header
 * never widens or moves an affinity, it only removes CPUs the scheduler may
 * have chosen by luck.
 *
 * The mask is the whole fast cluster and not one CPU: a single-CPU pin made
 * session_prefill 13 percent slower on the M1 Max, where the main thread and
 * the pool threads it starts all shared one core
 * (receipts/2026-12-17-ane-prefill-pin-ab).
 *
 * Host-test overrides: ANE_RUN_CPUFREQ_ROOT replaces /sys/devices/system/cpu
 * with a fake tree and ANE_RUN_DT_COMPATIBLE replaces
 * /proc/device-tree/compatible. Both are compiled out of the production
 * binary behind -DANE_CPU_AFFINITY_TESTING, the same rule ane_cpu_floor.h
 * applies: a run with a preserved environment (sudo -E, env_keep, a root
 * service) must not have its view of the machine pointed anywhere but the
 * real paths.
 */

/* sched_setaffinity and CPU_SETSIZE are GNU extensions: gnu99 hides them
 * unless _GNU_SOURCE is defined before any libc header. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>

#ifdef __linux__
#include <sched.h>
#include <unistd.h>
/* glibc hides sched_setaffinity and the CPU_* macros behind __USE_GNU,
 * decided by _GNU_SOURCE when features.h is first processed. A consumer
 * that defines the macro after its own includes still loses them, so fail
 * here with the reason instead of an implicit-declaration error. */
#if defined(__GLIBC__) && !defined(__USE_GNU)
#error "ane_cpu_affinity.h: define _GNU_SOURCE before the first libc include of this translation unit (glibc keeps sched_setaffinity and CPU_* behind __USE_GNU)"
#endif
#endif

#define ANE_AFFINITY_ENV "ANE_PIN_FAST"
#define ANE_AFFINITY_SYSFS_ENV "ANE_RUN_CPUFREQ_ROOT"
#define ANE_AFFINITY_SYSFS "/sys/devices/system/cpu"
#define ANE_AFFINITY_DT_ENV "ANE_RUN_DT_COMPATIBLE"
#define ANE_AFFINITY_DT "/proc/device-tree/compatible"
/* The one chip where a single tied policy is measured to be the better mask. */
#define ANE_AFFINITY_FIRST_SOC "apple,t6001"

/* One policy: its maximum frequency and the CPUs related_cpus lists. */
struct ane_affinity_policy {
	unsigned long max_freq;
	int cpus[CPU_SETSIZE];
	int ncpus;
};

/* Parse the cpufreq tree. Returns the number of policies read (0 when the
 * tree is missing or a policy file is unreadable or malformed), and fills
 * pols with up to max_pols entries. */
static int
ane_affinity_read_policies(const char *root, struct ane_affinity_policy *pols,
			   int max_pols)
{
	char path[512];
	DIR *dir;
	struct dirent *de;
	int n = 0;

	snprintf(path, sizeof(path), "%s/cpufreq", root);
	dir = opendir(path);
	if (!dir)
		return 0;
	while ((de = readdir(dir)) != NULL && n < max_pols) {
		FILE *f;
		int cpu, count = 0;

		if (strncmp(de->d_name, "policy", 6) != 0)
			continue;
		snprintf(path, sizeof(path), "%s/cpufreq/%s/cpuinfo_max_freq",
			 root, de->d_name);
		f = fopen(path, "r");
		if (!f)
			continue;	/* malformed tree: treat as missing */
		if (fscanf(f, "%lu", &pols[n].max_freq) != 1) {
			fclose(f);
			continue;
		}
		fclose(f);
		snprintf(path, sizeof(path), "%s/cpufreq/%s/related_cpus",
			 root, de->d_name);
		f = fopen(path, "r");
		if (!f)
			continue;
		while (count < CPU_SETSIZE &&
		       fscanf(f, "%d", &cpu) == 1 && cpu >= 0 &&
		       cpu < CPU_SETSIZE)
			pols[n].cpus[count++] = cpu;
		fclose(f);
		if (count > 0)
			pols[n++].ncpus = count;
	}
	closedir(dir);
	return n;
}

/* 1 when the device tree's root compatible list (NUL-separated strings) names
 * want; 0 when it does not or the file cannot be read. */
static int
ane_affinity_dt_names(const char *path, const char *want)
{
	char buf[1024];
	size_t n, off;
	FILE *f;

	f = fopen(path, "rb");
	if (!f)
		return 0;
	n = fread(buf, 1, sizeof(buf) - 1, f);
	fclose(f);
	buf[n] = '\0';
	for (off = 0; off < n; off += strlen(buf + off) + 1) {
		if (strcmp(buf + off, want) == 0)
			return 1;
	}
	return 0;
}

/* Whether the mask is one tied policy (1) or every tied policy (0): the
 * environment's `first` or `all` when it says so, otherwise the chip. */
static int
ane_affinity_first_only(const char *env, const char *dt_path)
{
	if (env && strcmp(env, "all") == 0)
		return 0;
	if (env && strcmp(env, "first") == 0)
		return 1;
	return ane_affinity_dt_names(dt_path, ANE_AFFINITY_FIRST_SOC);
}

/* The fast-cluster CPU set: every CPU of every policy whose max_freq is the
 * highest, or with first_only the CPUs of the one such policy that holds the
 * lowest CPU number. Returns 0 and fills set when there is something to
 * prefer; nonzero when there is not (no policies, or every policy at one
 * maximum). */
static int
ane_affinity_fast_cpus(const char *root, cpu_set_t *set, int first_only)
{
	struct ane_affinity_policy pols[16];
	unsigned long top = 0;
	int n, i, j, classes = 0, first = -1, first_cpu = INT_MAX;

	CPU_ZERO(set);
	n = ane_affinity_read_policies(root, pols, 16);
	if (n == 0)
		return -1;
	for (i = 0; i < n; i++) {
		if (pols[i].max_freq > top)
			top = pols[i].max_freq;
	}
	for (i = 0; i < n; i++) {
		if (pols[i].max_freq == top)
			classes++;
	}
	if (classes == n)	/* every policy at one maximum: no fast cluster */
		return -1;
	for (i = 0; i < n; i++) {
		if (pols[i].max_freq != top)
			continue;
		for (j = 0; j < pols[i].ncpus; j++) {
			if (pols[i].cpus[j] < first_cpu) {
				first_cpu = pols[i].cpus[j];
				first = i;
			}
		}
	}
	for (i = 0; i < n; i++) {
		if (pols[i].max_freq != top || (first_only && i != first))
			continue;
		for (j = 0; j < pols[i].ncpus; j++)
			CPU_SET(pols[i].cpus[j], set);
	}
	return 0;
}

/* Pin the calling thread to the fast cluster. Returns 1 when the mask was
 * applied, 0 when the environment or the topology says this is a no-op, and
 * -1 when sched_setaffinity failed (the errno is printed once; the caller
 * continues unpinned -- a failed pin must never fail the run). */
static int
ane_cpu_affinity_pin(void)
{
#ifdef __linux__
	const char *root, *dt, *kill;
	cpu_set_t fast, cur, orig, both;

	kill = getenv(ANE_AFFINITY_ENV);
	if (kill && strcmp(kill, "0") == 0)
		return 0;
	root = ANE_AFFINITY_SYSFS;
	dt = ANE_AFFINITY_DT;
#ifdef ANE_CPU_AFFINITY_TESTING
	root = getenv(ANE_AFFINITY_SYSFS_ENV);
	if (!root || !*root)
		root = ANE_AFFINITY_SYSFS;
	dt = getenv(ANE_AFFINITY_DT_ENV);
	if (!dt || !*dt)
		dt = ANE_AFFINITY_DT;
#endif
	if (ane_affinity_fast_cpus(root, &fast,
				   ane_affinity_first_only(kill, dt)) != 0)
		return 0;
	if (sched_getaffinity(0, sizeof(cur), &cur) != 0)
		return 0;
	/* Never widen and never move: a caller whose mask lacks any CPU of
	 * the target (taskset, a cpuset, a Python-side pin, the other
	 * cluster) keeps its mask. */
	CPU_AND(&both, &cur, &fast);
	if (!CPU_COUNT(&cur) || !CPU_EQUAL(&both, &fast))
		return 0;
	if (CPU_EQUAL(&cur, &fast))
		return 0;
	orig = cur;
	if (sched_setaffinity(0, sizeof(fast), &fast) != 0) {
		fprintf(stderr, "ANE_PIN_FAST: sched_setaffinity failed: %s\n",
			strerror(errno));
		return -1;
	}
	/* The kernel intersects the request with the caller's cpuset: inside
	 * a container or a narrow cpuset the applied mask can be far smaller
	 * than the fast cluster -- even one CPU, the placement this pin
	 * exists to prevent (a one-CPU pin made session_prefill 13 percent
	 * slower on the M1 Max). Read back and restore the caller's mask
	 * when the kernel dropped CPUs; a partial pin is refused, not kept. */
	if (sched_getaffinity(0, sizeof(cur), &cur) != 0 ||
	    !CPU_EQUAL(&cur, &fast)) {
		fprintf(stderr,
			"ANE_PIN_FAST: kernel narrowed the fast mask (%d of %d CPUs); unpinning\n",
			CPU_COUNT(&cur), CPU_COUNT(&fast));
		if (sched_setaffinity(0, sizeof(orig), &orig) != 0)
			return -1;
		return 0;
	}
	return 1;
#else
	(void)getenv;
	return 0;
#endif
}

#endif /* ANE_CPU_AFFINITY_H */
