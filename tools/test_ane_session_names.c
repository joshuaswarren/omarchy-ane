// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/* Test and time the same resolver that CALL, CHAIN and PLAN use. No DRM
 * device is opened: use synthetic names bound to shared dummy keys. */
#define ANE_SESSION_TEST
#ifndef ANE_SESSION_SOURCE
#define ANE_SESSION_SOURCE "ane-session.c"
#endif
#include ANE_SESSION_SOURCE

static void expect(int ok, const char *what)
{
	if (!ok) {
		fprintf(stderr, "FAIL name index: %s\n", what);
		exit(1);
	}
}

static void bind_name(struct session *s, struct session_key *k, const char *name)
{
#if defined(ANE_SESSION_NAMES_BASELINE) && !defined(ANE_SESSION_NAME_BUCKETS)
	uint32_t slot;

	/* Populate the same slots as the old LOAD/LOADIDX; setup is untimed. */
	for (slot = 0; s->progs[slot].name; slot++) {
	}
	s->progs[slot].name = strdup(name);
	expect(s->progs[slot].name != NULL, "fixture allocation");
	s->progs[slot].key = k;
	s->nprogs++;
#else
	expect(session_prog_bind(s, k, name) == 0, "fixture binding");
#endif
}

static void expect_lookup(struct session *s, const char *name,
			  struct session_prog *want)
{
	if (session_prog_find(s, name) != want) {
		fprintf(stderr, "FAIL name index lookup: %s\n", name);
		exit(1);
	}
}

static void check_slot(struct session *s, const char *name, int slot)
{
	expect_lookup(s, name, slot < 0 ? NULL : &s->progs[slot]);
}

static unsigned slot_id(const struct session *s, const struct session_prog *p)
{
	return p ? (unsigned)(p - s->progs) + 1u : 0u;
}

#ifndef ANE_SESSION_NAMES_BASELINE
static void collision_names(char (*names)[48], unsigned count, uint32_t home)
{
	unsigned i, found = 0;
	char label[48];

	for (i = 0; i < 100000 && found < count; i++) {
		snprintf(label, sizeof(label), "collision-%u", i);
		if (session_name_home(label) == home) {
			strcpy(names[found++], label);
		}
	}
	expect(found == count, "collision fixture generation");
}

static void check_wrapped_cluster(void)
{
	struct session s = { .lock_fd = -1, .dev_fd = -1 };
	char names[9][48];
	unsigned i;

	collision_names(names, 6, ANE_SESSION_NAME_MASK);
	collision_names(names + 6, 2, 0);
	collision_names(names + 8, 1, 1);
	for (i = 0; i < 9; i++) {
		bind_name(&s, &s.keys[i % 2], names[i]);
		check_slot(&s, names[i], (int)i);
	}
	session_prog_free(&s, &s.progs[2]);
	session_prog_free(&s, &s.progs[0]);
	for (i = 0; i < 9; i++) {
		check_slot(&s, names[i], i == 0 || i == 2 ? -1 : (int)i);
	}
	bind_name(&s, &s.keys[1], names[2]);
	check_slot(&s, names[2], 0);
	expect(s.progs[0].key == &s.keys[1], "reused slot has new key");
	check_slot(&s, names[0], -1);
	session_free(&s);
	for (i = 0; i < ANE_SESSION_NAME_BUCKETS; i++) {
		expect(!s.name_slots[i], "empty table after cleanup");
	}
}

static void check_full_and_sparse(void)
{
	struct session s = { .lock_fd = -1, .dev_fd = -1 };
	char names[ANE_SESSION_MAX_PROGS][48], old[48];
	unsigned i, slot;

	for (i = 0; i < ANE_SESSION_MAX_PROGS; i++) {
		snprintf(names[i], sizeof(names[i]), "stage%03u_prefill_v1", i);
		bind_name(&s, &s.keys[i % 2], names[i]);
	}
	for (i = 0; i < 4 * ANE_SESSION_NAME_BUCKETS; i++) {
		slot = (i * 37u) % ANE_SESSION_MAX_PROGS;
		strcpy(old, names[slot]);
		session_prog_free(&s, &s.progs[slot]);
		check_slot(&s, old, -1);
		snprintf(names[slot], sizeof(names[slot]), "replacement_%u", i);
		bind_name(&s, &s.keys[i % 2], names[slot]);
		check_slot(&s, old, -1);
		check_slot(&s, names[slot], (int)slot);
	}
	for (i = 0; i < ANE_SESSION_MAX_PROGS; i++) {
		check_slot(&s, names[i], (int)i);
		if (i + 1 < ANE_SESSION_MAX_PROGS)
			session_prog_free(&s, &s.progs[i]);
	}
	expect(s.nprogs == 1, "sparse singleton count");
	check_slot(&s, names[0], -1);
	check_slot(&s, names[ANE_SESSION_MAX_PROGS - 1], ANE_SESSION_MAX_PROGS - 1);
	session_free(&s);
	expect(s.nprogs == 0, "all bindings released");
}
#endif

static uint64_t ns_now(void)
{
	struct timespec t;

	expect(!clock_gettime(CLOCK_MONOTONIC, &t), "monotonic clock");
	return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static void measure(unsigned programs, unsigned depth, int misses)
{
	struct session s = { .lock_fd = -1, .dev_fd = -1 };
	char names[ANE_SESSION_MAX_PROGS][48];
	const char *query[64];
	int slots[64];
	const unsigned rounds = 1048576u / depth;
	unsigned i, r;
	uint64_t start, elapsed, expected = 0, checksum = 0;

	for (i = 0; i < programs; i++) {
		snprintf(names[i], sizeof(names[i]), "layer%03u_qkv_prefill", i);
		bind_name(&s, &s.keys[i % 2], names[i]);
	}
	/* Resolve an ordered chain in the tail of a session's registered
	 * names. The mixed case replaces every eighth query with a miss. */
	for (i = 0; i < depth; i++) {
		slots[i] = misses && !(i % 8) ? -1 : (int)(programs - depth + i);
		query[i] = slots[i] < 0 ? "missing_qkv_prefill" : names[slots[i]];
		check_slot(&s, query[i], slots[i]);
		expected += slots[i] + 1;
	}
	start = ns_now();
	for (r = 0; r < rounds; r++) {
		for (i = 0; i < depth; i++) {
			checksum += slot_id(&s, session_prog_find(&s, query[i]));
		}
	}
	elapsed = ns_now() - start;
	expect(checksum == expected * rounds, "timed lookup checksum");
	printf("%u %u %d %llu %.4f\n", programs, depth, misses,
	       (unsigned long long)checksum, (double)elapsed / (rounds * depth));
	session_free(&s);
}

int main(int argc, char **argv)
{
	(void)argv;
	if (argc == 1) {
#ifndef ANE_SESSION_NAMES_BASELINE
		check_wrapped_cluster();
		check_full_and_sparse();
		puts("PASS: wrapped collisions, full-capacity churn and sparse survivors");
#endif
		return 0;
	}
	measure(1, 1, 0);
	measure(20, 20, 0);
	measure(64, 64, 0);
	measure(240, 64, 0);
	measure(240, 64, 1);
	return 0;
}
