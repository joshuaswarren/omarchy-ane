/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */

/* ane-session: one long-lived process holding ABI-2 (T6021) programs open,
 * so a decoder issues EXECs in-process instead of paying process spawn +
 * program load + BO alloc per call (the qwen_m2_decode --resident path).
 *
 * Protocol on stdin/stdout: text commands, raw surface bytes on the same
 * stream (no files). Sizes are the ports.json tile_bytes in ports.json
 * order; ane_m2_send/read index each direction by position in that same
 * order (ane_m2_program_build_ports io table: inputs, then outputs).
 *
 *   PING                          -> OK PONG
 *   LOAD <name> <anec> <ports.json>
 *                                 -> OK LOAD <name> <n_in> <n_out>
 *                                  | ERR LOAD <name> <reason>   (guard or device)
 *   LOADIDX <name> <anec> <ins> <outs>
 *                                 -> OK LOADIDX <name> <n_in> <n_out>
 *                                  | ERR LOADIDX <name> <reason>
 *       M1-family index path (__ane_init): ins/outs are comma-separated
 *       positions, the same positions ane-run's `--in I=FILE` /
 *       `--out I=FILE` take in index mode -- the N-th runtime input or
 *       output of the program (bind positions on ABI-1 nodes, m2 io
 *       positions on ABI-2; both are what __ane_send/__ane_read take).
 *       h13-source-qualified packs expose their runtime input at
 *       position 0, output at 0. The CALL payload is the inputs in
 *       <ins> order, each
 *       __ane_src_size bytes; the reply carries the outputs in <outs>
 *       order, each __ane_dst_size bytes. The bo-cap projection guard
 *       does not apply to LOADIDX (no host-side section build on this
 *       path); the max-progs guard still does.
 *   FREE <name>                   -> OK FREE <name> | ERR FREE <name> <reason>
 *   CALL <name> + <in_total> raw bytes
 *                                 -> OK CALL <name> <exec_us> + <out_total> raw bytes
 *                                  | ERR CALL <name> <reason>
 *   STATE <name> <in_idx> <out_idx> <run_bytes> <n_runs> + n_runs raw u64 (LE) offsets
 *                                 -> OK STATE <name> | ERR STATE <name> <reason>
 *       Makes input <in_idx> of <name> a state that stays in the session: after
 *       every CALL the <run_bytes> bytes at each offset of output <out_idx> are
 *       copied into the state (zero everywhere else), and the next CALL sends
 *       the state as that input. Both ports are then left out of the CALL
 *       payload and the reply. The state belongs to the NAME, never to the
 *       cached program, so names that share one cached program stay isolated.
 *       Indices are positions among the inputs and among the outputs.
 *   LINK <cons> <in_pos> <src> <dir> <pos>
 *                                 -> OK LINK <cons> <in_pos> | ERR LINK <cons> <reason>
 *       Device-carries an edge: the consumer's CALL leaves input <in_pos> off
 *       the wire and skips its send, and its exec binds the BO handle of the
 *       src port instead of the consumer's own -- exec reads what the src port
 *       last held, with no host copy on the edge. dir "out" carries src's
 *       output <pos> (which then leaves the reply too, never read back); dir
 *       "in" shares src's input <pos> (the src CALL still sends it once and
 *       every linked consumer reads the bytes). Positions are dir-positions,
 *       the ones send/read take. Sizes must match. A dir "out" link gives the
 *       src's position a private BO its exec borrows as the output: names
 *       sharing one cached program exec one ctx, so the ctx's own output BO
 *       would be overwritten by the next sibling's exec before the consumer
 *       ran. Every program opens on the session's shared accel fd, so the
 *       borrowed handle resolves in
 *       the one GEM namespace all programs share -- this works on the M1
 *       channel path (ABI-1) and the m2 port path (ABI-2); a v3 program
 *       refuses. The borrow is per name and applied per CALL, so
 *       names sharing one cached program keep independent edge tables. CALL
 *       order is the caller's -- the producer's exec must run first so the
 *       borrowed input holds fresh bytes. The borrowed BO lives with the src
 *       still loaded.
 *   CHAIN <n1> <n2> ... <nk> + every name's wire input bytes, concatenated in name order
 *                                 -> OK CHAIN <exec_us total> <out_bytes> + every
 *                                    name's wire output bytes, concatenated
 *                                  | ERR CHAIN <reason>
 *       One round-trip runs every named program's CALL in the given order.
 *       Linked inputs of an earlier name's producer still resolve per call, so
 *       a producer must sit before its consumers in the name list. A name that
 *       is not loaded, or a chain longer than ANE_SESSION_MAX_PROGS names,
 *       refuses the chain before any device work (the payload length is
 *       unknowable then, so the session dies like a bad CALL).
 *   CHAINR <n1> <n2> ... <nk>     -> OK CHAINR <exec_us total> <out_bytes> + every
 *                                    name's wire output bytes, concatenated
 *                                  | ERR CHAINR not-armed
 *       CHAIN with no input payload: re-executes the armed CHAIN's name
 *       list, reusing the wire-input bytes that CHAIN left in the BO maps
 *       (wire-input ports are never written by any exec, so the re-run is
 *       bit-identical). Only valid right after a zero-copy CHAIN of the
 *       same name list; anything else answers ERR CHAINR not-armed and
 *       leaves the session alive.
 *   PLAN <file>                   -> OK PLAN <file> <links> | ERR PLAN <what> <reason>
 *       Reads an ANCP chain-plan image (tools/ane_chain_plan.py -o) and
 *       records every edge the plan binds as a LINK borrow: each
 *       produced non-emitted slot links its consumers to the producer's
 *       output (dir "out"), and each host-supplied or emitted slot
 *       links its second and later consumers to the first consumer's
 *       input (dir "in"). Programs must already be LOADed under the
 *       image's names; CALL order stays the caller's (plan order).
 *   RESET [<name>]                -> OK RESET   (zero the states of one or all names)
 *   LOCK | UNLOCK                 -> OK LOCK | OK UNLOCK   (flock the lock file; no flock when
 *       ANE_LOCK_HELD_FD names an inherited fd that is open on that same file: the idle guard
 *       already holds the lock on it, and a second flock through our own fd would wait on it
 *       forever)
 *   QUIT                          -> OK QUIT, exit 0 (1 if a CALL failed)
 *
 * Guards refuse a LOAD BEFORE any device open:
 *   - session program count against --max-progs (default 250, the driver's
 *     ANE_T6021_MAX_PROGRAMS; the driver dedups byte-identical LOADs across
 *     the boot, so this bounds this session's contribution),
 *   - the BO projection: page-aligned (size + guard) of every section and
 *     io BO of the live set, against --bo-cap-mb or
 *     /sys/module/ane_t6021/parameters/bo_total_{bytes,max_mb} when present.
 * A refused LOAD marks the session failed (exit 1) like a failed CALL.
 */

/* ane_cpu_affinity.h (via ane-run.c) uses sched_setaffinity and CPU_*: GNU
 * extensions the gnu99 default hides unless _GNU_SOURCE precedes every
 * libc header. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#ifndef F_SETPIPE_SZ
#define F_SETPIPE_SZ 1031
#endif

/* Reuse ane-run's strict port-table reader and io helpers verbatim;
 * its main() is renamed so the session can define its own. */
#define main ane_run_main
#include "ane-run.c"
#undef main

/* The PLAN command reads ANCP chain-plan images (see
 * tools/ane_chain_plan.py and ane_chain_plan.h). */
#include "ane_chain_plan.h"
#include "ane_content_key.h"

#define ANE_SESSION_MAX_PROGS 250
#define ANE_SESSION_NAME_BUCKETS 512u
#define ANE_SESSION_NAME_MASK (ANE_SESSION_NAME_BUCKETS - 1u)
#define ANE_SESSION_MAX_LINKS 64
#define ANE_SESSION_SYSFS "/sys/module/ane_t6021/parameters"
/* Same default and env override as libane's ane_m2_guard(), so the
 * projection matches what bo_alloc will actually request. */
#define ANE_SESSION_GUARD_DEFAULT 0x4000ull

/* One resident state pair of a name: the logical bytes of output out_idx
 * (the runs) become input in_idx of the next CALL, zero elsewhere. */
struct session_priv_out {
	uint32_t pos;
	uint32_t handle;
};

struct session_state {
	uint32_t in_idx;
	uint32_t out_idx;
	uint64_t tile_bytes;
	uint64_t run_bytes;
	uint64_t nruns;
	uint64_t *offs;
	uint8_t *buf;		/* tile_bytes, zero outside the runs */
};

struct session_prog {
	char *name;
	struct session_key *key;	/* shared, owned by the key cache */
	uint64_t in_total;
	uint64_t out_total;
	struct session_state *st;	/* per NAME, never shared through the key */
	uint32_t nst;
	uint32_t *link_in;	/* input dir-positions fed device-side */
	uint32_t *link_handle;	/* the borrowed BO handle per link_in */
	uint64_t *link_in_tile;
	uint32_t nlink_in;
	uint32_t *link_out;	/* output dir-positions carried to a consumer */
	uint64_t *link_out_tile;
	uint32_t nlink_out;
	/* Private producer BO per linked-out position: sibling names on
	 * one cached key exec the same ctx and overwrite the shared
	 * output BO before the consumer runs, so a linked output must
	 * leave it. */
	struct session_priv_out *priv_out;
	uint32_t npriv_out;
	/* Per-name wire buffers, grown to fit and kept for the name's life:
	 * the buffered wire fallback needs one in_ and one out_wire buffer
	 * per call. Caching them removes a malloc+free per CALL from the hot
	 * path (the M1 decode loop runs CALL per layer with resident states
	 * on). */
	uint8_t *wire_in;
	uint64_t wire_in_cap;
	uint8_t *wire_out;
	uint64_t wire_out_cap;
};

/* One loaded program per DISTINCT (anec bytes, ports bytes) pair. A
 * LOAD whose key is already here returns the existing program with no
 * device work, so configure passes that FREE and re-LOAD the same
 * table cost nothing (measured 2026-10-09: each pass's duplicate
 * sections needed a fresh 223 MiB dma32 hole and the second pass had
 * none left). FREE drops the name binding only; the key dies at QUIT. */
struct session_key {
	char *key;
	struct ane_nn *nn;
	struct port_read pr;
	uint32_t n_in;
	uint32_t n_out;
	uint64_t demand;	/* page-aligned BO bytes this program holds */
	int idx_mode;		/* 1: __ane_init path; buffer_id = bind position */
};

struct session {
	struct session_prog progs[ANE_SESSION_MAX_PROGS];
	/* Open addressing: zero is empty, otherwise the program slot + 1. */
	uint16_t name_slots[ANE_SESSION_NAME_BUCKETS];
	uint32_t nprogs;
	struct session_key keys[ANE_SESSION_MAX_PROGS];
	uint32_t nkeys;
	uint64_t demand;
	uint64_t bo_cap;  /* bytes; 0 = no cap known */
	uint64_t bo_used; /* driver-wide counter, 0 when unreadable */
	uint32_t max_progs;
	int dev;
	int dev_fd;  /* shared accel node fd: every program opens on it so
			* BO handles share one GEM namespace -- the
			* precondition for LINK borrows. -1 until the first
			* load opens it, or always -1 on a run with no
			* device. */
	int no_list_exec; /* 1 after EXEC_LIST answered ENOTTY (old driver)
			   * or ANE_SESSION_CHAIN_SERIAL asked for serial */
	int failed;
	int lock_fd;
	int lock_held; /* 1 once ANE_LOCK_HELD_FD proved the caller holds the lock file */
	char *chain_names; /* arming CHAIN's raw name list for CHAINR, or NULL */
	uint64_t chain_in_total; /* its in_wire total when armed */
	int chain_armed; /* 1 once a zero-copy CHAIN left inputs in the BOs */
	const char *lock_path;
	/* Grow-only CHAIN staging buffers: the steady-state CHAIN command
	 * allocates nothing here (same cache_buf discipline as the
	 * per-name CALL wire buffers). */
	uint8_t *chain_in, *chain_out;
	uint64_t chain_in_cap, chain_out_cap;
};

/* Position of port k among the ports of its direction: the send/read
 * index and the io-table position of that direction. */
static uint32_t port_dir_index(const struct port_read *pr, uint32_t k,
			       uint32_t dir)
{
	uint32_t i, pos = 0;

	for (i = 0; i < k; i++) {
		pos += pr->ports[i].dir == dir;
	}
	return pos;
}

static uint64_t session_guard(void)
{
	const char *e = getenv("ANE_M2_GUARD");

	return e ? strtoull(e, NULL, 0) : ANE_SESSION_GUARD_DEFAULT;
}

static uint64_t page_align(uint64_t v)
{
	return (v + 0x3fffull) & ~0x3fffull;
}

static int sysfs_u64(const char *name, uint64_t *out)
{
	FILE *fp;
	unsigned long long v = 0;
	char path[256];

	snprintf(path, sizeof(path), ANE_SESSION_SYSFS "/%s", name);
	fp = fopen(path, "r");
	if (!fp) {
		return -1;
	}
	if (fscanf(fp, "%llu", &v) != 1) {
		fclose(fp);
		return -1;
	}
	fclose(fp);
	*out = (uint64_t)v;
	return 0;
}

static int read_file_all(const char *path, void **out, uint64_t *out_size)
{
	FILE *fp = fopen(path, "rb");
	long end;
	void *buf;

	if (!fp) {
		fprintf(stderr, "ane-session: failed to open %s\n", path);
		return -1;
	}
	if (fseek(fp, 0, SEEK_END) || (end = ftell(fp)) < 0 ||
	    fseek(fp, 0, SEEK_SET)) {
		fclose(fp);
		return -1;
	}
	buf = malloc((uint64_t)end);
	if (!buf) {
		fclose(fp);
		return -1;
	}
	if (fread(buf, 1, (size_t)end, fp) != (size_t)end) {
		fprintf(stderr, "ane-session: short read on %s\n", path);
		free(buf);
		fclose(fp);
		return -1;
	}
	fclose(fp);
	*out = buf;
	*out_size = (uint64_t)end;
	return 0;
}

/* Exact section + io BO demand of one program: six section BOs plus one
 * BO per io record, each page-aligned with the libane guard behind it,
 * exactly what bo_alloc charges to bo_total_bytes. Host-side: builds the
 * sections without a device and frees them again. */
static int program_demand(const char *anec, const struct port_read *pr,
			  uint64_t *out)
{
	void *buf;
	uint64_t size;
	struct ane_m2_model model;
	struct ane_m2_sections secs;
	uint64_t total = 0;
	uint32_t i;
	int err;

	if (read_file_all(anec, &buf, &size)) {
		return -1;
	}
	err = ane_m2_program_build_ports(buf, size, pr->ports, pr->count,
					 &model, &secs);
	free(buf);
	if (err) {
		fprintf(stderr, "ane-session: %s: ane_m2_program_build_ports "
				"failed (%d)\n",
			anec, err);
		return -1;
	}
	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		total += page_align(secs.sec[i].size + session_guard());
	}
	for (i = 0; i < model.io_count; i++) {
		total += page_align(model.io[i].size + session_guard());
	}
	ane_m2_sections_free(&secs);
	*out = total;
	return 0;
}

_Static_assert((ANE_SESSION_NAME_BUCKETS & ANE_SESSION_NAME_MASK) == 0 &&
	       ANE_SESSION_MAX_PROGS <= ANE_SESSION_NAME_BUCKETS / 2,
	       "session name index needs power-of-two buckets and <= 50% load");

static uint32_t session_name_home(const char *name)
{
	const unsigned char *c = (const unsigned char *)name;
	uint32_t h = 2166136261u;

	for (; *c; c++) {
		h = (h ^ *c) * 16777619u;
	}
	return (h ^ (h >> 16)) & ANE_SESSION_NAME_MASK;
}

/* Return either the name's bucket or the first empty bucket in its probe
 * sequence. At most ANE_SESSION_MAX_PROGS buckets can be occupied. */
static uint32_t session_name_bucket(const struct session *s, const char *name)
{
	uint32_t i = session_name_home(name);

	for (; s->name_slots[i]; i = (i + 1) & ANE_SESSION_NAME_MASK) {
		if (!strcmp(s->progs[s->name_slots[i] - 1u].name, name))
			break;
	}
	return i;
}

static struct session_prog *session_prog_find(struct session *s,
					      const char *name)
{
	uint16_t slot;

	/* A one-program daemon normally uses slot zero. No need to hash
	 * every CALL in that case; the index also handles sparse slots. */
	if (s->nprogs == 1 && s->progs[0].name)
		return strcmp(s->progs[0].name, name) ? NULL : &s->progs[0];
	slot = s->name_slots[session_name_bucket(s, name)];
	return slot ? &s->progs[slot - 1u] : NULL;
}

static void session_name_remove(struct session *s, const char *name)
{
	uint32_t hole = session_name_bucket(s, name);
	uint32_t i = (hole + 1) & ANE_SESSION_NAME_MASK;

	/* Shift entries whose probe path crosses the hole. This restores
	 * first-empty termination without accumulating tombstones across
	 * FREE/re-LOAD cycles, including when the cluster wraps at the end. */
	for (; s->name_slots[i]; i = (i + 1) & ANE_SESSION_NAME_MASK) {
		uint32_t home = session_name_home(s->progs[s->name_slots[i] - 1u].name);

		if (((hole - home) & ANE_SESSION_NAME_MASK) <
		    ((i - home) & ANE_SESSION_NAME_MASK)) {
			s->name_slots[hole] = s->name_slots[i];
			hole = i;
		}
	}
	s->name_slots[hole] = 0;
}

/* Both load commands publish the same binding only after the key has been
 * loaded and the name's port totals are ready. The caller checked uniqueness
 * and capacity before loading. The index never owns program names or keys. */
static int session_prog_bind(struct session *s, struct session_key *k,
			     const char *name)
{
	struct session_prog *p;
	uint32_t i, slot;
	char *copy = strdup(name);

	if (!copy)
		return -1;
	for (slot = 0; s->progs[slot].name; slot++) {
		/* Capacity was checked by the load command. */
	}
	p = &s->progs[slot];
	p->name = copy;
	p->key = k;
	for (i = 0; i < k->pr.count; i++) {
		if (k->pr.ports[i].dir == 0)
			p->in_total += k->pr.ports[i].tile_bytes;
		else if (k->pr.ports[i].dir == 1)
			p->out_total += k->pr.ports[i].tile_bytes;
	}
	s->name_slots[session_name_bucket(s, name)] = (uint16_t)(slot + 1u);
	s->nprogs++;
	return 0;
}

/* XXH64 over a file's bytes: LOAD cache-key material. Read in pieces and never
 * mapped: a mapped file that another process cuts short while it is hashed
 * kills this one with SIGBUS, and a file rewritten in place is what a content
 * key is for. The loader opens the file again and does not compare it with the
 * bytes hashed here, so replace a file by rename, not in place. Every LOAD pays
 * this, a cache hit included. */
static int file_key(const char *path, uint64_t *out)
{
	static uint8_t buf[64 * 1024]; /* whole 32-byte blocks */
	struct ane_xxh64 state;
	size_t have, taken;
	ssize_t got;
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd < 0) {
		fprintf(stderr, "ane-session: failed to open %s\n", path);
		return -1;
	}
	ane_xxh64_init(&state);
	do {
		have = 0;
		do {
			got = read(fd, buf + have, sizeof(buf) - have);
			if (got > 0) {
				have += (size_t)got;
			}
		} while (have < sizeof(buf) &&
			 (got > 0 || (got < 0 && errno == EINTR)));
		taken = ane_xxh64_blocks(&state, buf, have);
	} while (got > 0);
	close(fd);
	if (got < 0) {
		fprintf(stderr, "ane-session: failed to read %s\n", path);
		return -1;
	}
	*out = ane_xxh64_end(&state, buf + taken, have - taken);
	return 0;
}

static struct session_key *session_key_find(struct session *s,
					    const char *key)
{
	uint32_t i;

	for (i = 0; i < s->nkeys; i++) {
		if (!strcmp(s->keys[i].key, key))
			return &s->keys[i];
	}
	return NULL;
}

static int prog_has_active_borrowers(const struct session *s,
				     const struct session_prog *p)
{
	uint32_t i, j, k;

	if (!p->npriv_out) {
		return 0;
	}
	for (i = 0; i < ANE_SESSION_MAX_PROGS; i++) {
		const struct session_prog *q = &s->progs[i];

		if (!q->name || q == p) {
			continue;
		}
		for (j = 0; j < q->nlink_in; j++) {
			for (k = 0; k < p->npriv_out; k++) {
				if (q->link_handle[j] == p->priv_out[k].handle) {
					return 1;
				}
			}
		}
	}
	return 0;
}

static void session_prog_free(struct session *s, struct session_prog *p)
{
	/* The key cache owns the program: FREE drops the name binding
	 * only, so a configure pass that FREEs and re-LOADs the same
	 * table does no device work at all. */
	uint32_t i;

	/* The freed prog's BOs go away: a later CHAINR must not feed
	 * them as if the arming CHAIN's inputs were still resident. */
	s->chain_armed = 0;

	for (i = 0; i < p->nst; i++) {
		free(p->st[i].offs);
		free(p->st[i].buf);
	}
	free(p->st);
	free(p->link_in);
	free(p->link_handle);
	free(p->link_in_tile);
	free(p->link_out);
	free(p->link_out_tile);
	for (i = 0; i < p->npriv_out; i++) {
		ane_bo_destroy(p->key->nn, p->priv_out[i].handle);
	}
	free(p->priv_out);
	free(p->wire_in);
	free(p->wire_out);
	session_name_remove(s, p->name);
	free(p->name);
	s->nprogs--;
	memset(p, 0, sizeof(*p));
}

static void replyf(const char *fmt, ...)
{
	va_list ap;

	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	fflush(stdout);
}

/* Like replyf but leaves stdout unflushed. The CALL/CHAIN success reply
 * writes its header and its payload into the same stdio buffer and
 * flushes once, so a reply that fits the buffer crosses the pipe in one
 * write() instead of two (header flush, then payload flush). The bytes
 * and their order on the wire are unchanged. */
static void replyf_hold(const char *fmt, ...)
{
	va_list ap;

	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
}

/* Grow-only buffer cache: buf/cap hold a reusable allocation of at
 * least need bytes. Returns 0 with buf set, -1 on allocation failure
 * (the caller answers ERR no-mem). Never shrinks, so the steady-state
 * hot path never allocates. */
static int cache_buf(uint8_t **buf, uint64_t *cap, uint64_t need)
{
	uint8_t *nb;

	if (*cap >= need && *buf) {
		return 0;
	}
	nb = realloc(*buf, (size_t)(need ? need : 1));
	if (!nb) {
		return -1;
	}
	*buf = nb;
	*cap = need;
	return 0;
}

/* Read exactly n bytes from stdin. 0 ok, -1 short (protocol death). */
static int read_stream(void *buf, uint64_t n)
{
	return n && fread(buf, 1, (size_t)n, stdin) != (size_t)n ? -1 : 0;
}

/* Shared accel node fd: every program inits on it so their BO handles
 * share one drm_file's GEM namespace -- the precondition for LINK
 * borrows (in a second open file the same handle number only aliases a
 * local BO, which is why cross-program links read zeros before this).
 * Opened lazily on the first real load; -1 on open failure and the
 * loads fall back to per-program fds (unlinked sessions unchanged). */
static int session_dev_fd(struct session *s)
{
	struct ane_dev_info info;

	if (s->dev_fd >= 0) {
		return s->dev_fd;
	}
	if (ane_device_info(s->dev, &info) < 0) {
		return -1;
	}
	s->dev_fd = info.fd;
	return s->dev_fd;
}

static struct ane_nn *session_init_shared(struct session *s,
					  const char *anec,
					  const struct port_read *pr)
{
	int fd = session_dev_fd(s);

	if (fd >= 0) {
		return ane_m2_init_ports_on(anec, pr->ports, pr->count, fd);
	}
	return ane_m2_init_ports(anec, pr->ports, pr->count, s->dev);
}

static struct ane_nn *session_init_shared_idx(struct session *s,
					      const char *anec)
{
	int fd = session_dev_fd(s);

	if (fd >= 0) {
		return __ane_init_on(anec, fd);
	}
	return __ane_init(anec, s->dev);
}

/* Opt in with ANE_SESSION_RESIDENT=1: keep every index-mode program's
 * buffers in each other's DART set (libane ane_resident_link). The in-tree
 * M1 driver drops from the DART every buffer a job does not name, so a
 * session that alternates between programs remaps the whole buffer set on
 * every call; naming the peers' buffers removes that. Replies are bit for
 * bit the same (one sha256 over 8 interleaved runs on a 13-inch M1), but
 * the pipe cost of a CALL swamps the saving at these payloads, so it stays
 * off until a decoder loop shows the win through the session. A pair whose
 * buffers do not fit the free tile slots (-ENOSPC) is skipped and keeps the
 * remap. */
static void session_link_resident(struct session *s, struct session_key *added)
{
	const char *e = getenv("ANE_SESSION_RESIDENT");
	uint32_t i;

	if (!e || strcmp(e, "1")) {
		return;
	}
	for (i = 0; i < s->nkeys; i++) {
		struct session_key *o = &s->keys[i];

		if (o == added || !o->idx_mode) {
			continue;
		}
		(void)ane_resident_link(added->nn, o->nn);
		(void)ane_resident_link(o->nn, added->nn);
	}
}

static int cmd_load(struct session *s, const char *name, const char *anec,
		    const char *ports_path)
{
	struct session_key *k;
	struct port_read pr;
	struct ane_nn *nn;
	uint64_t ha = 0, hp = 0;
	uint64_t demand = 0;
	uint32_t i;
	char keybuf[48];

	if (session_prog_find(s, name)) {
		replyf("ERR LOAD %s already-loaded\n", name);
		s->failed = 1;
		return -1;
	}
	memset(&pr, 0, sizeof(pr));
	if (read_port_file(ports_path, &pr)) {
		replyf("ERR LOAD %s bad-ports\n", name);
		s->failed = 1;
		return -1;
	}
	/* Guard 1: session program count, before any work. */
	if (s->nprogs >= s->max_progs) {
		replyf("ERR LOAD %s max-progs %u reached (driver program "
		       "table bound; refusing before the device)\n",
		       name, (unsigned)s->max_progs);
		free_port_read(&pr);
		s->failed = 1;
		return -1;
	}
	if (file_key(anec, &ha) || file_key(ports_path, &hp)) {
		replyf("ERR LOAD %s unreadable\n", name);
		free_port_read(&pr);
		s->failed = 1;
		return -1;
	}
	snprintf(keybuf, sizeof(keybuf), "%llx:%llx",
		 (unsigned long long)ha, (unsigned long long)hp);
	k = session_key_find(s, keybuf);
	if (k) {
		/* Cache hit: a repeated (anec, ports) pair rebinds the
		 * name with no device work -- a configure pass that
		 * FREEs and re-LOADs the same table must not allocate
		 * anything (measured 2026-10-09: every pass's duplicate
		 * sections needed a fresh 223 MiB dma32 hole and the
		 * window had none left). The port table read above is a
		 * duplicate of the cached key's: release it, or every hit
		 * leaks one table. */
		free_port_read(&pr);
	} else {
		/* New key: the cache is bounded by the same knob as the
		 * name registry -- a session never needs more distinct
		 * programs than names. */
		if (s->nkeys >= s->max_progs) {
			replyf("ERR LOAD %s key-cache-full\n", name);
			free_port_read(&pr);
			s->failed = 1;
			return -1;
		}
		/* Guard 2: exact BO projection, still host-side (this
		 * build opens no device). */
		if (program_demand(anec, &pr, &demand)) {
			replyf("ERR LOAD %s build-failed\n", name);
			free_port_read(&pr);
			s->failed = 1;
			return -1;
		}
		if (s->bo_cap &&
		    s->demand + demand + s->bo_used > s->bo_cap) {
			replyf("ERR LOAD %s bo-cap: need %llu bytes, live "
			       "%llu plus driver %llu exceeds cap %llu "
			       "(refusing before the device)\n",
			       name, (unsigned long long)demand,
			       (unsigned long long)s->demand,
			       (unsigned long long)s->bo_used,
			       (unsigned long long)s->bo_cap);
			free_port_read(&pr);
			s->failed = 1;
			return -1;
		}
		nn = session_init_shared(s, anec, &pr);
		if (!nn) {
			replyf("ERR LOAD %s device-open-failed\n", name);
			free_port_read(&pr);
			s->failed = 1;
			return -1;
		}
		k = &s->keys[s->nkeys++];
		k->key = strdup(keybuf);
		k->nn = nn;
		k->pr = pr;	/* the port table moves to the key */
		k->demand = demand;
		for (i = 0; i < pr.count; i++) {
			if (pr.ports[i].dir == 0)
				k->n_in++;
			else if (pr.ports[i].dir == 1)
				k->n_out++;
		}
		s->demand += demand;
	}
	if (session_prog_bind(s, k, name)) {
		replyf("ERR LOAD %s out of memory\n", name);
		s->failed = 1;
		return -1;
	}
	replyf("OK LOAD %s %u %u\n", name, (unsigned)k->n_in,
	       (unsigned)k->n_out);
	return 0;
}

static int parse_u64(const char *s, uint64_t *out);

/* Parse "<i>,<i>,..." into an index list; -1 on a bad field or a count
 * over ANE_M2_MAX_BINDS. The list may be empty ("-"). */
static int parse_idx_csv(char *csv, uint32_t *out, uint32_t *count)
{
	uint32_t n = 0;

	*count = 0;
	if (!csv || !*csv || !strcmp(csv, "-")) {
		return 0;
	}
	while (1) {
		char *comma = strchr(csv, ',');
		uint64_t v;

		if (comma) {
			*comma = 0;
		}
		if (parse_u64(csv, &v) || v > UINT32_MAX || n >= ANE_M2_MAX_BINDS) {
			return -1;
		}
		out[n++] = (uint32_t)v;
		if (!comma) {
			break;
		}
		csv = comma + 1;
	}
	*count = n;
	return 0;
}

/* M1-family index path: bind the anec through __ane_init and synthesize
 * the port table -- ins/outs are bind positions, each port's buffer_id
 * carries that position so CALL can pick the device channel. No
 * host-side BO projection on this path (the section build is the m2
 * builder's); the max-progs guard still bounds the live set. */
static int cmd_loadidx(struct session *s, const char *name,
		       const char *anec, char *ins_csv, char *outs_csv)
{
	struct session_key *k;
	struct port_read pr;
	struct ane_nn *nn;
	uint64_t ha = 0;
	uint32_t ins[ANE_M2_MAX_BINDS], outs[ANE_M2_MAX_BINDS];
	uint32_t n_in = 0, n_out = 0, i;
	char keybuf[2048]; /* "idx:" + 16 hex + ':' + 64 csv u32 + ':' + 64 csv u32 */


	if (session_prog_find(s, name)) {
		replyf("ERR LOADIDX %s already-loaded\n", name);
		s->failed = 1;
		return -1;
	}
	if (parse_idx_csv(ins_csv, ins, &n_in) ||
	    parse_idx_csv(outs_csv, outs, &n_out) || !n_in || !n_out) {
		replyf("ERR LOADIDX %s bad-index-list\n", name);
		s->failed = 1;
		return -1;
	}
	if (s->nprogs >= s->max_progs) {
		replyf("ERR LOADIDX %s max-progs %u reached (driver program "
		       "table bound; refusing before the device)\n",
		       name, (unsigned)s->max_progs);
		s->failed = 1;
		return -1;
	}
	if (file_key(anec, &ha)) {
		replyf("ERR LOADIDX %s unreadable\n", name);
		s->failed = 1;
		return -1;
	}
	/* Canonical key from the parsed arrays -- the csv strings are
	 * comma-zeroed by parse_idx_csv, and "5,6" must not collide
	 * with "5". */
	{
		char *kp = keybuf;
		int kl = snprintf(kp, sizeof(keybuf), "idx:%llx:",
				  (unsigned long long)ha);

		kp += kl;
		for (i = 0; i < n_in; i++) {
			kl = snprintf(kp, sizeof(keybuf) - (kp - keybuf),
				      "%s%u", i ? "," : "", (unsigned)ins[i]);
			kp += kl;
		}
		*kp++ = ':';
		for (i = 0; i < n_out; i++) {
			kl = snprintf(kp, sizeof(keybuf) - (kp - keybuf),
				      "%s%u", i ? "," : "", (unsigned)outs[i]);
			kp += kl;
		}
	}
	k = session_key_find(s, keybuf);
	if (k) {
		memset(&pr, 0, sizeof(pr));
	} else {
		if (s->nkeys >= s->max_progs) {
			replyf("ERR LOADIDX %s key-cache-full\n", name);
			s->failed = 1;
			return -1;
		}
		memset(&pr, 0, sizeof(pr));
		nn = session_init_shared_idx(s, anec);
		if (!nn) {
			replyf("ERR LOADIDX %s device-open-failed\n", name);
			s->failed = 1;
			return -1;
		}
		/* Synthesize the port table in wire order (inputs then
		 * outputs); buffer_id holds the bind position. */
		for (i = 0; i < n_in; i++) {
			struct ane_m2_port_spec ps;
			char pname[16];
			char *dup;
			uint64_t sz = __ane_src_size(nn, ins[i]);

			if (!sz) {
				replyf("ERR LOADIDX %s no-input-channel "
				       "%u\n", name, (unsigned)ins[i]);
				ane_free(nn);
				free_port_read(&pr);
				s->failed = 1;
				return -1;
			}
			snprintf(pname, sizeof(pname), "i%u", (unsigned)ins[i]);
			memset(&ps, 0, sizeof(ps));
			dup = strdup(pname);
			ps.name = dup;
			ps.dir = 0;
			ps.buffer_id = ins[i];
			ps.bar_slot = ins[i];
			ps.tile_bytes = sz;
			if (!dup || port_read_push(&pr, &ps)) {
				free(dup);
				replyf("ERR LOADIDX %s no-mem\n", name);
				ane_free(nn);
				free_port_read(&pr);
				s->failed = 1;
				return -1;
			}
		}
		for (i = 0; i < n_out; i++) {
			struct ane_m2_port_spec ps;
			char pname[16];
			char *dup;
			uint64_t sz = __ane_dst_size(nn, outs[i]);

			if (!sz) {
				replyf("ERR LOADIDX %s no-output-channel "
				       "%u\n", name, (unsigned)outs[i]);
				ane_free(nn);
				free_port_read(&pr);
				s->failed = 1;
				return -1;
			}
			snprintf(pname, sizeof(pname), "o%u", (unsigned)outs[i]);
			memset(&ps, 0, sizeof(ps));
			dup = strdup(pname);
			ps.name = dup;
			ps.dir = 1;
			ps.buffer_id = outs[i];
			ps.bar_slot = outs[i];
			ps.tile_bytes = sz;
			if (!dup || port_read_push(&pr, &ps)) {
				free(dup);
				replyf("ERR LOADIDX %s no-mem\n", name);
				ane_free(nn);
				free_port_read(&pr);
				s->failed = 1;
				return -1;
			}
		}
		k = &s->keys[s->nkeys++];
		k->key = strdup(keybuf);
		k->nn = nn;
		k->pr = pr;
		k->demand = 0;
		k->idx_mode = 1;
		k->n_in = n_in;
		k->n_out = n_out;
		session_link_resident(s, k);
	}
	if (session_prog_bind(s, k, name)) {
		replyf("ERR LOADIDX %s out of memory\n", name);
		s->failed = 1;
		return -1;
	}
	replyf("OK LOADIDX %s %u %u\n", name, (unsigned)k->n_in,
	       (unsigned)k->n_out);
	return 0;
}

/* Index into key->pr.ports of the idx-th port of a direction, or -1. */
static int port_at(const struct port_read *pr, uint32_t dir, uint32_t idx)
{
	uint32_t k, pos = 0;

	for (k = 0; k < pr->count; k++) {
		if (pr->ports[k].dir != dir) {
			continue;
		}
		if (pos == idx) {
			return (int)k;
		}
		pos++;
	}
	return -1;
}

static struct session_state *state_by_in(struct session_prog *p, uint32_t idx)
{
	uint32_t i;

	for (i = 0; i < p->nst; i++) {
		if (p->st[i].in_idx == idx) {
			return &p->st[i];
		}
	}
	return NULL;
}

static struct session_state *state_by_out(struct session_prog *p, uint32_t idx)
{
	uint32_t i;

	for (i = 0; i < p->nst; i++) {
		if (p->st[i].out_idx == idx) {
			return &p->st[i];
		}
	}
	return NULL;
}

static int link_at_in(const struct session_prog *p, uint32_t idx)
{
	uint32_t i;

	for (i = 0; i < p->nlink_in; i++) {
		if (p->link_in[i] == idx) {
			return 1;
		}
	}
	return 0;
}

static int link_at_out(const struct session_prog *p, uint32_t idx)
{
	uint32_t i;

	for (i = 0; i < p->nlink_out; i++) {
		if (p->link_out[i] == idx) {
			return 1;
		}
	}
	return 0;
}

/* The private output BO for (p, out_pos): created on first use so a
 * linked output of a shared-key program survives sibling execs. The
 * producer's call borrows it as its output and consumers read it. */
static int priv_out_get(struct session_prog *p, uint32_t pos,
			uint64_t tile_bytes, uint32_t *handle)
{
	uint32_t i;

	for (i = 0; i < p->npriv_out; i++) {
		if (p->priv_out[i].pos == pos) {
			*handle = p->priv_out[i].handle;
			return 0;
		}
	}
	{
		struct session_priv_out *np;
		uint32_t h;

		if (ane_bo_create(p->key->nn, tile_bytes, &h))
			return -1;
		np = realloc(p->priv_out,
			     (p->npriv_out + 1) * sizeof(*p->priv_out));
		if (!np) {
			ane_bo_destroy(p->key->nn, h);
			return -1;
		}
		p->priv_out = np;
		p->priv_out[p->npriv_out].pos = pos;
		p->priv_out[p->npriv_out].handle = h;
		p->npriv_out++;
		*handle = h;
	}
	return 0;
}

#define ANE_SESSION_MAX_RUNS (1ull << 22)

/* A decimal u64 and nothing else: no sign, no space, no suffix, no overflow. */
static int parse_u64(const char *s, uint64_t *out)
{
	char *end = NULL;
	unsigned long long v;

	if (!s || !*s || *s < '0' || *s > '9') {
		return -1;
	}
	errno = 0;
	v = strtoull(s, &end, 10);
	if (errno || !end || *end) {
		return -1;
	}
	*out = (uint64_t)v;
	return 0;
}

static int cmp_u64(const void *a, const void *b)
{
	uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;

	return x < y ? -1 : x > y;
}

static int cmd_state(struct session *s, const char *name, uint64_t in_idx,
		     uint64_t out_idx, uint64_t run_bytes, uint64_t nruns,
		     int fields_ok)
{
	struct session_prog *p = session_prog_find(s, name);
	struct session_state *st;
	const struct port_read *pr;
	uint64_t *offs = NULL;
	uint64_t i;
	int ki, ko;
	const char *why = NULL;

	/* The offsets follow the command: consume them first, so a refusal
	 * leaves the stream in step. A count that cannot be consumed safely
	 * is protocol death. */
	if (!nruns || nruns > ANE_SESSION_MAX_RUNS) {
		replyf("ERR STATE %s bad-run-count\n", name);
		s->failed = 1;
		return -1;
	}
	offs = malloc((size_t)nruns * sizeof(*offs));
	if (!offs || read_stream(offs, nruns * sizeof(*offs))) {
		free(offs);
		replyf("ERR STATE %s short-input\n", name);
		s->failed = 1;
		return -1;
	}
	if (!fields_ok || in_idx > UINT32_MAX || out_idx > UINT32_MAX) {
		why = "bad-field";
	} else if (s->failed) {
		why = "session-failed";
	} else if (!p) {
		why = "not-loaded";
	} else {
		pr = &p->key->pr;
		ki = port_at(pr, 0, (uint32_t)in_idx);
		ko = port_at(pr, 1, (uint32_t)out_idx);
		if (ki < 0 || ko < 0) {
			why = "no-such-port";
		} else if (pr->ports[ki].tile_bytes != pr->ports[ko].tile_bytes) {
			why = "tile-bytes-differ";
		} else if (state_by_in(p, (uint32_t)in_idx) ||
			   state_by_out(p, (uint32_t)out_idx) ||
			   link_at_in(p, (uint32_t)in_idx) ||
			   link_at_out(p, (uint32_t)out_idx)) {
			why = "already-resident";
		} else if (!run_bytes || run_bytes > pr->ports[ki].tile_bytes) {
			why = "bad-run-bytes";
		} else {
			for (i = 0; i < nruns; i++) {
				if (offs[i] > pr->ports[ki].tile_bytes ||
				    run_bytes > pr->ports[ki].tile_bytes - offs[i]) {
					why = "run-out-of-tile";
					break;
				}
			}
		}
	}
	if (why) {
		free(offs);
		replyf("ERR STATE %s %s\n", name, why);
		s->failed = 1;
		return -1;
	}
	st = realloc(p->st, (p->nst + 1) * sizeof(*st));
	if (!st) {
		free(offs);
		replyf("ERR STATE %s no-mem\n", name);
		s->failed = 1;
		return -1;
	}
	p->st = st;
	st = &p->st[p->nst];
	memset(st, 0, sizeof(*st));
	st->in_idx = (uint32_t)in_idx;
	st->out_idx = (uint32_t)out_idx;
	st->tile_bytes = pr->ports[ki].tile_bytes;
	st->run_bytes = run_bytes;
	st->nruns = nruns;
	st->offs = offs;
	/* Runs may arrive in any order; the carry zeroes the gaps between
	 * them, so keep them sorted once here. The carried bytes are the
	 * same either way: every run copies the same device tile region,
	 * so overlaps end up identical. */
	qsort(offs, nruns, sizeof(*offs), cmp_u64);
	st->buf = calloc(1, (size_t)st->tile_bytes);
	if (!st->buf) {
		free(offs);
		replyf("ERR STATE %s no-mem\n", name);
		s->failed = 1;
		return -1;
	}
	p->nst++;
	replyf("OK STATE %s\n", name);
	return 0;
}

/* Map a protocol port position (0-based within `dir`) to libane's io
 * position: LOADIDX stores the CSV channel index in
 * `pr.ports[idx].buffer_id`, while named-port LOAD keeps libane's io
 * order identical to `pr.ports`. */
static int io_pos_for_port(const struct session_key *k, uint32_t dir,
			   uint32_t pos, uint32_t *out)
{
	int idx;

	if (!k->idx_mode) {
		*out = pos;
		return 0;
	}
	idx = port_at(&k->pr, dir, pos);
	if (idx < 0) {
		return -1;
	}
	*out = k->pr.ports[idx].buffer_id;
	return 0;
}

/* Validate and record one borrow: the consumer's input <in_pos> binds
 * the BO handle of the src port (dir 0 = src's input <src_pos>, 1 =
 * its output <src_pos>) at exec time, so exec reads what the src port
 * last held -- no host copy. With dir 1 the producer's output also
 * leaves the reply wire and is never read back. The borrow is
 * recorded per name and applied per CALL, so names that share one
 * cached program keep independent edge tables. Sizes must match.
 * Returns NULL on success or a static reason string. */
static const char *link_edge(struct session_prog *cons, uint32_t in_pos,
			     struct session_prog *src, uint32_t dir,
			     uint32_t src_pos)
{
	uint32_t handle = 0;
	int ki, ks;
	int need_out = 0;
	const char *why = NULL;

	ki = port_at(&cons->key->pr, 0, in_pos);
	ks = port_at(&src->key->pr, dir, src_pos);
	if (ki < 0 || ks < 0) {
		why = "no-such-port";
	} else if (cons->key->pr.ports[ki].tile_bytes !=
		   src->key->pr.ports[ks].tile_bytes) {
		why = "tile-bytes-differ";
	} else if (state_by_in(cons, in_pos) ||
		   link_at_in(cons, in_pos)) {
		why = "in-busy";
	} else if (dir && state_by_out(src, src_pos)) {
		why = "out-busy";
	} else if (cons->nlink_in >= ANE_SESSION_MAX_LINKS) {
		why = "too-many-links";
	}
	if (!why && dir && !link_at_out(src, src_pos)) {
		need_out = 1;
		if (src->nlink_out >= ANE_SESSION_MAX_LINKS ||
		    src->npriv_out >= ANE_SESSION_MAX_LINKS) {
			why = "too-many-links";
		}
	}
	if (why) {
		return why;
	}
	/* Grow every link array before mutating counts or creating a private
	 * BO, committing each successful realloc immediately so a later OOM
	 * never leaves a freed pointer in the struct (which would double-free
	 * at teardown) or half-commits the edge. */
	{
		uint32_t *li, *lh;
		uint64_t *lt;

		li = realloc(cons->link_in,
			     (cons->nlink_in + 1) * sizeof(*cons->link_in));
		if (!li) {
			return "no-mem";
		}
		cons->link_in = li;
		lh = realloc(cons->link_handle,
			     (cons->nlink_in + 1) * sizeof(*cons->link_handle));
		if (!lh) {
			return "no-mem";
		}
		cons->link_handle = lh;
		lt = realloc(cons->link_in_tile,
			     (cons->nlink_in + 1) *
				     sizeof(*cons->link_in_tile));
		if (!lt) {
			return "no-mem";
		}
		cons->link_in_tile = lt;
	}
	if (need_out) {
		uint32_t *lo;
		uint64_t *lot;

		lo = realloc(src->link_out,
			     (src->nlink_out + 1) * sizeof(*src->link_out));
		if (!lo) {
			return "no-mem";
		}
		src->link_out = lo;
		lot = realloc(src->link_out_tile,
			      (src->nlink_out + 1) *
				      sizeof(*src->link_out_tile));
		if (!lot) {
			return "no-mem";
		}
		src->link_out_tile = lot;
	}
	if (dir) {
		/* A linked output always spills to a private BO:
		 * names sharing one key exec one ctx, and the
		 * next sibling's exec would overwrite the
		 * shared output BO before the consumer ran.
		 * The producer's call borrows this BO as its
		 * output; consumers borrow it as input. */
		if (priv_out_get(src, src_pos,
				 src->key->pr.ports[ks].tile_bytes,
				 &handle)) {
			return "link-failed";
		}
	} else {
		uint32_t io_src_pos;

		if (io_pos_for_port(src->key, dir, src_pos, &io_src_pos) ||
		    ane_io_handle(src->key->nn, dir, io_src_pos, &handle)) {
			return "link-failed";
		}
	}
	cons->link_in[cons->nlink_in] = in_pos;
	cons->link_handle[cons->nlink_in] = handle;
	cons->link_in_tile[cons->nlink_in] = cons->key->pr.ports[ki].tile_bytes;
	cons->nlink_in++;
	if (need_out) {
		src->link_out[src->nlink_out] = src_pos;
		src->link_out_tile[src->nlink_out] =
			src->key->pr.ports[ks].tile_bytes;
		src->nlink_out++;
	}
	return NULL;
}

/* LINK <cons> <in-pos> <src> <dir> <pos>: device-carry an edge. With
 * dir "out" the producer's output leaves the wire too and is never
 * read back; with dir "in" the src CALL still sends it once and every
 * consumer shares the bytes. See link_edge for the borrow
 * semantics. */
static int cmd_link(struct session *s, const char *cons_name,
		    const char *in_s, const char *src_name,
		    const char *dir_s, const char *pos_s)
{
	struct session_prog *cons, *src;
	uint64_t in_pos, src_pos;
	uint32_t dir;
	const char *why = NULL;

	if (s->failed) {
		replyf("ERR LINK %s session-failed\n", cons_name);
		return -1;
	}
	cons = session_prog_find(s, cons_name);
	src = session_prog_find(s, src_name);
	/* A borrow into a program that opened its own fd aliases a local
	 * BO of the same handle number -- it would read the wrong buffer,
	 * not fail. Refuse when the shared fd is not open. */
	if (session_dev_fd(s) < 0) {
		replyf("ERR LINK %s no-shared-fd\n", cons_name);
		s->failed = 1;
		return -1;
	}
	if (parse_u64(in_s, &in_pos) || in_pos > UINT32_MAX ||
	    parse_u64(pos_s, &src_pos) || src_pos > UINT32_MAX) {
		why = "bad-field";
	} else if (!cons || !src) {
		why = "not-loaded";
	} else if (strcmp(dir_s, "in") && strcmp(dir_s, "out")) {
		why = "bad-dir";
	}
	if (why) {
		replyf("ERR LINK %s %s\n", cons_name, why);
		s->failed = 1;
		return -1;
	}
	dir = !strcmp(dir_s, "out");
	why = link_edge(cons, (uint32_t)in_pos, src, dir,
			(uint32_t)src_pos);
	if (why) {
		replyf("ERR LINK %s %s\n", cons_name, why);
		s->failed = 1;
		return -1;
	}
	replyf("OK LINK %s %s\n", cons_name, in_s);
	return 0;
}

/* Dir-position of the port whose buffer_id is `surface`, or -1. On
 * both load paths buffer_id carries the surface a chain spec binds:
 * the ports.json buffer_id on the m2 path, the bind position on the
 * M1-family index path. */
static int pos_of_buffer(const struct port_read *pr, uint32_t dir,
			 uint32_t surface)
{
	uint32_t k, pos = 0;

	for (k = 0; k < pr->count; k++) {
		if (pr->ports[k].dir != dir) {
			continue;
		}
		if (pr->ports[k].buffer_id == surface) {
			return (int)pos;
		}
		pos++;
	}
	return -1;
}

/* PLAN <file>: wire a whole chain's edges from an ANCP plan image
 * (tools/ane_chain_plan.py -o, or ane_chain_plan.h ancp_emit_image).
 * A packed slot carries several live ranges; the bindings give every
 * range its producer step and its consumer steps:
 *   - a consumer wires its input to the producer of its own range --
 *     the most recent dir-1 binding on the slot strictly before its
 *     step (dir "out"): the producer's reply drops that output and
 *     the consumer's CALL leaves the input off the wire, whether or
 *     not the slot is emitted (the host reads emitted bytes through
 *     the bank2 handle).
 *   - consumers bound before the slot's first producer share one
 *     host-fed input: each wires to the earliest reader's input
 *     (dir "in"), whose CALL carries the bytes once.
 * Program names in the image must already be LOADed under the same
 * names; the plan's surfaces resolve against each program's port
 * buffer_ids. Borrows live on the session_prog and apply to every
 * CALL of that name, so a plan that runs one program at two steps --
 * or two plan names resolving to one LOADed name -- is refused
 * re-used. CALL order is still the caller's -- run the steps in plan
 * order so each borrowed port holds fresh bytes. Replies the count
 * of recorded borrows. */
static int cmd_plan(struct session *s, const char *path)
{
	struct ancp_plan im;
	struct session_prog **progs = NULL;
	uint32_t *bpos = NULL;
	uint8_t *img = NULL;
	uint64_t nlinks = 0;
	uint32_t si, i;
	long got;
	const char *why = NULL, *who = path;
	FILE *fp = NULL;
	int ret = -1;

	if (s->failed) {
		replyf("ERR PLAN %s session-failed\n", path);
		return -1;
	}
	memset(&im, 0, sizeof(im));
	if (session_dev_fd(s) < 0) {
		why = "no-shared-fd";
		goto out;
	}
	fp = fopen(path, "rb");
	if (fp) {
		img = malloc(ANCP_SIZE);
		if (img) {
			got = (long)fread(img, 1, ANCP_SIZE, fp);
			if (got != (long)ANCP_SIZE || fgetc(fp) != EOF) {
				free(img);
				img = NULL;
			}
		}
		fclose(fp);
	}
	if (!img || ancp_parse_image(img, ANCP_SIZE, &im)) {
		why = "bad-image";
		goto out;
	}
	progs = calloc(im.n_programs ? im.n_programs : 1, sizeof(*progs));
	bpos = calloc(im.n_bindings ? im.n_bindings : 1, sizeof(*bpos));
	if (!progs || !bpos) {
		why = "no-mem";
		goto out;
	}
	/* Resolve every name and surface up front: a refusal leaves no
	 * half-wired plan behind. Borrows live on the session_prog and
	 * fire at every CALL of that name, so a plan must not run one
	 * program at two steps -- two plan names resolving to one
	 * session_prog have the same problem. */
	for (i = 0; i < im.n_programs; i++) {
		progs[i] = session_prog_find(s, im.programs[i].name);
		if (!progs[i]) {
			who = im.programs[i].name;
			why = "not-loaded";
			goto out;
		}
		for (si = 0; si < i; si++) {
			if (progs[si] == progs[i]) {
				who = im.programs[i].name;
				why = "re-used";
				goto out;
			}
		}
	}
	for (i = 0; i < im.n_steps; i++) {
		for (si = 0; si < i; si++) {
			if (im.steps[si].program_idx ==
			    im.steps[i].program_idx) {
				who = im.programs
					[im.steps[i].program_idx].name;
				why = "re-used";
				goto out;
			}
		}
	}
	for (i = 0; i < im.n_bindings; i++) {
		const struct ancp_binding *b = &im.bindings[i];
		struct session_prog *p =
			progs[im.steps[b->step].program_idx];
		int pos = pos_of_buffer(&p->key->pr, b->dir, b->surface);

		if (pos < 0) {
			who = im.programs[im.steps[b->step].program_idx]
				.name;
			why = "bad-surface";
			goto out;
		}
		bpos[i] = (uint32_t)pos;
	}
	for (si = 0; si < im.n_slots; si++) {
		const struct ancp_binding *head = NULL;

		/* A packed slot carries several live ranges. Each
		 * consumer (dir 0) wires to the producer (dir 1) of its
		 * own range -- the most recent write strictly before
		 * its step. Consumers ahead of the first write share a
		 * host-fed input and alias the range's earliest
		 * reader. Emission (bank2) changes nothing here: the
		 * host reads an emitted slot through its handle
		 * whatever borrows the range carries. */
		for (i = 0; i < im.n_bindings; i++) {
			const struct ancp_binding *b = &im.bindings[i];

			if (b->slot == si && b->dir == 0 &&
			    (!head || b->step < head->step)) {
				head = b;
			}
		}
		for (i = 0; i < im.n_bindings; i++) {
			const struct ancp_binding *b = &im.bindings[i];
			const struct ancp_binding *prod = NULL;
			const struct ancp_binding *src;
			uint32_t j;
			int sdir;

			if (b->slot != si || b->dir != 0) {
				continue;
			}
			for (j = 0; j < im.n_bindings; j++) {
				const struct ancp_binding *p =
					&im.bindings[j];

				if (p->slot != si || p->dir != 1 ||
				    p->step >= b->step) {
					continue;
				}
				if (!prod || p->step > prod->step) {
					prod = p;
				}
			}
			if (prod) {
				src = prod;
				sdir = 1;
			} else if (b == head) {
				continue;
			} else {
				src = head;
				sdir = 0;
			}
			why = link_edge(
				progs[im.steps[b->step].program_idx],
				bpos[i],
				progs[im.steps[src->step].program_idx],
				sdir,
				bpos[(uint32_t)(src - im.bindings)]);
			if (why) {
				who = im.programs
					[im.steps[b->step].program_idx].name;
				goto out;
			}
			nlinks++;
		}
	}
	replyf("OK PLAN %s %llu\n", path, (unsigned long long)nlinks);
	ret = 0;
out:
	if (why) {
		replyf("ERR PLAN %s %s\n", who, why);
		s->failed = 1;
	}
	free(img);
	free(progs);
	free(bpos);
	ancp_plan_free(&im);
	return ret;
}

static void state_zero(struct session_prog *p)
{
	uint32_t i;

	for (i = 0; i < p->nst; i++) {
		memset(p->st[i].buf, 0, (size_t)p->st[i].tile_bytes);
	}
}

static int cmd_reset(struct session *s, const char *name)
{
	uint32_t i;

	if (name) {
		struct session_prog *p = session_prog_find(s, name);

		if (!p) {
			replyf("ERR RESET %s not-loaded\n", name);
			s->failed = 1;
			return -1;
		}
		state_zero(p);
	} else {
		for (i = 0; i < ANE_SESSION_MAX_PROGS; i++) {
			if (s->progs[i].name) {
				state_zero(&s->progs[i]);
			}
		}
	}
	replyf("OK RESET\n");
	return 0;
}

/* Bytes of one direction that still cross the stream: totals minus
 * resident state and linked ports. */
static uint64_t wire_bytes(const struct session_prog *p, int dir)
{
	uint64_t w = dir ? p->out_total : p->in_total;
	uint32_t i;

	for (i = 0; i < p->nst; i++) {
		w -= p->st[i].tile_bytes;
	}
	if (dir) {
		for (i = 0; i < p->nlink_out; i++) {
			w -= p->link_out_tile[i];
		}
	} else {
		for (i = 0; i < p->nlink_in; i++) {
			w -= p->link_in_tile[i];
		}
	}
	return w;
}

/* Zero-copy wire path: a wire port whose BO map is exactly its tile
 * bytes can take stream bytes straight into the map (inputs) or
 * straight out of it (outputs), skipping the per-call wire buffer and
 * the send/read memcpy. Returns 1 when every wire port of `dir` of p
 * qualifies, 0 when any does not (the caller falls back to the buffered
 * path for that direction). */
static int wire_direct_ok(struct session_prog *p, int dir)
{
	struct session_key *k = p->key;
	uint32_t k2, pos;

	for (k2 = 0; k2 < k->pr.count; k2++) {
		uint32_t io_pos;
		void *map;
		uint64_t bytes;

		if (k->pr.ports[k2].dir != (uint32_t)dir) {
			continue;
		}
		pos = port_dir_index(&k->pr, k2, dir);
		if (dir == 0 ? link_at_in(p, pos) : link_at_out(p, pos)) {
			continue;
		}
		if (dir == 0 && state_by_in(p, pos)) {
			continue;
		}
		if (dir == 1 && state_by_out(p, pos)) {
			continue;
		}
		if (io_pos_for_port(k, dir, pos, &io_pos) ||
		    ane_chan_map(k->nn, dir, io_pos, &map, &bytes) ||
		    bytes != k->pr.ports[k2].tile_bytes) {
			return 0;
		}
	}
	return 1;
}

/* Read p's wire inputs straight into their BO maps (zero-copy input).
 * 0 ok, -1 short read (protocol death). */
static int wire_in_read(struct session_prog *p)
{
	struct session_key *k = p->key;
	uint32_t k2, pos;

	for (k2 = 0; k2 < k->pr.count; k2++) {
		uint32_t io_pos;
		void *map;
		uint64_t bytes;

		if (k->pr.ports[k2].dir != 0) {
			continue;
		}
		pos = port_dir_index(&k->pr, k2, 0);
		if (link_at_in(p, pos) || state_by_in(p, pos)) {
			continue;
		}
		if (io_pos_for_port(k, 0, pos, &io_pos) ||
		    ane_chan_map(k->nn, 0, io_pos, &map, &bytes) ||
		    bytes != k->pr.ports[k2].tile_bytes) {
			return -1;
		}
		if (read_stream(map, k->pr.ports[k2].tile_bytes)) {
			return -1;
		}
	}
	return 0;
}

/* Write p's wire outputs straight from their BO maps (zero-copy
 * output). Must run after p's exec and before any later exec that could
 * overwrite a shared BO. 0 ok, -1 write failed. */
static int wire_out_write(struct session_prog *p)
{
	struct session_key *k = p->key;
	uint32_t k2, pos;

	for (k2 = 0; k2 < k->pr.count; k2++) {
		uint32_t io_pos;
		void *map;
		uint64_t bytes;

		if (k->pr.ports[k2].dir != 1) {
			continue;
		}
		pos = port_dir_index(&k->pr, k2, 1);
		if (link_at_out(p, pos) || state_by_out(p, pos)) {
			continue;
		}
		if (io_pos_for_port(k, 1, pos, &io_pos) ||
		    ane_chan_map(k->nn, 1, io_pos, &map, &bytes) ||
		    bytes != k->pr.ports[k2].tile_bytes) {
			return -1;
		}
		if (fwrite(map, 1, (size_t)k->pr.ports[k2].tile_bytes,
			   stdout) != (size_t)k->pr.ports[k2].tile_bytes) {
			return -1;
		}
	}
	return 0;
}

/* Send every host-carried input port of p: wire bytes from `in` (the
 * caller's running input offset; NULL when the caller already read
 * them straight into the BOs), resident-state ports from their state
 * buffers. Device-carried (link) ports are skipped. Cannot fail: the
 * sends are memcpys into always-mapped BOs. Returns the wire bytes
 * consumed. */
static uint64_t call_prep_in(struct session_prog *p, uint8_t *in)
{
	struct session_key *k = p->key;
	uint64_t off = 0;
	uint32_t k2, pos;
	struct session_state *rs;

	for (k2 = 0; k2 < k->pr.count; k2++) {
		if (k->pr.ports[k2].dir != 0) {
			continue;
		}
		pos = port_dir_index(&k->pr, k2, 0);
		if (link_at_in(p, pos)) {
			continue;	/* device-carried, not on the wire */
		}
		rs = state_by_in(p, pos);
		if (rs) {
			if (k->idx_mode) {
				__ane_send(k->nn, rs->buf,
					   k->pr.ports[k2].buffer_id);
			} else {
				ane_m2_send(k->nn, rs->buf, rs->in_idx);
			}
			continue;
		}
		if (!in) {
			continue;	/* wire input already in its BO */
		}
		if (k->idx_mode) {
			__ane_send(k->nn, in + off, k->pr.ports[k2].buffer_id);
		} else {
			ane_m2_send(k->nn, in + off, pos);
		}
		off += k->pr.ports[k2].tile_bytes;
	}
	return off;
}

/* Build p's exec borrow pairs into `borrows` (cap
 * 2*ANE_SESSION_MAX_LINKS): link inputs plus private producer
 * outputs. Returns the pair count, or -1 with the session failed and
 * the reply already written. */
static int call_borrows(struct session *s, struct session_prog *p,
			struct ane_borrow *borrows)
{
	struct session_key *k = p->key;
	uint32_t nb = 0, b;

	for (b = 0; b < p->nlink_in; b++) {
		uint32_t io_pos;

		if (io_pos_for_port(k, 0, p->link_in[b], &io_pos)) {
			replyf("ERR CALL %s exec-failed\n", p->name);
			s->failed = 1;
			return -1;
		}
		borrows[nb].dir = 0;
		borrows[nb].pos = io_pos;
		borrows[nb].bo_handle = p->link_handle[b];
		nb++;
	}
	for (b = 0; b < p->npriv_out; b++) {
		uint32_t io_pos;

		if (io_pos_for_port(k, 1, p->priv_out[b].pos, &io_pos)) {
			replyf("ERR CALL %s exec-failed\n", p->name);
			s->failed = 1;
			return -1;
		}
		borrows[nb].dir = 1;
		borrows[nb].pos = io_pos;
		borrows[nb].bo_handle = p->priv_out[b].handle;
		nb++;
	}
	return (int)nb;
}

/* Read every host-carried output port of p into `out` at the caller's
 * running output offset (NULL when the caller pulls the BO maps
 * itself), then carry resident-state ports into their state buffers.
 * Cannot fail: the reads are memcpys out of always-mapped BOs. */
static int call_finish_out(struct session_prog *p, uint8_t *out)
{
	struct session_key *k = p->key;
	uint64_t off = 0;
	uint32_t k2, pos;
	struct session_state *rs;

	for (k2 = 0; k2 < k->pr.count; k2++) {
		if (k->pr.ports[k2].dir != 1) {
			continue;
		}
		pos = port_dir_index(&k->pr, k2, 1);
		if (link_at_out(p, pos)) {
			continue;	/* device-carried to a consumer */
		}
		if (state_by_out(p, pos)) {
			continue;	/* carried after the reply, below */
		}
		if (!out) {
			continue;	/* caller pulls this BO map itself */
		}
		if (k->idx_mode) {
			__ane_read(k->nn, out + off, k->pr.ports[k2].buffer_id);
		} else {
			ane_m2_read(k->nn, out + off, pos);
		}
		off += k->pr.ports[k2].tile_bytes;
	}
	/* The carry runs after the wire reads: the session reads the next
	 * command only after this returns, so the next CALL always sees
	 * the carried state. Only the logical runs enter the state: the
	 * device's bytes outside them never reach the next input, which is
	 * what the host-side pack (zeros plus the tensor) produces. */
	for (k2 = 0; k2 < k->pr.count; k2++) {
		uint64_t r;

		if (k->pr.ports[k2].dir != 1) {
			continue;
		}
		rs = state_by_out(p, port_dir_index(&k->pr, k2, 1));
		if (!rs) {
			continue;
		}
		/* Single copy: read the tile straight into the state buffer,
		 * then zero only the gaps outside the (sorted) logical runs.
		 * Byte-identical to read-to-scratch + full memset + per-run
		 * copy: device bytes inside the runs, zeros elsewhere. */
		if (k->idx_mode) {
			__ane_read(k->nn, rs->buf, k->pr.ports[k2].buffer_id);
		} else {
			ane_m2_read(k->nn, rs->buf, rs->out_idx);
		}
		{
			uint64_t prev_end = 0;

			for (r = 0; r < rs->nruns; r++) {
				uint64_t end = rs->offs[r] + rs->run_bytes;

				if (rs->offs[r] > prev_end) {
					memset(rs->buf + prev_end, 0,
					       (size_t)(rs->offs[r] - prev_end));
				}
				if (end > prev_end) {
					prev_end = end;
				}
			}
			if (prev_end < rs->tile_bytes) {
				memset(rs->buf + prev_end, 0,
				       (size_t)(rs->tile_bytes - prev_end));
			}
		}
	}
	return 0;
}

/* One call's device half: send p's wire inputs from `in` (in_wire
 * bytes), exec, read its wire outputs into `out` (out_wire bytes),
 * and carry any resident state. exec_us gets the device span. -1 with
 * the session failed and the reply already written on error. */
static int call_one(struct session *s, struct session_prog *p,
		    uint8_t *in, uint8_t *out, uint64_t *exec_us)
{
	struct session_key *k = p->key;
	struct timespec t0, t1;
	int rc;

	call_prep_in(p, in);
	clock_gettime(CLOCK_MONOTONIC, &t0);
	if (p->nlink_in || p->npriv_out) {
		struct ane_borrow borrows[2 * ANE_SESSION_MAX_LINKS];
		int nb = call_borrows(s, p, borrows);

		if (nb < 0) {
			return -1;
		}
		rc = ane_exec_map(k->nn, borrows, (uint32_t)nb);
	} else {
		rc = k->idx_mode ? ane_exec(k->nn) : ane_m2_exec(k->nn);
	}
	if (rc < 0) {
		replyf("ERR CALL %s exec-failed\n", p->name);
		s->failed = 1;
		return -1;
	}
	clock_gettime(CLOCK_MONOTONIC, &t1);
	*exec_us = (uint64_t)((t1.tv_sec - t0.tv_sec) * 1000000ll +
			      (t1.tv_nsec - t0.tv_nsec) / 1000);
	call_finish_out(p, out);
	return 0;
}

static int cmd_call(struct session *s, const char *name)
{
	struct session_prog *p = session_prog_find(s, name);
	uint8_t *buf = NULL, *out = NULL, *in;
	uint64_t in_wire, out_wire, exec_us = 0;
	int direct_in, direct_out;

	/* A CALL re-places this prog's wire-input BOs, so the bytes an
	 * armed CHAIN left are stale afterwards: CHAINR must re-arm. */
	s->chain_armed = 0;

	if (!p) {
		/* The payload length is unknown for an unknown program, so
		 * the stream is unrecoverable: fail the session. */
		replyf("ERR CALL %s not-loaded\n", name);
		s->failed = 1;
		return -1;
	}
	if (s->failed) {
		replyf("ERR CALL %s session-failed\n", name);
		return -1;
	}
	in_wire = wire_bytes(p, 0);
	out_wire = wire_bytes(p, 1);
	/* Zero-copy default: wire bytes go straight between the stream and
	 * the BO maps. A port whose map is not exactly its tile falls back
	 * to the buffered copy for that direction. */
	direct_in = in_wire && wire_direct_ok(p, 0);
	direct_out = !out_wire || wire_direct_ok(p, 1);
	if (direct_in) {
		if (wire_in_read(p)) {
			replyf("ERR CALL %s short-input\n", name);
			s->failed = 1;
			return -1;
		}
		in = NULL;
	} else {
		/* Buffered fallback: the wire buffer is cached on the name,
		 * grown to fit, never freed per call. */
		if (cache_buf(&p->wire_in, &p->wire_in_cap, in_wire)) {
			replyf("ERR CALL %s no-mem\n", name);
			s->failed = 1;
			return -1;
		}
		buf = p->wire_in;
		if (read_stream(buf, in_wire)) {
			replyf("ERR CALL %s short-input\n", name);
			s->failed = 1;
			return -1;
		}
		in = buf;
	}
	if (!direct_out) {
		if (cache_buf(&p->wire_out, &p->wire_out_cap, out_wire)) {
			replyf("ERR CALL %s no-mem\n", name);
			s->failed = 1;
			return -1;
		}
		out = p->wire_out;
	}
	if (call_one(s, p, in, out, &exec_us)) {
		return -1;
	}
	/* Header and payload share one stdio buffer and one flush: the
	 * reply crosses the pipe in a single write() when it fits, instead
	 * of a header write followed by a payload write. Same bytes on the
	 * wire, in the same order. */
	replyf_hold("OK CALL %s %llu\n", name, (unsigned long long)exec_us);
	if (out) {
		if (fwrite(out, 1, (size_t)out_wire, stdout) !=
		    (size_t)out_wire) {
			s->failed = 1;
		}
	} else if (out_wire && wire_out_write(p)) {
		s->failed = 1;
	}
	fflush(stdout);
	return s->failed ? -1 : 0;
}

/* The channel-1 ring depth EXEC_LIST posts into (uapi
 * ANE_M2_EXEC_LIST_MAX). */
#define ANE_SESSION_LIST_MAX 16

/* Every member's inputs sent, one EXEC_LIST ioctl, every member's
 * outputs read. Runs the members in array order device-side, so a
 * link or priv_out borrow edge carries exactly as the serial loop
 * carries it. `in` is NULL on the zero-copy path: each member's wire
 * inputs then come straight off the stream into its BO maps before
 * the ioctl (all inputs are placed before any exec, so the caller
 * gates this to distinct nns), or are skipped entirely on a CHAINR
 * reuse. Returns 0, -1 with the session failed and the reply
 * written, or -2 when the driver lacks the ioctl (nothing posted). */
static int chain_exec_list(struct session *s, struct session_prog **progs,
			   uint32_t n, uint8_t *in, uint8_t *out, int reuse,
			   uint64_t *exec_us)
{
	struct ane_nn *nns[ANE_SESSION_LIST_MAX];
	struct ane_borrow *borrows;
	const struct ane_borrow *bp[ANE_SESSION_LIST_MAX];
	uint32_t nborrows[ANE_SESSION_LIST_MAX];
	struct timespec t0, t1;
	uint64_t in_off = 0, out_off = 0;
	uint32_t i;
	int rc;

	borrows = calloc((size_t)n * 2 * ANE_SESSION_MAX_LINKS,
			 sizeof(*borrows));
	if (!borrows) {
		replyf("ERR CHAIN no-mem\n");
		s->failed = 1;
		return -1;
	}
	for (i = 0; i < n; i++) {
		struct session_prog *p = progs[i];
		struct ane_borrow *b = borrows + (size_t)i * 2 *
			ANE_SESSION_MAX_LINKS;
		int nb;

		nns[i] = p->key->nn;
		if (in) {
			in_off += call_prep_in(p, in + in_off);
		} else {
			if (!reuse && wire_bytes(p, 0) &&
			    wire_in_read(p)) {
				replyf("ERR CHAIN short-input\n");
				s->failed = 1;
				free(borrows);
				return -1;
			}
			call_prep_in(p, NULL);
		}
		nb = (p->nlink_in || p->npriv_out) ?
			call_borrows(s, p, b) : 0;
		if (nb < 0) {
			free(borrows);
			return -1;
		}
		bp[i] = b;
		nborrows[i] = (uint32_t)nb;
	}
	clock_gettime(CLOCK_MONOTONIC, &t0);
	rc = ane_exec_list(nns, bp, nborrows, n);
	clock_gettime(CLOCK_MONOTONIC, &t1);
	free(borrows);
	/* A kernel without EXEC_LIST answers -ENOTTY, or -EINVAL when the
	 * nr sits past its ioctl table; both mean nothing was posted. A
	 * backend mix no list path covers answers -EOPNOTSUPP, again
	 * before anything was posted. */
	if (rc == -ENOTTY || rc == -EINVAL || rc == -EOPNOTSUPP) {
		return -2;
	}
	if (rc < 0) {
		replyf("ERR CHAIN exec-failed\n");
		s->failed = 1;
		return -1;
	}
	*exec_us = (uint64_t)((t1.tv_sec - t0.tv_sec) * 1000000ll +
			      (t1.tv_nsec - t0.tv_nsec) / 1000);
	for (i = 0; i < n; i++) {
		call_finish_out(progs[i], out + out_off);
		out_off += wire_bytes(progs[i], 1);
	}
	return 0;
}

/* CHAIN <n1> <n2> ... <nk>: every named program's CALL in order, one
 * round-trip. The payload is their in_wire bytes concatenated in name
 * order; the reply is OK CHAIN <exec_us total> <out_bytes> followed by
 * their out_wire bytes concatenated. Programs with a not-loaded name
 * refuse the whole chain before any device work -- the payload length
 * is unknowable then, so the session must die. */
static int cmd_chain_run(struct session *s, char *names, int reuse)
{
	struct session_prog *progs[ANE_SESSION_MAX_PROGS];
	char *save = NULL, *w, *names_copy = NULL;
	uint8_t *inbuf = NULL, *outbuf;
	uint64_t in_total = 0, out_total = 0, us = 0;
	/* done: members the list path has run. wire_done: members whose
	 * zero-copy wire inputs are already in the BO maps. */
	uint32_t n = 0, i, done = 0, wire_done = 0;
	uint64_t off = 0, out_off = 0;
	int direct_in = 1;

	if (s->failed) {
		replyf("ERR CHAIN session-failed\n");
		return -1;
	}
	/* CHAINR reuses the wire inputs already sitting in the BO maps
	 * from the arming CHAIN: the input ports are never written by any
	 * exec (linked/state ports are excluded from the wire), so the
	 * bytes persist and the re-run is bit-identical. Arm only the
	 * zero-copy path: the buffered path's inbuf is freed per call. */
	if (reuse && (!s->chain_armed || !s->chain_names ||
		      strcmp(s->chain_names, names))) {
		replyf("ERR CHAINR not-armed\n");
		return 0;
	}
	names_copy = strdup(names);
	if (!names_copy) {
		replyf("ERR CHAIN no-mem\n");
		s->failed = 1;
		return -1;
	}
	for (w = strtok_r(names, " ", &save); w;
	     w = strtok_r(NULL, " ", &save)) {
		struct session_prog *p;

		if (n == ANE_SESSION_MAX_PROGS) {
			replyf("ERR CHAIN too-many\n");
			s->failed = 1;
			free(names_copy);
			return -1;
		}
		p = session_prog_find(s, w);
		if (!p) {
			replyf("ERR CHAIN %s not-loaded\n", w);
			s->failed = 1;
			free(names_copy);
			return -1;
		}
		progs[n++] = p;
		in_total += wire_bytes(p, 0);
		out_total += wire_bytes(p, 1);
		if (wire_bytes(p, 0) && !wire_direct_ok(p, 0)) {
			direct_in = 0;
		}
	}
	if (!n) {
		replyf("ERR CHAIN empty\n");
		s->failed = 1;
		free(names_copy);
		return -1;
	}
	if (reuse && (!direct_in || s->chain_in_total != in_total)) {
		replyf("ERR CHAINR not-armed\n");
		free(names_copy);
		return 0;
	}
	/* Zero-copy default: each program's wire inputs are read straight
	 * into its BO maps right before its exec (same place-then-exec
	 * ordering as the buffered path, so a shared ctx's BO is never
	 * clobbered early). Outputs stay buffered: the single reply
	 * header precedes them and a later exec can overwrite a shared
	 * output BO. */
	/* Cached on the session, grown to fit, never freed per chain: the
	 * steady-state CHAIN allocates nothing (a fresh malloc of the
	 * whole payload per chain costs first-touch page faults every
	 * pass). */
	if (!direct_in &&
	    cache_buf(&s->chain_in, &s->chain_in_cap, in_total)) {
		replyf("ERR CHAIN no-mem\n");
		s->failed = 1;
		free(names_copy);
		return -1;
	}
	if (cache_buf(&s->chain_out, &s->chain_out_cap, out_total)) {
		replyf("ERR CHAIN no-mem\n");
		s->failed = 1;
		free(names_copy);
		return -1;
	}
	inbuf = direct_in ? NULL : s->chain_in;
	outbuf = s->chain_out;
	if (!direct_in && read_stream(inbuf, in_total)) {
		replyf("ERR CHAIN short-input\n");
		s->failed = 1;
		free(names_copy);
		return -1;
	}
	/* Exec-list fast path: every member on one shared fd (t6021
	 * EXEC_LIST, or SUBMIT_BATCH for M1-family index programs), the
	 * chain posted back-to-back as consecutive lists, one ioctl each
	 * (a chain of more than ANE_SESSION_LIST_MAX members, or with one
	 * repeated program, used to fall to serial submits as a whole).
	 * A driver or backend without a list path falls back to the
	 * serial loop below; ANE_SESSION_CHAIN_SERIAL pins serial for A/B
	 * measurement. */
	if (n > 1 && !s->no_list_exec &&
	    !getenv("ANE_SESSION_CHAIN_SERIAL")) {
		while (done < n) {
			uint32_t m, j;
			uint64_t eu = 0;
			int rc;

			/* A list ends at ANE_SESSION_LIST_MAX members or
			 * before a member whose nn it already holds.
			 * Same-key members share one nn's BOs, and a list
			 * places every input before any exec: a repeated
			 * program would read the last member's input and
			 * write one output. Lists run in order, each one's
			 * outputs read before the next one's inputs. */
			for (m = 1; done + m < n && m < ANE_SESSION_LIST_MAX;
			     m++) {
				for (j = 0; j < m &&
				     progs[done + j]->key->nn !=
				     progs[done + m]->key->nn; j++) {
				}
				if (j < m) {
					break;
				}
			}
			rc = chain_exec_list(s, progs + done, m,
					     direct_in ? NULL : inbuf + off,
					     outbuf + out_off, reuse, &eu);
			if (rc == -2) {
				/* No list path (old driver, backend mix):
				 * nothing of this list was posted. Its
				 * direct_in wire bytes are already in the
				 * BOs, so the serial loop takes over at
				 * `done` and must not re-read them. */
				s->no_list_exec = 1;
				wire_done = done + m;
				break;
			}
			if (rc) {
				free(names_copy);
				return -1;
			}
			us += eu;
			for (i = done; i < done + m; i++) {
				off += wire_bytes(progs[i], 0);
				out_off += wire_bytes(progs[i], 1);
			}
			done += m;
		}
	}
	/* Serial loop: whatever the list path did not run. The wire
	 * offsets are running sums, one wire_bytes call per member. */
	for (i = done; i < n; i++) {
		uint64_t eu = 0;
		uint8_t *in;

		if (direct_in) {
			/* CHAINR feeds the BO bytes the arming CHAIN left
			 * behind, and a refused list already consumed its
			 * members'; re-reading the wire would block on a
			 * payload that never comes. */
			if (!reuse && i >= wire_done &&
			    wire_bytes(progs[i], 0) &&
			    wire_in_read(progs[i])) {
				replyf("ERR CHAIN short-input\n");
				s->failed = 1;
				free(names_copy);
				return -1;
			}
			in = NULL;
		} else {
			in = inbuf + off;
		}
		if (call_one(s, progs[i], in, outbuf + out_off, &eu)) {
			/* reply already written by call_one */
			free(names_copy);
			return -1;
		}
		us += eu;
		off += wire_bytes(progs[i], 0);
		out_off += wire_bytes(progs[i], 1);
	}
	/* Same single-flush reply as CALL: header and payload in one
	 * write() when they fit the stdio buffer. */
	if (direct_in) {
		/* Arm CHAINR: the wire inputs now sit in the BO maps and no
		 * exec writes a wire-input port, so a later CHAINR of the
		 * same name list reuses them bit-exactly. */
		free(s->chain_names);
		s->chain_names = names_copy;
		s->chain_in_total = in_total;
		s->chain_armed = 1;
	} else {
		/* a buffered CHAIN's execs copy stream bytes into the input
		 * BOs: the arming CHAIN's bytes are gone, so CHAINR must
		 * re-arm rather than feed overwritten BOs */
		free(names_copy);
		s->chain_armed = 0;
	}
	replyf_hold(reuse ? "OK CHAINR %llu %llu\n" : "OK CHAIN %llu %llu\n",
		    (unsigned long long)us, (unsigned long long)out_total);
	if (out_total && fwrite(outbuf, 1, (size_t)out_total, stdout) !=
				  (size_t)out_total) {
		s->failed = 1;
	}
	fflush(stdout);
	return s->failed ? -1 : 0;
}

/* CHAIN <n1> <n2> ...: see cmd_chain_run. CHAINR is the same exec
 * pass with no input payload -- it reuses the wire-input bytes the
 * arming CHAIN left in the BO maps (requires the same name list). */
static int cmd_chain(struct session *s, char *names)
{
	return cmd_chain_run(s, names, 0);
}

static int cmd_chainr(struct session *s, char *names)
{
	return cmd_chain_run(s, names, 1);
}

/* The idle guard runs a ticket with the ANE lock held on an inherited fd and names it in
 * ANE_LOCK_HELD_FD (plain decimal digits only). Trust it only when that fd is open on the very
 * file we would lock. Callers that run `flock /var/tmp/ane-run.lock` themselves (qwen_prog_run
 * ane_call, island_real, parakeet_encoder_islands) do not read it and still wait under a guard. */
static int caller_holds_lock(const char *lock_path)
{
	const char *env = getenv("ANE_LOCK_HELD_FD");
	char *end;
	long fd;
	struct stat held, lock;

	if (!env || *env < '0' || *env > '9') {
		return 0;
	}
	fd = strtol(env, &end, 10);
	if (*end || fd < 3 || fd > INT_MAX) {
		return 0;
	}
	return !fstat((int)fd, &held) && !stat(lock_path, &lock) && S_ISREG(held.st_mode) &&
	       held.st_dev == lock.st_dev && held.st_ino == lock.st_ino;
}

static int cmd_lock(struct session *s)
{
	if (s->lock_held) {
		replyf("OK LOCK\n");
		return 0;
	}
	if (s->lock_fd < 0) {
		s->lock_fd = open(s->lock_path, O_RDWR | O_CREAT, 0666);
		if (s->lock_fd < 0) {
			replyf("ERR LOCK %s\n", strerror(errno));
			s->failed = 1;
			return -1;
		}
	}
	if (flock(s->lock_fd, LOCK_EX)) {
		replyf("ERR LOCK %s\n", strerror(errno));
		s->failed = 1;
		return -1;
	}
	replyf("OK LOCK\n");
	return 0;
}

static int cmd_unlock(struct session *s)
{
	if (s->lock_fd >= 0 && flock(s->lock_fd, LOCK_UN)) {
		replyf("ERR UNLOCK %s\n", strerror(errno));
		s->failed = 1;
		return -1;
	}
	replyf("OK UNLOCK\n");
	return 0;
}

static void session_free(struct session *s)
{
	uint32_t i;

	free(s->chain_names);
	s->chain_names = NULL;
	for (i = 0; i < ANE_SESSION_MAX_PROGS; i++) {
		if (s->progs[i].name) {
			session_prog_free(s, &s->progs[i]);
		}
	}
	for (i = 0; i < s->nkeys; i++) {
		ane_free(s->keys[i].nn);
		free_port_read(&s->keys[i].pr);
		free(s->keys[i].key);
	}
	free(s->chain_in);
	free(s->chain_out);
	if (s->lock_fd >= 0) {
		flock(s->lock_fd, LOCK_UN);
		close(s->lock_fd);
		s->lock_fd = -1;
	}
	if (s->dev_fd >= 0) {
		close(s->dev_fd);
		s->dev_fd = -1;
	}
}

#ifdef ANE_SESSION_TEST
int ane_session_main(int argc, char **argv)
#else
int main(int argc, char **argv)
#endif
{
	struct session s = { .lock_fd = -1, .dev = 0, .dev_fd = -1,
			     .max_progs = ANE_SESSION_MAX_PROGS };
	char *line = NULL;
	size_t line_cap = 0;
	ssize_t len;
	uint64_t v;
	int i, ret;
	const char *cap_mb = NULL;

	/* Resident sessions run long-lived decode loops: pin the fast cluster
	 * up front so the serving thread and every worker spawned later stay
	 * off the efficiency cores (see ane_cpu_affinity.h). The pin never
	 * widens a narrower caller mask and no-ops on a uniform tree. */
	ane_cpu_affinity_pin();

	/* Large stdio buffers: a CALL/CHAIN moves whole tiles (16 KiB+ per
	 * port) through the pipe, and the default 4 KiB buffer turns every
	 * 32 KiB payload into several read() syscalls. One big buffer keeps a
	 * payload to a single read and the reply to a single write. */
	setvbuf(stdin, NULL, _IOFBF, 1 << 20);
	setvbuf(stdout, NULL, _IOFBF, 1 << 20);
	{
		int pfds[2] = { STDIN_FILENO, STDOUT_FILENO };

		for (i = 0; i < 2; i++) {
			(void)fcntl(pfds[i], F_SETPIPE_SZ, 1 << 20);
		}
	}

	for (i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--dev") && i + 1 < argc) {
			s.dev = (int)strtoul(argv[++i], NULL, 0);
		} else if (!strcmp(argv[i], "--lock") && i + 1 < argc) {
			s.lock_path = argv[++i];
		} else if (!strcmp(argv[i], "--max-progs") && i + 1 < argc) {
			unsigned long n = strtoul(argv[++i], NULL, 0);

			s.max_progs = n > ANE_SESSION_MAX_PROGS
					      ? ANE_SESSION_MAX_PROGS
					      : (uint32_t)n;
		} else if (!strcmp(argv[i], "--bo-cap-mb") && i + 1 < argc) {
			cap_mb = argv[++i];
		} else {
			fprintf(stderr,
				"usage: ane-session [--dev N] [--lock PATH] "
				"[--max-progs N] [--bo-cap-mb N]\n");
			return 2;
		}
	}
	if (!s.lock_path) {
		s.lock_path = "/var/tmp/ane-run.lock";
	}
	s.lock_held = caller_holds_lock(s.lock_path);
	if (cap_mb) {
		s.bo_cap = strtoull(cap_mb, NULL, 0) << 20;
	} else if (!sysfs_u64("bo_total_max_mb", &v)) {
		s.bo_cap = v << 20;
		if (sysfs_u64("bo_total_bytes", &s.bo_used)) {
			s.bo_used = 0;
		}
	} else {
		fprintf(stderr, "ane-session: no BO cap known; the bo-cap "
				"guard is off (pass --bo-cap-mb)\n");
	}

	while ((len = getline(&line, &line_cap, stdin)) > 0) {
		char *cmd = line, *p1;

		while (len > 0 &&
		       (line[len - 1] == '\n' || line[len - 1] == '\r')) {
			line[--len] = 0;
		}
		p1 = strchr(cmd, ' ');
		if (p1) {
			*p1++ = 0;
		}
		if (!strcmp(cmd, "PING")) {
			replyf("OK PONG\n");
		} else if (!strcmp(cmd, "QUIT")) {
			replyf("OK QUIT\n");
			break;
		} else if (!strcmp(cmd, "LOCK")) {
			cmd_lock(&s);
		} else if (!strcmp(cmd, "UNLOCK")) {
			cmd_unlock(&s);
		} else if (!strcmp(cmd, "LOAD")) {
			char *p2, *p3;

			if (!p1 || !(p2 = strchr(p1, ' ')) ||
			    !(p3 = strchr(p2 + 1, ' '))) {
				fprintf(stderr, "ane-session: bad LOAD\n");
				ret = 2;
				goto out;
			}
			*p2++ = 0;
			*p3++ = 0;
			cmd_load(&s, p1, p2, p3);
		} else if (!strcmp(cmd, "LOADIDX")) {
			char *p2, *p3, *p4;

			if (!p1 || !(p2 = strchr(p1, ' ')) ||
			    !(p3 = strchr(p2 + 1, ' ')) ||
			    !(p4 = strchr(p3 + 1, ' '))) {
				fprintf(stderr, "ane-session: bad LOADIDX\n");
				ret = 2;
				goto out;
			}
			*p2++ = 0;
			*p3++ = 0;
			*p4++ = 0;
			cmd_loadidx(&s, p1, p2, p3, p4);
		} else if (!strcmp(cmd, "FREE")) {
			struct session_prog *p;

			if (!p1) {
				fprintf(stderr, "ane-session: bad FREE\n");
				ret = 2;
				goto out;
			}
			p = session_prog_find(&s, p1);
			if (!p) {
				replyf("ERR FREE %s not-loaded\n", p1);
				s.failed = 1;
				continue;
			}
			if (prog_has_active_borrowers(&s, p)) {
				replyf("ERR FREE %s linked\n", p1);
				s.failed = 1;
				continue;
			}
			session_prog_free(&s, p);
			replyf("OK FREE %s\n", p1);
		} else if (!strcmp(cmd, "STATE")) {
			char *name, *a, *b, *c, *d, *extra;
			char *save = NULL;
			uint64_t ia = 0, ib = 0, rb = 0, nr = 0;
			int ok;

			name = p1 ? strtok_r(p1, " ", &save) : NULL;
			a = name ? strtok_r(NULL, " ", &save) : NULL;
			b = a ? strtok_r(NULL, " ", &save) : NULL;
			c = b ? strtok_r(NULL, " ", &save) : NULL;
			d = c ? strtok_r(NULL, " ", &save) : NULL;
			extra = d ? strtok_r(NULL, " ", &save) : NULL;
			/* The run count sets the length of the offsets that follow: if
			 * it cannot be read exactly the stream cannot be resynchronised,
			 * so the session ends like any other malformed command. */
			if (!d || extra || parse_u64(d, &nr)) {
				fprintf(stderr, "ane-session: bad STATE\n");
				ret = 2;
				goto out;
			}
			ok = !parse_u64(a, &ia) && !parse_u64(b, &ib) &&
			     !parse_u64(c, &rb);
			cmd_state(&s, name, ia, ib, rb, nr, ok);
		} else if (!strcmp(cmd, "LINK")) {
			char *cname, *ip, *sname, *dir, *sp, *extra;
			char *save = NULL;

			cname = p1 ? strtok_r(p1, " ", &save) : NULL;
			ip = cname ? strtok_r(NULL, " ", &save) : NULL;
			sname = ip ? strtok_r(NULL, " ", &save) : NULL;
			dir = sname ? strtok_r(NULL, " ", &save) : NULL;
			sp = dir ? strtok_r(NULL, " ", &save) : NULL;
			extra = sp ? strtok_r(NULL, " ", &save) : NULL;
			if (!sp || extra) {
				fprintf(stderr, "ane-session: bad LINK\n");
				ret = 2;
				goto out;
			}
			cmd_link(&s, cname, ip, sname, dir, sp);
		} else if (!strcmp(cmd, "PLAN")) {
			if (!p1 || strchr(p1, ' ')) {
				fprintf(stderr, "ane-session: bad PLAN\n");
				ret = 2;
				goto out;
			}
			cmd_plan(&s, p1);
		} else if (!strcmp(cmd, "RESET")) {
			cmd_reset(&s, p1 && *p1 ? p1 : NULL);
		} else if (!strcmp(cmd, "CALL")) {
			if (!p1) {
				fprintf(stderr, "ane-session: bad CALL\n");
				ret = 2;
				goto out;
			}
			cmd_call(&s, p1);
		} else if (!strcmp(cmd, "CHAIN")) {
			if (!p1) {
				fprintf(stderr, "ane-session: bad CHAIN\n");
				ret = 2;
				goto out;
			}
			cmd_chain(&s, p1);
		} else if (!strcmp(cmd, "CHAINR")) {
			if (!p1) {
				fprintf(stderr, "ane-session: bad CHAINR\n");
				ret = 2;
				goto out;
			}
			cmd_chainr(&s, p1);
		} else {
			fprintf(stderr, "ane-session: unknown command %s\n",
				cmd);
			ret = 2;
			goto out;
		}
	}
	ret = s.failed ? 1 : 0;
out:
	free(line);
	session_free(&s);
	return ret;
}
