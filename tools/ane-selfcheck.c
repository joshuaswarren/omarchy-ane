// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <unistd.h>
#include "ane.h"
#include "ane_m2.h"
#include "ane_f16_add.h"

/*
// HOST-ONLY self-check: no device, no kernel, no hardware anywhere.
//
// 1. Byte identity: ane_m2_program_build() on every fixture under
//    fixtures/h14-anec/<op> must reproduce the lab Python section builder
//    (tools/h14_sections.py) byte for byte: the six <section>.bin files
//    next to each ANEC. For add those payloads are additionally the exact
//    bytes of the hardware-proven LOAD command. This proves the builder;
//    it says nothing about device behaviour.
// 2. The fp16 half-away add reference vectors (independent of numpy: the
//    ANE's add rounding, verified against a numpy ties-away oracle when
//    the vectors were pinned).
// 3. Envelope refusals: one test per refusal the lab builder raises
//    (fixtures/h14-anec README in the lab repo), plus the truncated and
//    tampered-firstTaskBytes cases. Every corruption is a named byte
//    patch on a real fixture.
//
// usage: ane-selfcheck [fixtures-dir]   (default ../fixtures/h14-anec)
*/

static const char *fixture(const char *dir, const char *op, const char *name)
{
	static char path[512];

	snprintf(path, sizeof(path), "%s/%s/%s", dir, op, name);
	return path;
}

static uint8_t *read_all(const char *path, long *out_size)
{
	FILE *fp = fopen(path, "rb");
	uint8_t *buf;
	long size;

	if (!fp) {
		printf("FAIL %s: cannot open\n", path);
		return NULL;
	}
	fseek(fp, 0, SEEK_END);
	size = ftell(fp);
	fseek(fp, 0, SEEK_SET);
	buf = malloc((uint64_t)size);
	if (!buf || fread(buf, 1, (uint64_t)size, fp) != (size_t)size) {
		printf("FAIL %s: short read\n", path);
		free(buf);
		fclose(fp);
		return NULL;
	}
	fclose(fp);
	*out_size = size;
	return buf;
}

/* With `ports`, build through ane_m2_program_build_ports instead: the
 * table must reproduce the derived build's bytes exactly. */
static int check_byte_identity(const char *dir, const char *op,
			       const struct ane_m2_port_spec *ports,
			       uint32_t port_count)
{
	static const struct {
		const char *name;
		int which;
	} table[ANE_M2_SEC_COUNT] = {
		{ "generic.bin", ANE_M2_SEC_GENERIC },
		{ "kernel.bin", ANE_M2_SEC_KERNEL },
		{ "descriptor.bin", ANE_M2_SEC_DESCRIPTOR },
		{ "operation.bin", ANE_M2_SEC_OPERATION },
		{ "procedure.bin", ANE_M2_SEC_PROCEDURE },
		{ "tdprop.bin", ANE_M2_SEC_TDPROP },
	};
	const char *anec_path = fixture(dir, op, "program-0.anec");
	uint8_t *anec;
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	long size;
	int err;
	int ok;
	int i;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	err = ports ? ane_m2_program_build_ports(anec, (uint64_t)size, ports,
						 port_count, &model, &secs)
		    : ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	free(anec);
	if (err) {
		printf("  [FAIL] %s: ane_m2_program_build: %d\n", op, err);
		return 0;
	}
	ok = 1;
	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		const char *path = fixture(dir, op, table[i].name);
		const struct ane_m2_sections *s = &secs;
		uint8_t *want = read_all(path, &size);
		int good;

		if (!want) {
			ane_m2_sections_free(&secs);
			return 0;
		}
		good = (uint64_t)size == s->sec[table[i].which].size &&
		       !memcmp(want, s->sec[table[i].which].data,
			       (uint64_t)size);
		if (!good) {
			printf("  [FAIL] %s: %s differs (%ld B want, %llu B "
			       "got)\n", op, table[i].name, size,
			       (unsigned long long)s->sec[table[i].which].size);
		}
		free(want);
		ok = ok && good;
	}
	ane_m2_sections_free(&secs);
	printf("  [%s] %s%s: six sections byte-identical\n", ok ? "ok" : "FAIL",
	       op, ports ? " (port table, output listed first)" : "");
	return ok;
}

static int check_f16_add(void)
{
	/* Pinned vectors: {a, b, expected}. Expected values were verified
	 * against the numpy ties-away oracle; ties, binade steps, subnormal
	 * and overflow edges included. */
	static const uint16_t v[][3] = {
		{ 0x0000, 0x0000, 0x0000 }, /* +0 + +0 */
		{ 0x8000, 0x8000, 0x8000 }, /* -0 + -0 */
		{ 0x8000, 0x0000, 0x0000 }, /* -0 + +0 */
		{ 0x3c00, 0x3c00, 0x4000 }, /* 1 + 1 = 2 */
		{ 0x3800, 0x0c00, 0x3801 }, /* 0.5 + 2^-12: exact tie, away up */
		{ 0xc000, 0xc000, 0xc400 }, /* -2 + -2 = -4 */
		{ 0x03ff, 0x0001, 0x0400 }, /* max + min subnormal = 2^-14 */
		{ 0x0400, 0x0001, 0x0401 }, /* 2^-14 + 2^-24, exact */
		{ 0x03ff, 0x8001, 0x03fe }, /* 1023 - 1 quanta */
		{ 0x7bff, 0x5000, 0x7c00 }, /* 65504 + 16: tie away to inf */
		{ 0x7bff, 0x4800, 0x7bff }, /* 65504 + 8: rounds back down */
		{ 0x7bff, 0xdc00, 0x7bf7 }, /* 65504 - 256 = 65248 */
		{ 0x0001, 0x0001, 0x0002 }, /* two min subnormals */
		{ 0x7e00, 0x3c00, 0x7e00 }, /* NaN propagate */
		{ 0x7c00, 0xc000, 0x7c00 }, /* inf + -2 */
		{ 0x7c00, 0xfc00, 0x7e00 }, /* inf + -inf = NaN */
		{ 0xbc00, 0x4000, 0x3c00 }, /* -1 + 2 = 1 */
		{ 0x3555, 0xb555, 0x0000 }, /* x + -x = +0 */
	};
	int ok = 1;
	printf("fp16 half-away add vectors:\n");
	for (unsigned long i = 0; i < sizeof(v) / sizeof(v[0]); i++) {
		uint16_t got = ane_f16_add_half_away(v[i][0], v[i][1]);
		int good = got == v[i][2];
		ok = ok && good;
		printf("  [%s] %04x + %04x = %04x (want %04x)\n",
		       good ? "ok" : "FAIL", v[i][0], v[i][1], got, v[i][2]);
	}
	return ok;
}

/* One refusal test: load <op>/program-0.anec, mutate it, expect refusal. */
static int check_refusal(const char *dir, const char *op, const char *what,
			 void (*mutate)(uint8_t *anec, long *size))
{
	const char *anec_path = fixture(dir, op, "program-0.anec");
	uint8_t *anec;
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	long size;
	int err;
	int good;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	mutate(anec, &size);
	err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	good = err != 0;
	printf("  [%s] %s\n", good ? "ok" : "FAIL", what);
	free(anec);
	return good;
}

static int check_port_refusal(const char *dir, const char *op,
			      const char *what,
			      const struct ane_m2_port_spec *ports,
			      uint32_t port_count)
{
	uint8_t *anec;
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	long size;
	int good;

	anec = read_all(fixture(dir, op, "program-0.anec"), &size);
	if (!anec) {
		return 0;
	}
	good = ane_m2_program_build_ports(anec, (uint64_t)size, ports,
					  port_count, &model, &secs) != 0;
	printf("  [%s] %s\n", good ? "ok" : "FAIL", what);
	free(anec);
	return good;
}

static uint64_t get_le(const uint8_t *p, int n)
{
	uint64_t v = 0;

	while (n--)
		v = v << 8 | p[n];
	return v;
}

static void put_le(uint8_t *p, uint64_t v, int n)
{
	int i;

	for (i = 0; i < n; i++)
		p[i] = (uint8_t)(v >> (8 * i));
}

/* The port-table build has no task bound beyond the header (Apple's whole
 * Parakeet encoder has 3597 tasks): matvec's two tasks repeated 100 times,
 * 200 tasks > ANE_M2_MAX_CALLS, must build. */
static int check_port_many_tasks(const char *dir,
				  const struct ane_m2_port_spec *ports,
				  uint32_t port_count)
{
	enum { REPEAT = 100 };
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint64_t tsk, krn, body, stride, out_tsk, const_off;
	uint8_t *src, *dst;
	long size;
	int good;
	unsigned k;

	src = read_all(fixture(dir, "matvec", "program-0.anec"), &size);
	if (!src)
		return 0;
	tsk = get_le(src + 0x10, 8);
	krn = get_le(src + 0x18, 8);
	body = tsk - 16;
	stride = (body + 15) & ~15ull;
	out_tsk = 16 + stride * REPEAT;
	const_off = (out_tsk + 63) & ~63ull;
	dst = calloc(1, 0x1000 + const_off + krn);
	if (!dst) {
		free(src);
		return 0;
	}
	memcpy(dst, src, 0x1000);
	for (k = 0; k < REPEAT; k++)
		memcpy(dst + 0x1000 + 16 + stride * k, src + 0x1000 + 16, body);
	memcpy(dst + 0x1000 + const_off, src + size - krn, krn);
	put_le(dst, const_off + krn, 8);
	put_le(dst + 0x0c, get_le(src + 0x0c, 4) * REPEAT, 4);
	put_le(dst + 0x10, out_tsk, 8);
	good = !ane_m2_program_build_ports(dst, 0x1000 + const_off + krn, ports,
					   port_count, &model, &secs);
	if (good)
		ane_m2_sections_free(&secs);
	printf("  [%s] port table builds a %u-task stream\n",
	       good ? "ok" : "FAIL", (unsigned)get_le(dst + 0x0c, 4));
	free(dst);
	free(src);
	return good;
}

static void mut_truncated(uint8_t *a, long *size)
{
	(void)a;
	*size /= 2; /* payload shorter than the header promises */
}

static void mut_td_size(uint8_t *a, long *size)
{
	(void)size;
	a[0x08] ^= 0x04; /* firstTaskBytes 244 -> 248, not the walked task */
}

static void mut_version(uint8_t *a, long *size)
{
	(void)size;
	a[0x24] ^= 0x04; /* header version word 1 -> 5 */
}

static void mut_input_count(uint8_t *a, long *size)
{
	(void)size;
	a[0x20] = 4; /* inputCount 4: no derivation for channels 8+ */
}

static void mut_task_words(uint8_t *a, long *size)
{
	(void)size;
	a[0x1013] |= 0x07; /* task header declares ~7400 B in a 260 B stream */
}

static void mut_task_gap(uint8_t *a, long *size)
{
	(void)size;
	a[0x10a8] = 0x01; /* nonzero byte in the real-div task-0 gap */
}

static void mut_bar_reg(uint8_t *a, long *size)
{
	(void)size;
	a[0x10e0] = 0x40; /* add src-base record 0x1110 -> 0x1100 */
}

static void mut_bar_slot(uint8_t *a, long *size)
{
	(void)size;
	/* matvec task 1's slot-1 BAR-ref at base 0x1908 (KernelDMA, tag 2)
	 * -> base 0x1108 (in the surface range; falls through both rules to
	 * "BAR-ref record outside the known register roles"). Both rules
	 * refuse. */
	a[0x11f9] = (a[0x11f9] & 0x80) | 0x04;
}

static void mut_empty_stream(uint8_t *a, long *size)
{
	(void)size;
	memset(a + 0x1000, 0, 0xcc); /* relu stream: every word a filler */
	a[0x0c] = 0;
	a[0x0d] = 0;
	a[0x0e] = 0;
	a[0x0f] = 0; /* taskCount 0 */
}

/* Island ANECs (island-c-pv, island-a-kt, island-a-attn-p1) reuse BAR
 * slot 3 across tasks with different tags (dst tag 4 in the head task,
 * KernelDMA tag 2 later). IslandBind (2026-09-30): the scratch merge
 * retags those refs to a fresh scratch bufferId (0x40) and adds a
 * scratch entry to the generic section + io table, so the islands build
 * as ONE operation record with globally unique slots. This test asserts
 * the build succeeds, the scratch entry exists, and the op refs name
 * {3 -> 0x40} with the remaining slots unchanged. */
static int check_island_scratch(const char *dir, const char *op)
{
	const char *anec_path = fixture(dir, op, "program-0.anec");
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	int err;
	int good = 1;
	unsigned i;
	int has_scratch_ref = 0;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	if (err != 0) {
		printf("  [FAIL] %s: scratch merge build failed (%d)\n", op,
		       err);
		free(anec);
		return 0;
	}
	good &= model.calls == 1;
	good &= model.scratch_io_index != UINT32_MAX;
	good &= model.scratch_io_index == model.io_count - 1;
	for (i = 0; i < model.call_ref_count[0]; i++) {
		if (model.call_refs[0][i].slot == 3 &&
		    model.call_refs[0][i].tag == 0x40) {
			has_scratch_ref = 1;
		}
	}
	good &= has_scratch_ref;
	/* Also pin the full ref table: bmm islands use srcA {5,6} -> ch5,ch6
	 * (via ascending srcA rank 0,1) alongside dst 4->ch4 and scratch 3. */
	if (model.call_ref_count[0] == 4) {
		good &= model.call_refs[0][0].slot == 3 &&
			model.call_refs[0][0].tag == 0x40;
		good &= model.call_refs[0][1].slot == 4 &&
			model.call_refs[0][1].tag == 4;
		good &= model.call_refs[0][2].slot == 5 &&
			model.call_refs[0][2].tag == 5;
		good &= model.call_refs[0][3].slot == 6 &&
			model.call_refs[0][3].tag == 6;
	} else {
		good = 0;
	}
	if (model.scratch_io_index < model.io_count &&
	    model.scratch_io_index <
		    sizeof(model.io) / sizeof(model.io[0])) {
		good &= model.io[model.scratch_io_index].buffer_id == 0x40;
		good &= model.io[model.scratch_io_index].size > 0;
	} else {
		good = 0;
	}
	ane_m2_sections_free(&secs);
	free(anec);
	printf("  [%s] %s: scratch merge build (%zu refs, scratch %llu B)\n",
	       good ? "ok" : "FAIL", op,
	       (unsigned long)model.call_ref_count[0],
	       (unsigned long long)(good ? model.io[model.io_count - 1].size :
					   0));
	return good;
}

/* ANE_M2_SCRATCH "0" or a negative value disables the merge: a negative
 * value must build exactly as "0" does (an island refuses on conflict),
 * never fall through to the enabled merge. A positive value enables it
 * and floors the scratch BO, hex included. */
static int check_scratch_env(const char *dir, const char *op)
{
	const char *anec_path = fixture(dir, op, "program-0.anec");
	static const char *const off[] = { "0", "-1", "-0x40" };
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	int good = 1;
	unsigned i;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	for (i = 0; i < sizeof(off) / sizeof(off[0]); i++) {
		int err;

		setenv("ANE_M2_SCRATCH", off[i], 1);
		err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
		if (!err) {
			good &= model.scratch_io_index == UINT32_MAX;
			ane_m2_sections_free(&secs);
		}
		printf("  [%s] %s: ANE_M2_SCRATCH=%s disables the merge "
		       "(build %d)\n", (!err && model.scratch_io_index !=
		       UINT32_MAX) ? "FAIL" : "ok", op, off[i], err);
	}
	/* A positive value floors the scratch BO, in any strtoull base. */
	setenv("ANE_M2_SCRATCH", "0x400000", 1);
	if (ane_m2_program_build(anec, (uint64_t)size, &model, &secs) == 0) {
		int floored = model.scratch_io_index < model.io_count &&
			      model.io[model.scratch_io_index].size >= 0x400000;

		good &= floored;
		printf("  [%s] %s: ANE_M2_SCRATCH=0x400000 floors the scratch "
		       "BO (%llu B)\n", floored ? "ok" : "FAIL", op,
		       (unsigned long long)(floored ?
			model.io[model.scratch_io_index].size : 0));
		ane_m2_sections_free(&secs);
	} else {
		good = 0;
		printf("  [FAIL] %s: ANE_M2_SCRATCH=0x400000 build failed\n", op);
	}
	unsetenv("ANE_M2_SCRATCH");
	free(anec);
	return good;
}

/* The header's tiles[3] declares the scratch the firmware writes in
 * full (2,637,824 B on the MobileNet ring); the BAR-ref walk sees only
 * referenced offsets. The built scratch entry must be the larger of the
 * two, plus the 16 KiB guard. Fixtures carry tiles[3] == 0, so the
 * unpatched build is the walk value; a tiny declaration changes nothing. */
static int check_declared_scratch(const char *dir, const char *op)
{
	const char *anec_path = fixture(dir, op, "program-0.anec");
	static const uint32_t declared[] = { 1, 161 };
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	uint64_t walk;
	unsigned i;
	int good = 1;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	if (ane_m2_program_build(anec, (uint64_t)size, &model, &secs)) {
		free(anec);
		return 0;
	}
	walk = model.io[model.io_count - 1].size;
	ane_m2_sections_free(&secs);
	/* w7X #385 review pin: the walk baseline itself must not regress.
	 * island-c-pv declares tiles[3] == 0, so an assign-instead-of-max
	 * mutant shrinks this fixture's scratch BO to the 16 KiB guard
	 * while the comparisons below still pass (island-c-pv walks
	 * 2,490,368 B). */
	good &= walk == 2490368ull;
	for (i = 0; i < sizeof(declared) / sizeof(declared[0]); i++) {
		uint64_t want = (uint64_t)declared[i] << 14;
		uint64_t got;

		memcpy(anec + 0x28 + 3 * 4, &declared[i], 4);
		if (ane_m2_program_build(anec, (uint64_t)size, &model,
					 &secs)) {
			good = 0;
			break;
		}
		got = model.io[model.io_count - 1].size;
		ane_m2_sections_free(&secs);
		want += 0x4000;
		good &= got == (want > walk ? want : walk);
	}
	free(anec);
	printf("  [%s] %s: tiles[3] declared scratch sizes the scratch BO "
	       "(walk %llu B)\n", good ? "ok" : "FAIL", op,
	       (unsigned long long)walk);
	return good;
}

/* Blend-pipeline islands (island-b-select-runtime,
 * island-b-select-constfill): the select lowering solo-reads the bool
 * cond through a srcA slot numbered ABOVE the srcB operand slots. The
 * blend rank rule binds srcB descending then srcA ascending onto
 * ch(5+r), so the exact op-ref tables are asserted here:
 *   select-runtime: 1->2(kernel) 3->0x40(scratch) 5->5(a) 4->6(b)
 *                   6->7(cond) 7->4(out)
 *   constfill:      1->2(kernel) 3->0x40(scratch) 4->5(b) 5->6(cond)
 *                   6->4(out)
 * The a/b/cond channel order itself is a device-validated fact (see the
 * IslandSelectRms2 notebook entry); this check pins the derived table
 * that the device matrices validate. */
struct want_ref {
	uint32_t slot;
	uint32_t tag;
};

static int check_island_blend(const char *anec_path, const char *label,
			      const struct want_ref *want, unsigned nwant)
{
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	int err;
	int good = 1;
	unsigned i;

	anec = read_all(anec_path, &size);
	if (!anec) {
		printf("  [FAIL] %s: cannot read %s\n", label, anec_path);
		return 0;
	}
	err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	if (err != 0) {
		printf("  [FAIL] %s: blend build failed (%d)\n", label, err);
		free(anec);
		return 0;
	}
	good &= model.calls == 1;
	good &= model.scratch_io_index != UINT32_MAX;
	if (model.call_ref_count[0] != nwant) {
		good = 0;
	}
	for (i = 0; good && i < nwant; i++) {
		good &= model.call_refs[0][i].slot == want[i].slot;
		good &= model.call_refs[0][i].tag == want[i].tag;
	}
	ane_m2_sections_free(&secs);
	free(anec);
	printf("  [%s] %s: blend-pipeline ref table (%zu refs)\n",
	       good ? "ok" : "FAIL", label,
	       (unsigned long)model.call_ref_count[0]);
	return good;
}

/* The same srcB slot read by two tasks ranks once. select-runtime with
 * task 4's srcB record (file offset 0x14f0) moved from slot 3 to slot 4,
 * which task 3 already reads through srcB: the input channels must stay
 * slot5 -> ch5, slot4 -> ch6, slot6 -> ch7, the fixture's own table. */
static int check_blend_srcb_shared(const char *anec_path,
				   const struct want_ref *want, unsigned nwant)
{
	char tmp[] = "/tmp/ane-selfcheck-srcb-XXXXXX";
	uint8_t *anec;
	uint32_t h;
	long size;
	int fd;
	int good;

	anec = read_all(anec_path, &size);
	if (!anec || size < 0x14f4) {
		free(anec);
		return 0;
	}
	memcpy(&h, anec + 0x14f0, sizeof(h));
	if (((h >> 23) & 0x3f) != 3 || (h & 0x7fff) * 4 != 0x1128) {
		printf("  [FAIL] select-runtime: task 4 srcB record moved\n");
		free(anec);
		return 0;
	}
	h = (h & ~(0x3fu << 23)) | (4u << 23);
	memcpy(anec + 0x14f0, &h, sizeof(h));
	fd = mkstemp(tmp);
	good = fd >= 0 && write(fd, anec, (size_t)size) == size;
	if (fd >= 0) {
		close(fd);
	}
	free(anec);
	good = good && check_island_blend(tmp, "select-runtime, srcB slot 4 "
					  "read by two tasks", want, nwant);
	unlink(tmp);
	return good;
}

static int check_optional_island_blend(const char *dir, const char *op,
		const struct want_ref *want, unsigned nwant,
		unsigned *skipped)
{
	const char *dirs[3];
	char path[4096];
	unsigned i;
	int n;

	/* Search the requested fixture dir first, then the env override,
	 * then the lab default; skip only when the file is absent
	 * everywhere, and record the skip so a green summary stays
	 * distinguishable from a fully verified one. */
	dirs[0] = dir;
	dirs[1] = getenv("ANE_ISLAND_FIXTURES_DIR");
	dirs[2] = "/var/tmp/islands-fixtures";
	for (i = 0; i < 3; i++) {
		if (!dirs[i] || !*dirs[i])
			continue;
		n = snprintf(path, sizeof(path), "%s/%s.anec", dirs[i], op);
		if (n < 0 || (size_t)n >= sizeof(path)) {
			fprintf(stderr, "island fixture path is too long: %s\n",
				op);
			return 0;
		}
		if (access(path, R_OK) != 0)
			continue;
		return check_island_blend(path, op, want, nwant);
	}
	printf("  [skip] optional island fixture %s unavailable in arg dir, "
	       "ANE_ISLAND_FIXTURES_DIR and /var/tmp/islands-fixtures\n", op);
	(*skipped)++;
	return 1;
}

/* MobileNet H14 ring (optional fixture <dir>/ring-mobilenet.anec; like
 * island-b-select-constfill it stays out of git at 8.2 MiB. Local copy:
 * ~/scratch/w73/ring-after.anec, sha256 24e8f8d9670dbb49...a066). Pins
 * the #385 region rule on the real package: ch5 input 311,296 B (19
 * tiles, the header's value), ch4 output 458,752 B (28 tiles, the
 * header's value), scratch entry 161 << 14 + the 16 KiB guard =
 * 2,654,208 B.
 *
 * The io sizes stay at the header's tiles on purpose. The proposed
 * alternative -- raise an io region to
 * ceil(C * align_up(plane_stride, 512) / 16384) -- is falsified by the
 * in-repo device-proven fixtures: the add task writes Common channels
 * 512 with plane stride 64 and its hardware-proven LOAD carries 2-tile
 * (32 KiB) allocations, i.e. plain C * plane_stride with no 512-byte
 * plane padding; align-512 would demand 16 tiles there and fault. Every
 * measured stride that already is a multiple of 512 (p01-p03 controls)
 * is unchanged by either rule. Without align-512 the physical demand
 * never exceeds the header on any measured program, and the ring's
 * 524,288 B firmware write is covered by the #385 scratch BO
 * (2,637,824 B), which is the change that closed the ring NO-PTE storm.
 * A device row that shows an io region itself short changes this pin
 * with that evidence, not with an uncorroborated alignment rule. */
static int check_ring_region_sizes(const char *dir, const char *op,
				   unsigned *skipped)
{
	const char *dirs[3];
	char path[4096];
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	unsigned i;
	int n;
	int good = 1;

	/* Same search order as check_optional_island_blend. */
	dirs[0] = dir;
	dirs[1] = getenv("ANE_ISLAND_FIXTURES_DIR");
	dirs[2] = "/var/tmp/islands-fixtures";
	for (i = 0; i < 3; i++) {
		if (!dirs[i] || !*dirs[i])
			continue;
		n = snprintf(path, sizeof(path), "%s/%s.anec", dirs[i], op);
		if (n < 0 || (size_t)n >= sizeof(path))
			continue;
		if (access(path, R_OK) == 0)
			break;
	}
	if (i == 3) {
		printf("  [skip] optional fixture %s.anec unavailable in arg "
		       "dir, ANE_ISLAND_FIXTURES_DIR and "
		       "/var/tmp/islands-fixtures\n", op);
		(*skipped)++;
		return 1;
	}
	anec = read_all(path, &size);
	if (!anec) {
		return 0;
	}
	if (ane_m2_program_build(anec, (uint64_t)size, &model, &secs)) {
		printf("  [FAIL] %s: ane_m2_program_build refused\n", op);
		free(anec);
		return 0;
	}
	ane_m2_sections_free(&secs);
	good &= model.io_count == 3;
	if (model.io_count == 3) {
		good &= model.io[0].buffer_id == 5 && model.io[0].dir == 0 &&
			model.io[0].size == 311296ull;
		good &= model.io[1].buffer_id == 4 && model.io[1].dir == 1 &&
			model.io[1].size == 458752ull;
		good &= model.io[2].buffer_id == ANE_M2_SCRATCH_BUFID &&
			model.io[2].dir == 2 &&
			model.io[2].size == 2654208ull;
	}
	printf("  [%s] %s: ring io sizes (input %llu B, output %llu B, "
	       "scratch %llu B)\n", good ? "ok" : "FAIL", op,
	       model.io_count > 0 ? (unsigned long long)model.io[0].size :
				    0ull,
	       model.io_count > 1 ? (unsigned long long)model.io[1].size :
				    0ull,
	       model.io_count > 2 ? (unsigned long long)model.io[2].size :
				    0ull);
	free(anec);
	return good;
}

/* Multi-srcA non-identity slots (H14 broadcast binary ops use TD_SRC_A on
 * slots {4, 6} and TD_DST on slot 5): ascending srcA rank must bind
 * slot 4 -> ch5 (input 0) and slot 6 -> ch6 (input 1), never slot 4 -> ch4
 * (the output channel). Mutate the `add` fixture's slot-6 TD_SRC_B record
 * (0x1128) to TD_SRC_A (0x1110) so both inputs arrive through TD_SRC_A. */
static int check_multi_srca_rank(const char *dir)
{
	const char *anec_path = fixture(dir, "add", "program-0.anec");
	static const struct want_ref want[] = {
		{ 4, 5 }, { 5, 4 }, { 6, 6 },
	};
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	uint64_t tsk_size;
	uint32_t words;
	uint32_t idx;
	int flipped = 0;
	int err;
	int good = 1;
	unsigned i;

	anec = read_all(anec_path, &size);
	if (!anec || size < 0x1020) {
		free(anec);
		return 0;
	}
	memcpy(&tsk_size, anec + 0x10, sizeof(tsk_size));
	if (0x1000 + tsk_size > (uint64_t)size || tsk_size < 0x40) {
		free(anec);
		return 0;
	}
	/* Skip leading 16-byte zero frame; walk records in task 0. */
	{
		uint8_t *tp = anec + 0x1000 + 16;
		uint32_t w0;
		uint32_t w7;

		memcpy(&w0, tp, sizeof(w0));
		memcpy(&w7, tp + 28, sizeof(w7));
		words = (w0 >> 16) & 0x7ffu;
		idx = ((w7 & 3u) == 3u) ? 9u : 8u;
		while (idx < words) {
			uint32_t h;
			uint32_t rec_count;

			memcpy(&h, tp + idx * 4, sizeof(h));
			if (h & 0x80000000u) {
				rec_count = 1u + (uint32_t)__builtin_popcount(
						 (h >> 15) & 0xffffu);
			} else {
				rec_count = ((h >> 15) & 0x3fu) + 1u;
			}
			if (!(h & 0x80000000u) && (h & 0x20000000u) &&
			    ((h >> 23) & 0x3fu) == 6u &&
			    (h & 0x7fffu) * 4u == 0x1128u) {
				h = (h & ~0x7fffu) | (0x1110u / 4u);
				memcpy(tp + idx * 4, &h, sizeof(h));
				flipped++;
			}
			idx += 1u + rec_count;
		}
	}
	if (flipped != 1) {
		printf("  [FAIL] multi-srcA broadcast rank: expected 1 slot-6 "
		       "srcB record in add fixture, flipped %d\n", flipped);
		free(anec);
		return 0;
	}
	err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	if (err != 0) {
		printf("  [FAIL] multi-srcA broadcast rank: build failed "
		       "(%d)\n", err);
		free(anec);
		return 0;
	}
	good &= model.calls == 1;
	good &= model.scratch_io_index == UINT32_MAX;
	good &= model.call_ref_count[0] == sizeof(want) / sizeof(want[0]);
	for (i = 0; good && i < sizeof(want) / sizeof(want[0]); i++) {
		good &= model.call_refs[0][i].slot == want[i].slot;
		good &= model.call_refs[0][i].tag == want[i].tag;
	}
	ane_m2_sections_free(&secs);
	free(anec);
	printf("  [%s] multi-srcA broadcast rank: slots {4,6} -> ch {5,6} "
	       "(%zu refs)\n", good ? "ok" : "FAIL",
	       (unsigned long)model.call_ref_count[0]);
	return good;
}

/* A build that fails after allocating a section must free it and leave
 * secs empty ("fills nothing", ane_m2.h): the task frame check runs after
 * the descriptor section exists, so a nonzero frame byte reaches it. */
static int check_build_error_fills_nothing(const char *dir)
{
	const char *anec_path = fixture(dir, "add", "program-0.anec");
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint8_t *anec;
	long size;
	int err;
	int good = 1;
	unsigned i;

	anec = read_all(anec_path, &size);
	if (!anec) {
		return 0;
	}
	anec[0x1000] = 0xff; /* first byte of the task frame, past the header */
	err = ane_m2_program_build(anec, (uint64_t)size, &model, &secs);
	good &= err != 0;
	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		good &= secs.sec[i].data == NULL && secs.sec[i].size == 0;
	}
	ane_m2_sections_free(&secs);
	free(anec);
	printf("  [%s] add: a build refused after a section alloc leaves "
	       "secs empty (build %d)\n", good ? "ok" : "FAIL", err);
	return good;
}

int main(int argc, char **argv)
{
	static const char *const ops[] = {
		"add", "mul", "relu", "add-scalar", "mul-scalar",
		"real-div-scalar", "clip-low", "clip-high", "matvec",
		/* rms-c2048-gamma fits global-unique slots under the legacy
		 * rule (slot<=1 -> tag 2 regardless of base register); it
		 * builds to the same bytes the fixture holds. The legacy
		 * rule silently rewrites t7's input ch6 read (base 0x1128)
		 * to kernel-base, which is semantically wrong but produces
		 * a global-table-consistent section. The fixture files are
		 * the lab's record of that legacy output; an island test
		 * that exercises the rms ANEC under the BASE rule would
		 * refuse it (cross-task conflict). */
		"rms-c2048-gamma",
	};
	static const char *const scratch_islands[] = {
		/* island-c-pv, island-a-kt, island-a-attn-p1 reuse BAR
		 * slot 3 with different tags across tasks, but every ref
		 * at that slot sits at a scratch-eligible register
		 * (TileDMA dst in the head task, KernelDMA later). The
		 * scratch merge retags the slot to bufferId 0x40 and the
		 * builder emits ONE op record. */
		"island-c-pv", "island-a-kt", "island-a-attn-p1",
	};
	static const struct want_ref select_refs[] = {
		{ 1, 2 }, { 3, 0x40 }, { 4, 6 }, { 5, 5 },
		{ 6, 7 }, { 7, 4 },
	};
	static const struct want_ref constfill_refs[] = {
		{ 1, 2 }, { 3, 0x40 }, { 4, 5 }, { 5, 6 }, { 6, 4 },
	};
	/* Output first: the build must still emit inputs, then the output. */
	static const struct ane_m2_port_spec matvec_ports[] = {
		{ "y", 1, 4, 4, 0x4000 }, { "x", 0, 5, 5, 0x4000 },
	};
	/* x moved off slot 5: the stream's slot-5 reads have no buffer. */
	static const struct ane_m2_port_spec matvec_unbound[] = {
		{ "y", 1, 4, 4, 0x4000 }, { "x", 0, 5, 6, 0x4000 },
	};
	const char *dir = argc > 1 ? argv[1] : "../fixtures/h14-anec";
	int ok = 1;
	unsigned skipped = 0;
	unsigned i;

	printf("HOST-ONLY self-check (no device; proves nothing about "
	       "hardware behaviour)\n");
	printf("byte identity vs the Python builder (%s):\n", dir);
	for (i = 0; i < sizeof(ops) / sizeof(ops[0]); i++) {
		ok = check_byte_identity(dir, ops[i], NULL, 0) && ok;
	}
	ok = check_byte_identity(dir, "matvec", matvec_ports,
				 sizeof(matvec_ports) / sizeof(matvec_ports[0]))
	     && ok;
	ok = check_port_many_tasks(dir, matvec_ports,
				   sizeof(matvec_ports) / sizeof(matvec_ports[0]))
	     && ok;
	ok = check_f16_add() && ok;
	ok = check_build_error_fills_nothing(dir) && ok;
	ok = check_multi_srca_rank(dir) && ok;

	printf("island scratch merge (single-record op section, slot retagged "
	       "to scratch 0x40):\n");
	for (i = 0; i < sizeof(scratch_islands) / sizeof(scratch_islands[0]);
	     i++) {
		ok = check_island_scratch(dir, scratch_islands[i]) && ok;
	}
	ok = check_declared_scratch(dir, "island-c-pv") && ok;
	ok = check_scratch_env(dir, "island-c-pv") && ok;

	printf("blend-pipeline islands (select rank: srcB desc, then srcA; "
	       "device-validated channel order):\n");
	{
		static const char *const blend_islands[] = {
			"island-b-select-runtime",
		};
		for (i = 0;
		     i < sizeof(blend_islands) / sizeof(blend_islands[0]);
		     i++) {
			const char *p = fixture(dir, blend_islands[i],
						"program-0.anec");
			ok = check_island_blend(p, blend_islands[i],
						select_refs,
						sizeof(select_refs) /
						sizeof(select_refs[0])) && ok;
		}
		ok = check_blend_srcb_shared(fixture(dir,
					"island-b-select-runtime",
					"program-0.anec"), select_refs,
					sizeof(select_refs) /
					sizeof(select_refs[0])) && ok;
		/* The constfill ANEC is 2.26 MiB and lives in the fixture
		 * root, not the repo (> 1 MiB artifacts stay out of git). */
		ok = check_optional_island_blend(
			dir, "island-b-select-constfill", constfill_refs,
			sizeof(constfill_refs) /
			sizeof(constfill_refs[0]), &skipped) && ok;
	}

	printf("ring io region sizes (descriptor-derived demand; optional "
	       "fixture):\n");
	ok = check_ring_region_sizes(dir, "ring-mobilenet", &skipped) && ok;

	printf("envelope refusals:\n");
	ok = check_refusal(dir, "add", "truncated anec refused",
			   mut_truncated) && ok;
	ok = check_refusal(dir, "add", "tampered firstTaskBytes refused",
			   mut_td_size) && ok;
	ok = check_refusal(dir, "add", "unknown header version refused",
			   mut_version) && ok;
	ok = check_refusal(dir, "add", "inputCount 4 refused",
			   mut_input_count) && ok;
	ok = check_refusal(dir, "add", "task beyond the stream refused",
			   mut_task_words) && ok;
	ok = check_refusal(dir, "real-div-scalar",
			   "nonzero 16-byte task gap refused",
			   mut_task_gap) && ok;
	ok = check_refusal(dir, "add", "BAR-ref at an unknown register refused",
			   mut_bar_reg) && ok;
	ok = check_refusal(dir, "matvec",
			   "BAR-ref at a between-bases register refused",
			   mut_bar_slot) && ok;
	ok = check_refusal(dir, "relu", "empty task stream refused",
			   mut_empty_stream) && ok;
	ok = check_port_refusal(dir, "matvec",
				"port table leaving a task-stream slot unbound "
				"refused", matvec_unbound,
				sizeof(matvec_unbound) /
				sizeof(matvec_unbound[0])) && ok;

	if (ok && skipped)
		printf("SELF-CHECK PASS (%u optional fixture check skipped: "
		       "not fully verified)\n", skipped);
	else
		printf("%s\n", ok ? "SELF-CHECK PASS" : "SELF-CHECK FAIL");
	return ok ? 0 : 1;
}
