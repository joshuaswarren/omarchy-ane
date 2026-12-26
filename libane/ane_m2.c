// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

#include <asm/types.h>
#include <ctype.h>
#include <drm.h>
#include "ane.h"
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <ane_accel.h>
#include "ane_sha256.h"
#include "ane.h"
#include "ane_m2.h"
#include "ane_latency.h"

#define ANEC_M2_HEADER_SIZE 0x1000UL
#define FRAME_BYTES	   16UL
/* H14 anec layout (encodeANEC): 0x1000-byte header, then the task stream,
 * then the constant region (the kernel section) at a 64-byte-aligned
 * offset near the end of the payload. All sizes come from the header. */
#define ANE_M2_MAX_TASKS	ANE_M2_MAX_CALLS
#define TD_KDMA_LO		0x1900u
#define TD_KDMA_HI		0x1a40u
#define TD_DST			0x1508u
#define TD_SRC_A		0x1110u
#define TD_SRC_B		0x1128u

const uint32_t ane_m2_section_ids[ANE_M2_SEC_COUNT] = {1, 2, 3, 4, 5, 7};

static uint32_t le32(const uint8_t *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 |
	       (uint32_t)p[3] << 24;
}

static uint64_t le64(const uint8_t *p)
{
	return (uint64_t)le32(p) | (uint64_t)le32(p + 4) << 32;
}

static uint16_t le16(const uint8_t *p)
{
	return (uint16_t)((uint32_t)p[0] | (uint32_t)p[1] << 8);
}

static void put_le32(uint8_t *p, uint32_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
	p[2] = (uint8_t)(v >> 16);
	p[3] = (uint8_t)(v >> 24);
}

static void put_le64(uint8_t *p, uint64_t v)
{
	put_le32(p, (uint32_t)v);
	put_le32(p + 4, (uint32_t)(v >> 32));
}

static void *sec_alloc(struct ane_m2_sections *secs, int which, uint64_t size)
{
	secs->sec[which].data = calloc(1, size);
	secs->sec[which].size = size;
	return secs->sec[which].data;
}

static int fail(const char *why)
{
	ane_m2_err("%s; refusing to build (outside the proven envelope)\n",
		   why);
	return -EINVAL;
}

/*
 * H14 task-stream walk, ported from the lab builder (tools/h14_sections.py,
 * split_h14_tasks; itself ported from mil-hwx-compiler research/h13_td.py).
 * A u16 at offset+2 carries the task word count in bits 10:0; a zero count
 * marks a 16-byte filler frame; a task ends on the next 16-byte boundary
 * and every filler byte between tasks must be zero.
 */
struct ane_task {
	uint64_t off;   /* byte offset inside the task stream */
	uint32_t words; /* word count, including the 8-word task header */
};

static int split_h14_tasks(const uint8_t *stream, uint64_t bytes,
			   struct ane_task *tasks, uint32_t cap,
			   uint32_t *count)
{
	uint64_t off = 0;
	uint64_t i;

	*count = 0;
	while (off < bytes) {
		uint32_t words;
		uint64_t task_bytes;
		uint64_t end;

		if (bytes - off < 4) {
			for (i = off; i < bytes; i++) {
				if (stream[i]) {
					return fail("nonzero trailing bytes "
						    "after the last task");
				}
			}
			break;
		}
		words = le16(stream + off + 2) & 0x7ff;
		if (!words) {
			off += FRAME_BYTES;
			if (off > bytes) {
				off = bytes;
			}
			continue;
		}
		if (words < 8) {
			return fail("task declares fewer words than the 8-word "
				    "H14 header");
		}
		task_bytes = (uint64_t)words * 4;
		if (task_bytes > bytes - off) {
			return fail("task declares more words than the task "
				    "stream holds");
		}
		end = (off + task_bytes + 15) & ~15ULL;
		if (end > bytes) {
			end = bytes;
		}
		for (i = off + task_bytes; i < end; i++) {
			if (stream[i]) {
				return fail("nonzero bytes in a 16-byte task "
					    "alignment gap");
			}
		}
		if (*count == cap) {
			return fail("more tasks than the builder envelope "
				    "holds");
		}
		tasks[*count].off = off;
		tasks[*count].words = words;
		(*count)++;
		off = end;
	}
	return 0;
}

/*
 * Operation refs from dense TD address records. A dense record header with
 * bit 29 set (and bit 31 clear) is a BAR reference: bits 28:23 hold the
 * local BAR slot and the low 15 bits select the register word the record
 * patches (fw135 pushToHWDirect 0x44c98 writes the pairs, 0x44f20 reads
 * them).
 *
 * Two reference rules are maintained side by side:
 *   - "base-register" rule: tag is decided purely by the patched register
 *     address. 0x1900..0x19ff -> tag 2 (kernel), 0x1508 -> tag 4 (output
 *     channel 4), 0x1110 -> tag 5 (input ch 5), 0x1128 -> tag 6 (input
 *     ch 6). Slot is just a patch index; slot 2/3 are legal (the section
 *     id namespace check at fw135 0x48ee0 applies to generic bufferIds,
 *     not slot values).
 *   - "legacy slot" rule (used by the 9 stage 1-4 fixtures):
 *     slot <= 1 -> tag 2, slot 2/3 -> refused, slot >= 4 -> base rule.
 *     The legacy rule ignores the base register for slot <= 1, which
 *     produces tag 2 even when the BAR-ref sits at src base 0x1110 (the
 *     real-div-scalar pattern). The fixtures encode that legacy output,
 *     so the C builder keeps emitting legacy refs for them.
 *
 * The firmware reads the operation record at call->recordIdx, so the
 * operation section holds ONE RECORD PER CALL. We therefore derive refs
 * PER TASK. If every task's refs are consistent across tasks (each slot
 * maps to one tag in the union), we emit the single-record model with
 * the union; otherwise one record per task. The legacy rule covers the
 * case where a fixture's byte-identity depends on slot-based tag
 * selection; the base-register rule covers the islands.
 *
 * PROVEN on hardware: the add program ran bit-exact with refs {4,5}
 * {5,4} {6,6} derived by the legacy rule (boot 8f468602). The base
 * rule is what Apple's emit-and-compare oracle produces for the
 * Parakeet islands and is what fw135 actually loads.
 */
/* Pick the smallest bound channel whose alloc >= reach, preferring exact
 * fit (alloc == reach). On ties (multiple channels whose alloc == reach
 * is achievable), the lower channel id wins. cwd->channels[i].size holds
 * the alloc; reach is in bytes. Returns the picked buffer_id on success
 * and writes it to *out_tag, or -1 with no write when no channel fits.
 * For src (dir=0) or dst (dir=1) selection only. */
static int pick_smallest_fit_channel(const struct ane_m2_model *m,
				     uint32_t dir, uint64_t reach,
				     uint32_t *out_tag)
{
	uint32_t best = 0xffffffffu;
	uint64_t best_size = UINT64_MAX;
	uint32_t n;

	for (n = 0; n < m->io_count; n++) {
		uint64_t s = m->io[n].size;

		if (m->io[n].dir != dir) {
			continue;
		}
		if (s < reach) {
			continue;
		}
		if (best == 0xffffffffu || s < best_size ||
		    (s == best_size && m->io[n].buffer_id < best)) {
			best = m->io[n].buffer_id;
			best_size = s;
		}
	}
	if (best == 0xffffffffu) {
		return -1;
	}
	*out_tag = best;
	return 0;
}

/* Return 0 and set *out_tag iff exactly one bound channel of direction `dir`
 * has alloc >= reach. Used by the uneven-tile pure-read fallback so we never
 * guess between multiple candidate input channels. */
static int pick_unique_fit_channel(const struct ane_m2_model *m,
				   uint32_t dir, uint64_t reach,
				   uint32_t *out_tag)
{
	uint32_t found = 0xffffffffu;
	uint32_t matches = 0;
	uint32_t n;

	for (n = 0; n < m->io_count; n++) {
		if (m->io[n].dir != dir) {
			continue;
		}
		if (m->io[n].size < reach) {
			continue;
		}
		found = m->io[n].buffer_id;
		matches++;
	}
	if (matches != 1) {
		return -1;
	}
	*out_tag = found;
	return 0;
}

static int input_channel_covers_offset(const struct ane_m2_model *m,
				       uint32_t bufid, uint32_t max_offset)
{
	uint32_t n;

	for (n = 0; n < m->io_count; n++) {
		if (m->io[n].dir == 0 && m->io[n].buffer_id == bufid) {
			return (uint64_t)max_offset < m->io[n].size;
		}
	}
	return 0;
}

/* Extents-fit BAR-ref role rule (the default; what the Parakeet
 * islands and H14 chains need). Picks each slot's tag from its
 * maximum observed offset across every task at that slot:
 *   - kdma refs at any slot: tag 2 (kernel base); the scratch merge
 *     later retags the slot to scratch_bufid when cross-task conflicts
 *     span only scratch-eligible registers (TileDMA dst + KernelDMA)
 *     and a prior task initialized the slot via TileDMA dst.
 *   - TileDMA dst refs: smallest output channel with
 *     alloc > max_offset_dst (strictly covering max_offset_dst); falls
 *     back to scratch_bufid only when scratch is enabled and a later
 *     task reads the slot (slot_scratch_init).
 *   - TileDMA srcA / srcB refs at slot <= 1: tag 2 (kernel base -- the
 *     real-div-scalar and rms fixtures encode constants in the kernel
 *     section via src slot 1; keeping the legacy rule here makes stages
 *     1-4 + rms-c2048-gamma byte-identical).
 *   - TileDMA srcA / srcB refs at slot >= 2:
 *     - multi-srcA matmul slots map by ascending srcA rank to
 *       ch(5 + rank) with strict max_offset_src < alloc checks;
 *     - pure-read slots (!slot_is_dst) require a UNIQUE bound input
 *       channel strictly covering max_offset_src (never scratch);
 *     - read-after-write slots (slot_is_dst) pick the smallest bound
 *       input channel strictly covering max_offset_src, or merge to
 *       scratch_bufid when enabled and write-before-read holds. */
static int bar_ref_tag_extents(uint32_t addr, uint32_t slot,
			       uint32_t max_offset_dst,
			       uint32_t max_offset_src,
			       int is_matmul,
			       uint32_t srcA_count,
			       uint32_t srcA_rank,
			       int slot_is_dst,
			       int slot_scratch_init,
			       uint32_t scratch_bufid,
			       const struct ane_m2_model *m, uint32_t *tag)
{
	if (addr >= TD_KDMA_LO && addr < TD_KDMA_HI) {
		*tag = 2;
		return 0;
	}
	if (addr == TD_DST) {
		/* Output binding: require an output channel that strictly
		 * covers max_offset_dst (max_offset_dst < output_size). If
		 * none covers it, fall back to scratch only when scratch is
		 * enabled and a later task reads this slot as an intermediate
		 * surface (slot_scratch_init); a dst-only final output slot
		 * fails closed rather than silently discarding into scratch. */
		if (pick_smallest_fit_channel(m, 1,
					      (uint64_t)max_offset_dst + 1ull,
					      tag) < 0) {
			if (scratch_bufid != 0 && slot_scratch_init) {
				*tag = scratch_bufid;
				return 0;
			}
			return fail("BAR-ref dst slot has no bound output "
				    "channel covering its offset");
		}
		return 0;
	}
	if (addr == TD_SRC_A || addr == TD_SRC_B) {
		if (slot <= 1) {
			*tag = 2;
			return 0;
		}
		/* Multi-srcA binding (srcA_count >= 2): pure-input TD_SRC_A
		 * slots map in ascending slot-rank order onto ch(5 + rank)
		 * rather than by slot number directly. This preserves the
		 * bmm islands' identity (srcA {5,6} -> rank 0,1 -> ch5,ch6
		 * for c-pv, a-kt, and a-attn-p1, where extents-fit would
		 * confuse inputs of differing alloc) and also binds H14
		 * broadcast binary programs (srcA {4,6} -> rank 0,1 ->
		 * ch5,ch6 instead of misrouting slot 4 to output ch4). A
		 * srcA slot that also carries a TD_DST ref has srcA_rank ==
		 * UINT32_MAX and falls through to the scratch check below. */
		if (is_matmul) {
			if (srcA_rank != UINT32_MAX) {
				uint32_t candidate = 5u + srcA_rank;

				if (!input_channel_covers_offset(
					    m, candidate, max_offset_src)) {
					return fail("BAR-ref ranked src "
						    "register's offset "
						    "overflows its bound "
						    "input channel");
				}
				*tag = candidate;
				return 0;
			}
			if (addr == TD_SRC_B && !slot_is_dst) {
				if ((uint32_t)slot < 5u + srcA_count) {
					return fail("BAR-ref matmul srcB "
						    "slot aliases a ranked "
						    "srcA input channel");
				}
				if (!input_channel_covers_offset(
					    m, (uint32_t)slot,
					    max_offset_src)) {
					return fail("BAR-ref matmul srcB "
						    "register's offset "
						    "overflows its bound "
						    "input channel");
				}
				*tag = (uint32_t)slot;
				return 0;
			}
		}
		/* Pure-read slot (!slot_is_dst): never written by any task
		 * and cannot live in scratch. Accept only when a unique bound
		 * input channel strictly covers max_offset_src (handles both
		 * single-offset and unevenly tiled multi-task reads such as
		 * H14 layer_norm->matmul), failing closed if zero or multiple
		 * channels qualify. */
		if (!slot_is_dst) {
			if (pick_unique_fit_channel(
				    m, 0, (uint64_t)max_offset_src + 1ull,
				    tag) == 0) {
				return 0;
			}
			return fail("BAR-ref pure-read src register has no "
				    "unique bound input channel covering "
				    "its offset");
		}
		/* Read-after-write slot (written via TD_DST in an earlier
		 * task before the first src read): the surface is cross-task
		 * scratch (conv chains and multi-task islands keep per-layer
		 * activations there). Merge to scratch when enabled; the
		 * union step sizes the BO from the BAR-ref extents at this
		 * slot. */
		if (slot_scratch_init && scratch_bufid != 0) {
			*tag = scratch_bufid;
			return 0;
		}
		return fail("BAR-ref src register's slot requires scratch "
			    "merge (read-after-write) which is disabled or "
			    "uninitialized");
	}
	if (addr == 0x1120 || addr == 0x1124 || addr == 0x112c) {
		return fail("BAR-ref record sits between the two known source "
			    "bases; its surface is not identified");
	}
	return fail("BAR-ref record outside the known register roles (sources "
		    "0x1110/0x1128, destination 0x1508, KernelDMA "
		    "0x1900..0x19ff)");
}

/* Legacy slot-based rule: returns 0 on success, -EINVAL on a "slot 2/3
 * at src base" refusal. The legacy rule was the only one the C builder
 * used before islands; it is preserved here so the nine stage 1-4
 * fixtures stay byte-identical. */
static int bar_ref_tag_legacy(uint32_t addr, uint32_t slot, uint32_t *tag)
{
	if (addr >= TD_KDMA_LO && addr < TD_KDMA_HI) {
		*tag = 2;
		return 0;
	}
	if (addr == TD_DST) {
		*tag = 4;
		return 0;
	}
	if (addr == TD_SRC_A || addr == TD_SRC_B) {
		if (slot <= 1) {
			*tag = 2;
			return 0;
		}
		if (slot <= 3) {
			return fail("BAR slot 2/3 on a TileDMA source base "
				    "collides with the section-tag namespace");
		}
		*tag = addr == TD_SRC_A ? 5 : 6;
		return 0;
	}
	if (addr == 0x1120 || addr == 0x1124 || addr == 0x112c) {
		return fail("BAR-ref record sits between the two known source "
			    "bases; its surface is not identified");
	}
	return fail("BAR-ref record outside the known register roles (sources "
		    "0x1110/0x1128, destination 0x1508, KernelDMA "
		    "0x1900..0x19ff)");
}

/* A BAR ref is "scratch-eligible" when its register is the TileDMA dst
 * base (the head task writes scratch here) or any KernelDMA register
 * (later tasks read scratch here). TileDMA srcA/srcB refs (0x1110/0x1128)
 * at the same slot are also scratch-eligible when the slot's HEAD-task
 * ref names the dst or kdma register: the head task establishes the
 * channel IOVA via its BAR ref, and the later tasks' src reads at the
 * same slot read from that same channel. The single-record BAR walk
 * writes the slot's IOVA once; all tasks at the slot see it.
 *
 * The Parakeet select-runtime fixture's slot 3 is the canonical case:
 * task 0's TD_DST establishes the slot, task 1/3/4's TD_SRC_A +
 * TD_SRC_B and task 1/3's TD_DST read from it. Without the
 * TileDMA-src carve-out the merge refused and select-runtime could
 * not build. */
static int scratch_eligible_addr(uint32_t addr)
{
	if (addr == TD_DST) {
		return 1;
	}
	if (addr >= TD_KDMA_LO && addr < TD_KDMA_HI) {
		return 1;
	}
	if (addr == TD_SRC_A || addr == TD_SRC_B) {
		return 1;
	}
	return 0;
}

/* Walk the dense BAR-ref records of one task and return the {slot, tag}
 * pairs (deduped within the task; same {slot, tag} emitted by the
 * clip-low/clip-high constant-row pattern collapses to one entry). The
 * caller owns the output array. Returns 0 and writes *count, or -EINVAL.
 * `legacy` selects between the legacy slot-based rule (true) and the
 * extents rule (false; what the Parakeet islands need). The extents rule
 * consults slot_max_offset_dst[] for dst BAR refs and slot_max_offset_src[]
 * for src BAR refs. The precomputed slot_rank[] array gives the rank of
 * each srcA/srcB slot among all slots of the same register class in
 * the program (sorted ascending): srcA slots {5, 6} -> rank[5]=0,
 * rank[6]=1. dst and kdma slots' entries are unused.
 *
 * `blend_mode` selects the blend-pipeline input rank (see derive_refs):
 * the compiler's select lowering expands the bool mask in a solo srcA
 * read and blends the two fp16 operands through srcB slots that NUMBER
 * BELOW the srcA slot. When set, slot_rank_blend[] holds the final
 * channel tag for every input slot > 1 and is used verbatim. */
static int refs_of_task(const uint8_t *tp, uint32_t words,
			struct ane_m2_ref *out, uint32_t *count,
			int legacy, const struct ane_m2_model *m,
			const uint32_t slot_max_offset_dst[0x40],
			const uint32_t slot_max_offset_src[0x40],
			const uint32_t slot_rank_srcA[0x40],
			const uint32_t slot_rank_blend[0x40],
			const uint8_t slot_has_dst[0x40],
			const uint8_t slot_scratch_init[0x40],
			uint32_t in_channels,
			uint32_t srcA_count,
			int blend_mode,
			int is_matmul,
			uint32_t scratch_bufid)
{
	uint32_t idx = 8;
	uint32_t n = 0;

	if ((le32(tp + 28) & 3u) == 3u) {
		idx = 9; /* an extra header word precedes the records */
	}
	while (idx < words) {
		uint32_t h = le32(tp + idx * 4);
		uint32_t rec_count;
		uint32_t slot;
		uint32_t tag;
		uint32_t addr;
		uint32_t p0;
		uint32_t i;
		int err;

		if (h & 0x80000000u) {
			rec_count = 1 + (uint32_t)__builtin_popcount(
					      (h >> 15) & 0xffffu);
		} else {
			rec_count = ((h >> 15) & 0x3fu) + 1;
		}
		if (idx + 1 + rec_count > words) {
			return fail("record declares more payload words than "
				    "its task holds");
		}
		if (!(h & 0x80000000u) && (h & 0x20000000u)) {
			if (h & 0x10000000u) {
				return fail("BAR-ref header has bit 28 set; "
					    "the slot field width (28:23 vs "
					    "27:23) is not decided by any "
					    "decoded case");
			}
			slot = (h >> 23) & 0x3fu;
			addr = (h & 0x7fffu) * 4;
			p0 = le32(tp + (idx + 1) * 4);
			if (!legacy && blend_mode &&
			    (addr == TD_SRC_A || addr == TD_SRC_B) &&
			    slot > 1 &&
			    slot_rank_blend[slot] != UINT32_MAX) {
				/* Pure input slots take the blend rank. */
				if (!input_channel_covers_offset(
					    m, slot_rank_blend[slot],
					    slot_max_offset_src[slot])) {
					return fail("BAR-ref blend src "
						    "register's offset "
						    "overflows its bound "
						    "input channel");
				}
				tag = slot_rank_blend[slot];
				err = 0;
			} else if (!legacy && blend_mode &&
				   (addr == TD_SRC_A || addr == TD_SRC_B) &&
				   slot > 1) {
				/* The only unmapped src slots in a blend
				 * program are those written via TileDMA dst
				 * in an earlier task (select-runtime slot
				 * 3): the scratch surface. The dst refs
				 * already resolved the slot to scratch
				 * via the extents rule; the src reads
				 * name the same buffer. */
				if (!slot_scratch_init[slot] ||
				    scratch_bufid == 0) {
					return fail("blend-program scratch "
						    "slot read without prior "
						    "write or with scratch "
						    "disabled");
				}
				tag = scratch_bufid;
				err = 0;
			} else if (!legacy &&
				   (is_matmul || blend_mode ||
				    addr == TD_DST ||
				    ((addr == TD_SRC_A || addr == TD_SRC_B) &&
				     (((slot == 2 || slot == 3) &&
				       slot_has_dst[slot]) ||
				      (slot > 1 && !slot_has_dst[slot] &&
				       in_channels == 1))))) {
				/* Conv chains bind srcA slots 2/3 (MobileNet
				 * H14 linked and ring: single input or
				 * read-after-write scratch), which the legacy
				 * rule refuses ("BAR slot 2/3 ... collides
				 * with the section-tag namespace"). Single-
				 * input multi-task chains (e.g. H14
				 * layer_norm->matmul) also reuse their sole
				 * input BAR slot across TD_SRC_A and TD_SRC_B
				 * (or read via TD_SRC_B alone), where the
				 * legacy rule would emit tag 6 for TD_SRC_B.
				 * Routing TD_DST here on all non-legacy
				 * programs also enforces max_offset_dst <
				 * output_size uniformly. Restricting pure-read
				 * src routing here to in_channels == 1
				 * prevents multi-input programs from aliasing
				 * pure-read slot 2/3 onto another input
				 * channel while keeping stage 1-4 fixtures
				 * byte-identical. */
				err = bar_ref_tag_extents(addr, slot,
						slot_max_offset_dst[slot],
						slot_max_offset_src[slot],
						is_matmul,
						srcA_count,
						slot_rank_srcA[slot],
						slot_has_dst[slot],
						slot_scratch_init[slot],
						scratch_bufid, m, &tag);
			} else {
				err = bar_ref_tag_legacy(addr, slot, &tag);
			}
			if (err) {
				return err;
			}
			for (i = 0; i < n; i++) {
				if (out[i].slot == slot) {
					if (out[i].tag == tag) {
						break;
					}
					if (scratch_bufid != 0 &&
					    slot_scratch_init[slot] &&
					    scratch_eligible_addr(out[i].addr) &&
					    scratch_eligible_addr(addr)) {
						out[i].tag = scratch_bufid;
						break;
					}
					return fail("same-task BAR slot "
						    "conflict across "
						    "incompatible register "
						    "tags");
				}
			}
			if (i == n) {
				if (n == ANE_M2_MAX_BINDS) {
					return fail("more refs in one "
						    "task than the "
						    "model holds");
				}
				out[n].slot = slot;
				out[n].tag = tag;
				out[n].addr = addr;
				out[n].payload0 = p0;
				n++;
			}
		}
		idx += 1 + rec_count;
	}
	*count = n;
	return 0;
}

/* Walk every record of every task and write the per-call ref set into
 * `model`. The firmware reads ONE operation record per call and writes
 * a global 61-slot BAR patch table (fw135 pushToHWDirect 0x44c98-0x44ea0,
 * netDesc+0xC zero-filled at 0x44e58-0x44ea4); there is no per-task BAR
 * walk in pushToHWDirect or RunProcInternal (0x42244). Multi-task
 * programs MUST therefore use globally-unique slot numbers across all
 * tasks. A cross-task slot conflict (two tasks mapping the same slot to
 * different tags) would let the LAST pair win for the whole call and
 * bind the wrong surface for the losing task.
 *
 * When `scratch_bufid` is non-zero, a cross-task conflict that ONLY
 * spans scratch-eligible registers (TileDMA dst + KernelDMA) is
 * RESOLVED by retagging the slot to scratch_bufid; the host allocates
 * a scratch BO and binds it (see ane_m2_program_build). When
 * scratch_bufid == 0 (the stage 1-4 byte-identity path), any
 * cross-task conflict refuses.
 *
 * The 9 stage 1-4 fixtures (add, mul, relu, add-scalar, mul-scalar,
 * real-div-scalar, clip-low, clip-high, matvec) and rms-c2048-gamma
 * all satisfy global-unique slots under the legacy rule; rms has slot 1
 * reused with tag 2 (legacy) and tag 6 (base) — the legacy rule
 * resolves it without conflict and keeps byte-identity. The Parakeet
 * island ANECs (island-c-pv, a-kt, a-attn-p1, b-select-runtime,
 * rms-c2048-gamma under the base rule) collide on slots 1, 3 or 7
 * across tasks; with scratch_bufid != 0 the scratch-eligible subset
 * (slot 3 for c-pv / a-kt / a-attn-p1) merges to scratch. Slots whose
 * mix includes a non-scratch-eligible register (e.g., b-select-runtime
 * slot 3 mixes dst + srcA) refuse.
 *
 * *scratch_used_out is set to 1 when at least one cross-task conflict
 * was merged to scratch_bufid, 0 otherwise. The caller reads this to
 * decide whether to add a scratch BO and generic entry. */
/* Collect distinct per-slot BAR-ref offsets and compute the minimum positive
 * gap between sorted unique payloads. Handles duplicates and non-monotonic
 * task offset orderings cleanly. */
static int derive_refs(const uint8_t *stream, const struct ane_task *tasks,
		       uint32_t ntasks, struct ane_m2_model *m, int legacy,
		       uint32_t scratch_bufid, int *scratch_used_out)
{
	uint32_t union_tag[0x40];
	uint32_t union_slots[0x40];
	uint32_t union_addr_any[0x40]; /* first ref's addr at slot (informational) */
	uint32_t union_count = 0;
	uint32_t slot_max_offset_dst[0x40];
	uint32_t slot_max_offset_src[0x40];
	uint8_t slot_has_dst[0x40];
	uint8_t slot_scratch_init[0x40];
	uint32_t slot_first_dst_task[0x40];
	uint32_t slot_first_src_task[0x40];
	uint8_t slot_seen_srcA[0x40];
	uint8_t slot_seen_srcB[0x40];
	uint32_t in_channels = 0;
	uint32_t slot_rank_srcA[0x40];
	uint32_t slot_rank_blend[0x40];
	uint32_t srcA_slots[0x40];
	uint32_t srcB_only_slots[0x40];
	uint32_t srcA_count;
	uint32_t srcB_only_count;
	uint32_t n_unique;
	uint32_t t;
	uint32_t i;
	int is_matmul;
	int blend_mode;
	int scratch_used = 0;

	*scratch_used_out = 0;
	for (i = 0; i < 0x40; i++) {
		union_tag[i] = 0xffffffffu;
		slot_max_offset_dst[i] = 0;
		slot_max_offset_src[i] = 0;
		slot_has_dst[i] = 0;
		slot_scratch_init[i] = 0;
		slot_first_dst_task[i] = UINT32_MAX;
		slot_first_src_task[i] = UINT32_MAX;
		slot_seen_srcA[i] = 0;
		slot_seen_srcB[i] = 0;
		slot_rank_srcA[i] = UINT32_MAX;
		slot_rank_blend[i] = UINT32_MAX;
	}
	for (i = 0; i < m->io_count; i++) {
		if (m->io[i].dir == 0) {
			in_channels++;
		}
	}
	/* Pass 1: scan BAR-ref records (without deciding tags) and
	 * compute the per-(slot, register class) max payload[0], and
	 * collect the unique srcA/srcB slots. The dst rule uses the
	 * dst-only max, the src rule uses the src-only max; kdma
	 * doesn't feed either rule (its tag is fixed). The slot
	 * collection drives the per-slot rank passed to refs_of_task:
	 * slot rank r = the slot's ascending position within its
	 * register class. The rank maps to MIL input r, which the
	 * H14 channel contract places at ch(5+r) for non-matmul and
	 * at ch(5+(n-1-r)) for the matmul encoders that swap. */
	srcA_count = 0;
	srcB_only_count = 0;
	for (t = 0; t < ntasks; t++) {
		const uint8_t *tp = stream + tasks[t].off;
		uint32_t words = tasks[t].words;
		uint32_t idx = 8;

		if ((le32(tp + 28) & 3u) == 3u) {
			idx = 9;
		}
		while (idx < words) {
			uint32_t h = le32(tp + idx * 4);
			uint32_t rec_count;
			uint32_t slot;
			uint32_t addr;
			uint32_t p0;

			if (h & 0x80000000u) {
				rec_count = 1 +
					(uint32_t)__builtin_popcount(
						      (h >> 15) & 0xffffu);
			} else {
				rec_count = ((h >> 15) & 0x3fu) + 1;
			}
			if (idx + 1 + rec_count > words) {
				return fail("record declares more payload "
					    "words than its task holds");
			}
			if (!(h & 0x80000000u) && (h & 0x20000000u)) {
				if (h & 0x10000000u) {
					return fail("BAR-ref header has bit "
						    "28 set; the slot field "
						    "width (28:23 vs 27:23) "
						    "is not decided by any "
						    "decoded case");
				}
				slot = (h >> 23) & 0x3fu;
				addr = (h & 0x7fffu) * 4;
				p0 = le32(tp + (idx + 1) * 4);
				if (addr == TD_DST) {
					slot_has_dst[slot] = 1;
					if (slot_first_dst_task[slot] ==
					    UINT32_MAX) {
						slot_first_dst_task[slot] = t;
					}
					if (p0 >
					    slot_max_offset_dst[slot]) {
						slot_max_offset_dst[slot] = p0;
					}
				} else if (addr == TD_SRC_A) {
					if (slot_first_src_task[slot] ==
					    UINT32_MAX) {
						slot_first_src_task[slot] = t;
					}
					if (p0 >
					    slot_max_offset_src[slot]) {
						slot_max_offset_src[slot] = p0;
					}
					slot_seen_srcA[slot] = 1;
				} else if (addr == TD_SRC_B) {
					if (slot_first_src_task[slot] ==
					    UINT32_MAX) {
						slot_first_src_task[slot] = t;
					}
					if (p0 >
					    slot_max_offset_src[slot]) {
						slot_max_offset_src[slot] = p0;
					}
					slot_seen_srcB[slot] = 1;
				} else if (addr >= TD_KDMA_LO &&
					   addr < TD_KDMA_HI) {
					if (slot_first_src_task[slot] ==
					    UINT32_MAX) {
						slot_first_src_task[slot] = t;
					}
				}
			}
			idx += 1 + rec_count;
		}
	}
	for (i = 0; i < 0x40; i++) {
		if (slot_first_dst_task[i] != UINT32_MAX &&
		    slot_first_src_task[i] != UINT32_MAX &&
		    slot_first_dst_task[i] < slot_first_src_task[i]) {
			slot_scratch_init[i] = 1;
		}
	}
	/* Collect pure-input srcA and srcB-only slots (> 1, never written
	 * via TileDMA dst in any task) in ascending slot order and assign
	 * srcA ranks 0, 1, ... */
	for (i = 2; i < 0x40; i++) {
		if (slot_seen_srcA[i] && !slot_has_dst[i]) {
			slot_rank_srcA[i] = srcA_count;
			srcA_slots[srcA_count++] = i;
		}
		if (slot_seen_srcB[i] && !slot_seen_srcA[i] &&
		    !slot_has_dst[i]) {
			srcB_only_slots[srcB_only_count++] = i;
		}
	}
	/* Matmul detection: a program is matmul if it uses >= 2 pure srcA
	 * slots (the bmm islands: srcA {5,6}). Evaluated before blend
	 * detection so multi-srcA matmul programs with a srcB-only slot
	 * numbered below the highest srcA slot stay on the matmul path. */
	is_matmul = (srcA_count >= 2) ? 1 : 0;
	/* Blend-pipeline detection + input rank. The H14 select lowering
	 * (proven structurally on island-b-select-runtime and
	 * island-b-select-constfill, whose 5-task shapes are identical)
	 * is: task 0 SOLO-reads the bool cond through ONE srcA slot and
	 * expands it to a mask; tasks 1/3 blend the two fp16 operands
	 * through srcB slots; task 4 mixes the two blend results. The
	 * constfill form bakes operand a as 0xfc00 constants in the
	 * kernel surface and reads them via a slot<=1 srcB (tag 2), so
	 * the cross-program correspondence is: t1-srcB = operand a
	 * (runtime slot 5 -> ch5), t3-srcB = operand b (runtime slot 4
	 * -> ch6), t0-solo-srcA = cond (runtime slot 6 -> ch7).
	 *
	 * Observable structural signature: non-matmul (solo srcA slot) with
	 * some srcB-only slot numbers sitting BELOW that srcA slot number
	 * (the mask expansion slot is emitted after the operand slots).
	 * Gating on !is_matmul and excluding slots shared with srcA ensures
	 * multi-srcA matmul programs stay on the matmul path and never
	 * double-rank a slot. Everything proven so far has the opposite
	 * arrangement -- add/mul emit srcA slot 4 below srcB slot 6, the
	 * bmm islands use srcA slots {5,6} only -- so this branch leaves
	 * them (and their bytes) untouched. Slots <= 1 are the kernel-base
	 * convention (tag 2), never inputs, and are excluded from the rank.
	 *
	 * Rank: srcB-only slots DESCENDING take ch5, ch6, ...; srcA slots
	 * ascending continue from there. For select-runtime
	 * (srcB {4,5}, srcA {6}): slot5 -> ch5(a), slot4 -> ch6(b),
	 * slot6 -> ch7(cond). For constfill (srcB {4}, srcA {5}):
	 * slot4 -> ch5(b), slot5 -> ch6(cond). */
	blend_mode = 0;
	if (!is_matmul) {
		uint32_t srcB_lo = UINT32_MAX;
		uint32_t srcA_hi = 0;
		uint32_t rank;

		for (i = 0; i < srcB_only_count; i++) {
			if (srcB_only_slots[i] > 1 &&
			    srcB_only_slots[i] < srcB_lo) {
				srcB_lo = srcB_only_slots[i];
			}
		}
		for (i = 0; i < srcA_count; i++) {
			if (srcA_slots[i] > srcA_hi) {
				srcA_hi = srcA_slots[i];
			}
		}
		if (srcB_lo != UINT32_MAX && srcA_hi != 0 && srcB_lo < srcA_hi) {
			blend_mode = 1;
			rank = 0;
			for (i = srcB_only_count; i-- > 0;) {
				if (srcB_only_slots[i] > 1) {
					slot_rank_blend[srcB_only_slots[i]] =
						5 + rank;
					rank++;
				}
			}
			for (i = 0; i < srcA_count; i++) {
				slot_rank_blend[srcA_slots[i]] = 5 + rank;
				rank++;
			}
		}
	}
	/* Pass 2: per task, derive refs using the rule chosen by
	 * `legacy`. legacy=1 calls bar_ref_tag_legacy; legacy=0 calls
	 * bar_ref_tag_extents with slot_max_offset[] already known.
	 * After each task we union the per-slot tags; a cross-task
	 * conflict on a scratch-eligible slot merges to scratch_bufid. */
	for (t = 0; t < ntasks; t++) {
		const uint8_t *tp = stream + tasks[t].off;
		struct ane_m2_ref *task_refs = m->call_refs[t];
		uint32_t n;
		int err;

		err = refs_of_task(tp, tasks[t].words, task_refs, &n, legacy, m,
				  slot_max_offset_dst, slot_max_offset_src,
				  slot_rank_srcA, slot_rank_blend,
				  slot_has_dst, slot_scratch_init,
				  in_channels, srcA_count, blend_mode,
				  is_matmul, scratch_bufid);
		if (err) {
			return err;
		}
		m->call_ref_count[t] = n;
		for (i = 0; i < n; i++) {
			uint32_t s = task_refs[i].slot;

			if (union_tag[s] == 0xffffffffu) {
				union_tag[s] = task_refs[i].tag;
				union_addr_any[s] = task_refs[i].addr;
				union_slots[union_count++] = s;
				continue;
			}
			if (union_tag[s] == task_refs[i].tag) {
				continue;
			}
			/* Cross-task conflict: try scratch merge when
			 * scratch_bufid is enabled and the slot is written
			 * by a TD_DST ref in a task strictly earlier than
			 * any TD_SRC_A/B read of that slot. A pure-read or
			 * read-before-write slot cannot safely be retagged
			 * to an uninitialized scratch buffer. */
			if (scratch_bufid != 0) {
				uint32_t prev_addr = union_addr_any[s];
				uint32_t cur_addr = task_refs[i].addr;
				if (!slot_scratch_init[s] ||
				    !scratch_eligible_addr(prev_addr) ||
				    !scratch_eligible_addr(cur_addr)) {
					/* The mixed ref is a non-scratch
					 * channel base; cannot merge to
					 * scratch. Refuse. */
					char buf[512];

					snprintf(buf, sizeof(buf),
						 "task %u: BAR slot %u has a "
						 "non-mergeable mix (refs at "
						 "%#x and %#x are not both "
						 "TileDMA dst or KernelDMA); "
						 "scratch merge is unsafe",
						 (unsigned)t, (unsigned)s,
						 (unsigned)prev_addr,
						 (unsigned)cur_addr);
					return fail(buf);
				}
				union_tag[s] = scratch_bufid;
				scratch_used = 1;
				continue;
			}
			/* Scratch disabled: refuse with the cross-task
			 * diagnostic (mirrors tools/h14_sections.py so
			 * the lab tool and the C builder stay in sync). */
			{
				char buf[512];

				snprintf(buf, sizeof(buf),
					 "task %u: BAR slot %u resolves "
					 "to tag %u here and tag %u in an "
					 "earlier task; fw135 0x44c98 "
					 "pushToHWDirect has no per-task "
					 "BAR walk and the 61-slot patch "
					 "table at netDesc+0xC is global "
					 "per call (0x44e58-0x44ea4), so "
					 "this slot must be unique across "
					 "the whole program",
					 (unsigned)t, (unsigned)s,
					 (unsigned)task_refs[i].tag,
					 (unsigned)union_tag[s]);
				return fail(buf);
			}
		}
	}
	/* Encode the union {slot, tag} in a stable ascending-slot order
	 * (the proven add emission order; the lab Python tool sorts the
	 * same way). */
	n_unique = 0;
	for (i = 0; i < union_count; i++) {
		uint32_t s = union_slots[i];

		if (n_unique == ANE_M2_MAX_BINDS) {
			return fail("more union refs than the model holds");
		}
		m->call_refs[0][n_unique].slot = s;
		m->call_refs[0][n_unique].tag = union_tag[s];
		n_unique++;
	}
	for (i = 1; i < n_unique; i++) {
		uint32_t j = i;
		while (j > 0 &&
		       m->call_refs[0][j - 1].slot >
		       m->call_refs[0][j].slot) {
			struct ane_m2_ref tmp = m->call_refs[0][j - 1];

			m->call_refs[0][j - 1] = m->call_refs[0][j];
			m->call_refs[0][j] = tmp;
			j--;
		}
	}
	m->call_ref_count[0] = n_unique;
	for (t = 1; t < ntasks; t++) {
		m->call_ref_count[t] = 0;
	}
	/* Each ref must name either the kernel section (tag 2), the
	 * scratch buffer (when scratch merge fired), or one of the bound
	 * channels; tag 3 (text/descriptor) is never a ref's tag because
	 * no H14 ANEC reads through the descriptor section. */
	{
		uint32_t n = m->call_ref_count[0];
		struct ane_m2_ref *r = m->call_refs[0];
		uint32_t scratch_slots = 0;

		for (i = 0; i < n; i++) {
			int known = r[i].tag == 2;
			uint32_t s;

			if (scratch_bufid != 0 && r[i].tag == scratch_bufid) {
				known = 1;
				scratch_used = 1;
				scratch_slots++;
				if (scratch_slots > 1) {
					return fail("multiple BAR slots "
						    "resolved to "
						    "scratch_bufid; only one "
						    "scratch slot is "
						    "supported");
				}
			}
			for (s = 0; s < m->io_count && !known; s++) {
				known = m->io[s].buffer_id == r[i].tag;
			}
			if (!known) {
				return fail("a ref names a tag outside the "
					    "kernel section, the scratch "
					    "buffer, and the bound channels");
			}
		}
	}
	m->calls = 1;
	*scratch_used_out = scratch_used;
	if (!m->call_ref_count[0]) {
		return fail("the task stream holds no BAR-ref record");
	}
	return 0;
}

/* Compute scratch BO bytes from BAR ref extents. The host must allocate a
 * scratch buffer large enough to hold every ref at the merged slot. The
 * extent field for a TileDMA dst / KernelDMA BAR ref is encoded in the
 * first payload word; we take the max across all tasks at the scratch
 * slot, add the program output_size, and round up to the 16 KiB tile
 * alignment. The guard page is added by the caller. */
static int scratch_size_bytes(const uint8_t *stream,
			      const struct ane_task *tasks, uint32_t ntasks,
			      uint32_t scratch_slot, uint64_t output_size,
			      uint64_t *scratch_size_out)
{
	uint64_t max_payload = 0;
	uint32_t t;
	uint64_t extent;

	for (t = 0; t < ntasks; t++) {
		const uint8_t *tp = stream + tasks[t].off;
		uint32_t words = tasks[t].words;
		uint32_t idx = 8;

		if ((le32(tp + 28) & 3u) == 3u) {
			idx = 9;
		}
		while (idx < words) {
			uint32_t h = le32(tp + idx * 4);
			uint32_t rec_count;

			if (h & 0x80000000u) {
				rec_count = 1 + (uint32_t)__builtin_popcount(
						      (h >> 15) & 0xffffu);
			} else {
				rec_count = ((h >> 15) & 0x3fu) + 1;
			}
			if (idx + 1 + rec_count > words) {
				return fail("record declares more payload "
					    "words than its task holds");
			}
			if (!(h & 0x80000000u) && (h & 0x20000000u)) {
				uint32_t slot = (h >> 23) & 0x3fu;
				uint32_t p0;

				if (slot == scratch_slot && rec_count >= 1) {
					p0 = le32(tp + (idx + 1) * 4);
					if (p0 > max_payload) {
						max_payload = p0;
					}
				}
			}
			idx += 1 + rec_count;
		}
	}
	/* extent = max_payload + output_size, rounded up to 16 KiB. */
	extent = max_payload + output_size;
	extent = (extent + 0x3fffu) & ~0x3fffull;
	*scratch_size_out = extent;
	return 0;
}

/*
 * tdprop deep walk, re-derived from the firmware checker (fw135 0x486a0):
 * stride is 0x30 when the first descriptor word has bit2 set, else 0x10;
 * each block's size is ((u16@[blk+2] & 0x7ff) << 2 + 0xf) & 0x3ff0; a zero
 * block word fails; when the first word has bit0 set, u32@[last+0x18] must
 * be 0. The segment's blockNbr is the walked block count (proven == 1 on
 * the fixture, where the Python builder hardcoded it).
 */
/* Read ANE_M2_SCRATCH and decide whether to enable the scratch merge.
 * The merge uses bufferId 0x40 (above the channel-id range and not 2/3).
 *   "0" or negative disables the merge (refuse on conflict);
 *   positive numeric value enables and floors the scratch BO size;
 *   missing (unset) auto-enables for the island ANECs that need it.
 * The stages 1-4 + rms fixtures have no cross-task scratch-eligible
 * conflict, so they byte-identically build even with scratch_bufid != 0. */
static uint32_t scratch_bufid_from_env(void)
{
	const char *e = getenv("ANE_M2_SCRATCH");

	if (!e) {
		return ANE_M2_SCRATCH_BUFID;
	}
	while (*e && isspace((unsigned char)*e)) {
		e++;
	}
	if (*e == '\0' || *e == '-' || strtoull(e, NULL, 0) == 0) {
		return 0;
	}
	return ANE_M2_SCRATCH_BUFID;
}

/* Parse ANE_M2_OPREFS="slot:tag,slot:tag,..." into the union ref set,
 * overwriting whatever derive_refs left in call_refs[0]. Empty/absent
 * is a no-op. Returns 0 on success or -EINVAL (with a printed message)
 * on a malformed value. The parsed refs are sorted by slot in-place so
 * the operation-section emit order matches the proven add order. */
static int oprefs_apply(struct ane_m2_model *m)
{
	const char *prefs = getenv("ANE_M2_OPREFS");
	uint32_t n = 0;
	const char *p_local;

	if (!prefs || !prefs[0]) {
		return 0;
	}
	p_local = prefs;
	while (*p_local && n < ANE_M2_MAX_BINDS) {
		char *end;
		unsigned long slot = strtoul(p_local, &end, 0);
		unsigned long tag;

		if (*end != ':') {
			return fail("ANE_M2_OPREFS expects slot:tag pairs "
				    "separated by commas");
		}
		p_local = end + 1;
		tag = strtoul(p_local, &end, 0);
		if (end == p_local) {
			return fail("ANE_M2_OPREFS tag is not numeric");
		}
		if (slot > 0x3cu) {
			return fail("ANE_M2_OPREFS slot outside the 61-slot "
				    "BAR range");
		}
		if (tag > 0x3cu && (uint32_t)tag != 0x40u) {
			return fail("ANE_M2_OPREFS tag outside the 61-slot "
				    "BAR range (scratch_bufid 0x40 is "
				    "allowed when scratch is enabled)");
		}
		m->call_refs[0][n].slot = (uint32_t)slot;
		m->call_refs[0][n].tag = (uint32_t)tag;
		m->call_refs[0][n].addr = 0;
		m->call_refs[0][n].payload0 = 0;
		n++;
		p_local = (*end == ',') ? end + 1 : end;
	}
	if (n == 0) {
		return fail("ANE_M2_OPREFS produced no ref pairs");
	}
	/* Insertion sort by slot. */
	{
		uint32_t i;
		for (i = 1; i < n; i++) {
			struct ane_m2_ref tmp = m->call_refs[0][i];
			uint32_t j = i;
			while (j > 0 && m->call_refs[0][j - 1].slot > tmp.slot) {
				m->call_refs[0][j] = m->call_refs[0][j - 1];
				j--;
			}
			m->call_refs[0][j] = tmp;
		}
	}
	m->call_ref_count[0] = n;
	return 0;
}

static int tdprop_block_count(const uint8_t *desc, uint64_t size)
{
	uint32_t w0;
	uint64_t stride, cur, last = 0;
	int walked = 0;
	if (size < sizeof(w0))
		return fail("tdprop header is truncated");
	w0 = le32(desc);
	stride = (w0 & 4) ? 0x30 : 0x10;
	cur = stride;

	while (cur < size) {
		uint32_t blk;
		if (size - cur < 4)
			return fail("tdprop block header is truncated");
		blk = le16(desc + cur + 2) & 0x7ff;

		last = cur;
		if (!blk) {
			return fail("tdprop walk hit a zero block word");
		}
		cur += ((blk << 2) + 0xf) & 0x3ff0;
		walked++;
	}
	if ((w0 & 1) && size > stride) {
		if (size - last < 0x1c)
			return fail("tdprop tail word is truncated");
		if (le32(desc + last + 0x18))
			return fail("tdprop tail word not zero");
	}
	return walked;
}

/* Generic, operation, procedure and tdprop sections of a built model.
 * Both builders emit them the same way; they differ only in how the io
 * table and the ref set are chosen. */
static int emit_io_sections(const struct ane_m2_model *model,
			    struct ane_m2_sections *secs,
			    const uint8_t *desc, uint64_t tsk_size)
{
	uint8_t *gen, *oper, *proc, *tdp;
	uint64_t gen_size;
	uint32_t k;
	int blocks;

	/* Generic section: 0x208-byte header + 0x30-byte entries. */
	gen_size = 0x208 + 0x30ULL * model->io_count;
	gen = sec_alloc(secs, ANE_M2_SEC_GENERIC, gen_size);
	if (!gen) {
		return -ENOMEM;
	}
	put_le32(gen + 0x00, 1);    /* magic (fw135 0x481fc) */
	put_le32(gen + 0x04, 0x10); /* version <= 0x10 (0x48208) */
	put_le32(gen + 0x204, model->io_count);
	for (k = 0; k < model->io_count; k++) {
		const struct ane_m2_io *io = &model->io[k];
		uint8_t *e = gen + 0x208 + 0x30ULL * k;
		uint32_t type_field;
		uint32_t dir_field;

		if (io->dir == 2) {
			/* Scratch: firmware treats it as input for BAR
			 * resolution; type 0 / dir 1 (input-side buffer).
			 * validateCall 0x48df8 only checks id!=2/3 and
			 * id uniqueness; the type byte is not consulted
			 * for BAR resolution. */
			type_field = 0;
			dir_field = 1;
		} else {
			type_field = io->dir;
			dir_field = io->dir ? 2 : 1;
		}
		put_le32(e + 0x00, 1); /* flags: present */
		put_le32(e + 0x04, io->buffer_id);
		put_le32(e + 0x08, type_field);
		put_le32(e + 0x10, dir_field);
		put_le64(e + 0x20, io->size);
		put_le32(e + 0x28, 0xffff); /* sentinel, mirrored from h14conv */
	}

	/* Operation section: u32 tot + N 0x40c-byte records. type 0 (kernel
	 * op) with tdCount 0 short-circuits the kernel-ref resolver
	 * (fw135 0x48904); refCount refs {slot, tag} at +0x10. The existing
	 * 9 stage 1-4 fixtures get N == 1 with the union of all per-task
	 * refs; the Parakeet island ANECs get N == taskCount (one record per
	 * call, refs specific to that call's task).
	 *
	 * PROVEN on hardware for N==1 (boot 8f468602: add, refs {4,5}{5,4}
	 * {6,6}). The N==taskCount form is INFERRED: the firmware reads
	 * call->recordIdx (fw135 0x44ea0 ldr w10, [x9, #0xc]!; cbz w10) and
	 * indexes into the operation section, so each call may pick its own
	 * record. The byte-identical match to the lab Python builder
	 * (which emits one record per task when refs differ across tasks)
	 * confirms the encoding. */
	oper = sec_alloc(secs, ANE_M2_SEC_OPERATION,
			 4 + 0x40cULL * model->calls);
	if (!oper) {
		return -ENOMEM;
	}
	put_le32(oper, model->calls);
	for (k = 0; k < model->calls; k++) {
		uint32_t n = model->call_ref_count[k];
		uint32_t j;
		uint8_t *rec = oper + 4 + 0x40cULL * k;

		put_le32(rec + 0x08, n);
		for (j = 0; j < n; j++) {
			put_le32(rec + 0x0c + 8ULL * j,
				 model->call_refs[k][j].slot);
			put_le32(rec + 0x0c + 8ULL * j + 4,
				 model->call_refs[k][j].tag);
		}
	}

	/* Procedure section: tot + {u64 offset, u64 size} + records. Content
	 * mirrors the h14conv procedure.bin (load-proven on hardware);
	 * record +4 = 3 is eCSneCmdProgramProcedureContentType_3, accepted
	 * by getProcedureCallType with {0,3,4} (fw135 0x5a04c region). No
	 * rule for other contents was derived, so it stays fixed. */
	proc = sec_alloc(secs, ANE_M2_SEC_PROCEDURE, 0x18 + 0x20);
	if (!proc) {
		return -ENOMEM;
	}
	put_le32(proc, 1);
	put_le64(proc + 0x08, 0x18);
	put_le64(proc + 0x10, 0x20);
	put_le32(proc + 0x18, 1);
	put_le32(proc + 0x1c, 3);
	put_le32(proc + 0x20, 0);
	put_le32(proc + 0x24, 0);
	put_le32(proc + 0x28, 1);
	put_le32(proc + 0x2c, 0);
	put_le32(proc + 0x30, 0xffffffff);
	put_le32(proc + 0x34, 4);

	/* tdprop: one segment covering the whole descriptor, blockNbr from
	 * the firmware block walk (fw135 0x486a0; the walked count must
	 * match, 0x48798). The 5-task Parakeet islands exercise this:
	 * each task is one block in the descriptor (stride 0x30 when
	 * the task header has bit 2 set, else 0x10); the walker counts
	 * them all and the segment's blockNbr must match. PROVEN by the
	 * byte-identical match to the lab Python builder. */
	blocks = tdprop_block_count(desc, tsk_size);
	if (blocks < 0) {
		return blocks;
	}
	if (!blocks) {
		return fail("tdprop walk found no block; the firmware deep "
			    "check would reject the descriptor");
	}
	tdp = sec_alloc(secs, ANE_M2_SEC_TDPROP, 40);
	if (!tdp) {
		return -ENOMEM;
	}
	put_le32(tdp, 1);
	put_le32(tdp + 0x08, 0); /* a */
	put_le32(tdp + 0x0c, (uint32_t)blocks);
	put_le64(tdp + 0x10, 0); /* segment offset */
	put_le64(tdp + 0x18, 0); /* pad */
	put_le64(tdp + 0x20, tsk_size);
	return 0;
}

/* Every dense BAR-ref record in the task stream must name a slot that
 * the ref set binds, at an offset inside the bound buffer (tag 2: the
 * kernel constant region; any other tag: its io record). The firmware
 * resolves a slot's IOVA only through the operation record, so an
 * unbound slot would send task DMA through an IOVA the host never
 * allocated. The second payload word of a two-word record is taken as
 * the high half, so any nonzero high word is refused. */
static int check_bound_slots(const uint8_t *desc, const struct ane_task *tasks,
			     uint32_t ntasks, const struct ane_m2_model *m,
			     uint64_t krn_size)
{
	uint32_t t;

	for (t = 0; t < ntasks; t++) {
		const uint8_t *tp = desc + tasks[t].off;
		uint32_t words = tasks[t].words;
		uint32_t idx = (le32(tp + 28) & 3u) == 3u ? 9 : 8;

		while (idx < words) {
			uint32_t h = le32(tp + idx * 4);
			uint32_t n = h & 0x80000000u
				? 1 + (uint32_t)__builtin_popcount(
					      (h >> 15) & 0xffffu)
				: ((h >> 15) & 0x3fu) + 1;
			uint32_t slot = (h >> 23) & 0x3fu;
			uint64_t off, size = 0;
			uint32_t r, i;
			int bound = 0;

			if (idx + 1 + n > words) {
				return fail("record declares more payload "
					    "words than its task holds");
			}
			if ((h & 0x80000000u) || !(h & 0x20000000u)) {
				idx += 1 + n;
				continue;
			}
			off = le32(tp + (idx + 1) * 4);
			if (n > 1) {
				off |= (uint64_t)le32(tp + (idx + 2) * 4) << 32;
			}
			for (r = 0; r < m->call_ref_count[0]; r++) {
				const struct ane_m2_ref *ref =
					&m->call_refs[0][r];

				if (ref->slot != slot) {
					continue;
				}
				bound = 1;
				size = ref->tag == 2 ? krn_size : 0;
				for (i = 0; i < m->io_count; i++) {
					if (m->io[i].buffer_id == ref->tag) {
						size = m->io[i].size;
					}
				}
			}
			if (!bound) {
				return fail("task-stream BAR slot has no "
					    "binding in the port table");
			}
			if (off >= size) {
				return fail("BAR-ref offset lies outside its "
					    "bound buffer");
			}
			idx += 1 + n;
		}
	}
	return 0;
}

/* Fill the kernel/descriptor/tdprop/procedure sections of an explicit
 * port table build. Shares the descriptor/task split and the kernel
 * constant-region copy with ane_m2_program_build(); the io table and
 * ref set are filled from `ports`. `model->io`, `model->io_count`, and
 * `model->call_refs[0]`/`call_ref_count[0]` are filled in. Returns 0 or
 * a negative error code. */
static int ane_m2_program_build_ports_inner(
	const void *anec, uint64_t anec_size,
	const struct ane_m2_port_spec *ports, uint32_t port_count,
	struct ane_m2_model *model, struct ane_m2_sections *secs)
{
	const uint8_t *d = anec;
	uint64_t payload, tsk_size, krn_size, const_off;
	uint32_t first_task, task_count, input_count, version;
	uint32_t counts[3] = { 0 };
	uint32_t dir;
	uint8_t *desc_buf;
	struct ane_task *tasks;
	uint32_t ntasks = 0;
	uint32_t k;
	uint32_t ref_count = 0;

	memset(secs, 0, sizeof(*secs));
	memset(model, 0, sizeof(*model));

	if (anec_size < ANEC_M2_HEADER_SIZE) {
		return fail("anec shorter than the H14 header layout");
	}
	payload = le64(d);
	first_task = le32(d + 0x08);
	task_count = le32(d + 0x0c);
	tsk_size = le64(d + 0x10);
	krn_size = le64(d + 0x18);
	input_count = le32(d + 0x20);
	version = le32(d + 0x24);

	if (payload != anec_size - ANEC_M2_HEADER_SIZE) {
		return fail("header payload size disagrees with file size");
	}
	if (version != 1) {
		return fail("anec header version word is not the emitted 1");
	}
	if (krn_size > payload) {
		return fail("constant region is larger than the payload");
	}
	const_off = payload - krn_size;
	if (const_off & 0x3f) {
		return fail("constant region is not 64-byte aligned");
	}
	if (tsk_size > const_off) {
		return fail("task stream reaches into the constant region");
	}

	/* Validate the port list: input_count inputs, at least one output,
	 * at most one scratch (bufferId 0x40, the derived build's scratch
	 * id); unique buffer_ids and slots. The kernel/text ids 2/3 are
	 * reserved section ids; slots 0 and 1 hold the text and the kernel
	 * constants. */
	for (k = 0; k < port_count; k++) {
		const struct ane_m2_port_spec *p = &ports[k];
		uint32_t j;

		if (!p->tile_bytes || (p->tile_bytes & 0x3fffull)) {
			return fail("port tile_bytes must be a positive "
				    "multiple of 0x4000");
		}
		if (p->dir > 2) {
			return fail("port dir must be 0 (input), 1 (output) "
				    "or 2 (scratch)");
		}
		if (p->dir == 2 ? p->buffer_id != ANE_M2_SCRATCH_BUFID
				: (p->buffer_id >= TILE_COUNT ||
				   p->buffer_id == 2 || p->buffer_id == 3)) {
			return fail("port buffer_id collides with a section "
				    "id or is out of range");
		}
		if (p->bar_slot < 2 || p->bar_slot > 0x3cu) {
			return fail("port bar_slot outside BAR slots 2..60");
		}
		for (j = 0; j < k; j++) {
			if (ports[j].buffer_id == p->buffer_id ||
			    ports[j].bar_slot == p->bar_slot) {
				return fail("two ports share a buffer_id or a "
					    "BAR slot");
			}
		}
		counts[p->dir]++;
	}
	if (counts[0] != input_count || !counts[1] || counts[2] > 1) {
		return fail("port table must have input_count inputs, at "
			    "least one output and at most one scratch");
	}

	/* io table: the inputs, then the outputs, each in caller order,
	 * then the scratch (the derived build's order). ane_m2_send/read
	 * index each direction by position; the firmware treats the order
	 * as opaque (it only checks id uniqueness and id!=2/3). */
	model->io_count = 0;
	model->scratch_io_index = UINT32_MAX;
	for (dir = 0; dir < 3; dir++) {
		for (k = 0; k < port_count; k++) {
			struct ane_m2_io *io;

			if (ports[k].dir != dir) {
				continue;
			}
			if (dir == 2) {
				model->scratch_io_index = model->io_count;
			}
			io = &model->io[model->io_count++];
			io->buffer_id = ports[k].buffer_id;
			io->dir = dir;
			io->size = ports[k].tile_bytes;
		}
	}

	/* Build the union ref set from the port table directly:
	 * exactly one {bar_slot, buffer_id} pair per port, sorted by
	 * bar_slot so the operation-section emit order is stable.
	 * For Qwen program 20 the known-good binding (see
	 * receipts/2026-09-30-t6021-qwen-chain/prog20-port-binding.md)
	 * is {1,2} (kernel constant) plus {4,5},{5,4},{6,6},{7,7}
	 * for the four io channels; we add the kernel pair here so
	 * the operation section covers the BAR walks emitted by the
	 * task stream at slot 1. */
	{
		struct ane_m2_ref tmp[ANE_M2_MAX_BINDS];
		uint32_t i = 0;

		/* Kernel constant slot (bar_slot 1 -> buffer_id 2). The
		 * kernels live inside the anec constant region; the
		 * firmware reads them through BAR slot 1 (tag 2). */
		tmp[i].slot = 1;
		tmp[i].tag = 2;
		tmp[i].addr = 0;
		tmp[i].payload0 = 0;
		i++;
		for (k = 0; k < port_count && i < ANE_M2_MAX_BINDS; k++) {
			tmp[i].slot = ports[k].bar_slot;
			tmp[i].tag = ports[k].buffer_id;
			tmp[i].addr = 0;
			tmp[i].payload0 = 0;
			i++;
		}
		ref_count = i;
		/* Insertion sort by slot (stable ascending order). */
		for (i = 1; i < ref_count; i++) {
			struct ane_m2_ref r = tmp[i];
			uint32_t j = i;
			while (j > 0 && tmp[j - 1].slot > r.slot) {
				tmp[j] = tmp[j - 1];
				j--;
			}
			tmp[j] = r;
		}
		for (i = 0; i < ref_count; i++) {
			model->call_refs[0][i] = tmp[i];
		}
		model->call_ref_count[0] = ref_count;
	}
	model->calls = 1;

	/* Descriptor section + kernel constant region, same as the
	 * legacy path. */
	if (tsk_size < FRAME_BYTES) {
		return fail("task stream is shorter than one frame");
	}
	desc_buf = sec_alloc(secs, ANE_M2_SEC_DESCRIPTOR, tsk_size);
	if (!desc_buf) {
		return -ENOMEM;
	}
	memcpy(desc_buf, d + ANEC_M2_HEADER_SIZE, tsk_size);
	for (k = 0; k < FRAME_BYTES; k++) {
		if (desc_buf[k]) {
			return fail("task frame not zero");
		}
	}
	/* One ref set covers every task on this path, so the task count is
	 * bounded only by the stream (Apple's whole Parakeet encoder for
	 * h14 has 3597 tasks); the list lives on the heap. A task is at
	 * least the 8-word header, so a larger header count is corrupt. */
	if (task_count > tsk_size / 32) {
		return fail("header taskCount exceeds what the task stream "
			    "holds");
	}
	tasks = calloc(task_count ? task_count : 1, sizeof(*tasks));
	if (!tasks) {
		return -ENOMEM;
	}
	{
		int err = split_h14_tasks(desc_buf, tsk_size, tasks,
					  task_count, &ntasks);

		if (!err && !ntasks) {
			err = fail("the task stream holds no task");
		}
		if (!err && ntasks != task_count) {
			err = fail("walked task count disagrees with the "
				   "header taskCount");
		}
		if (!err && first_task != tasks[0].words * 4) {
			err = fail("firstTaskBytes disagrees with the "
				   "walked first task");
		}
		if (!err) {
			err = check_bound_slots(desc_buf, tasks, ntasks, model,
						krn_size);
		}
		free(tasks);
		if (err) {
			return err;
		}
	}
	{
		uint8_t *kern = sec_alloc(secs, ANE_M2_SEC_KERNEL,
					 krn_size);
		if (!kern) {
			return -ENOMEM;
		}
		memcpy(kern, d + ANEC_M2_HEADER_SIZE + const_off, krn_size);
	}

	return emit_io_sections(model, secs, desc_buf, tsk_size);
}

int ane_m2_program_build_ports(const void *anec, uint64_t anec_size,
			       const struct ane_m2_port_spec *ports,
			       uint32_t port_count,
			       struct ane_m2_model *model,
			       struct ane_m2_sections *secs)
{
	int err;

	if (!ports || port_count == 0) {
		return fail("port list is empty");
	}
	if (port_count >= ANE_M2_MAX_BINDS) {
		return fail("port list and the kernel pair exceed "
			    "ANE_M2_MAX_BINDS");
	}
	err = ane_m2_program_build_ports_inner(anec, anec_size, ports,
					       port_count, model, secs);
	if (err) {
		ane_m2_sections_free(secs);
	}
	return err;
}

static int program_build(const void *anec, uint64_t anec_size,
			 struct ane_m2_model *model,
			 struct ane_m2_sections *secs)
{
	const uint8_t *d = anec;
	uint64_t payload, tsk_size, krn_size, const_off;
	uint32_t first_task, task_count, input_count, version, k;
	uint8_t *desc, *kern;
	struct ane_task tasks[ANE_M2_MAX_TASKS];
	uint32_t ntasks = 0;
	int err;

	memset(secs, 0, sizeof(*secs));
	memset(model, 0, sizeof(*model));

	if (anec_size < ANEC_M2_HEADER_SIZE) {
		return fail("anec shorter than the H14 header layout");
	}

	payload = le64(d);
	first_task = le32(d + 0x08);
	task_count = le32(d + 0x0c);
	tsk_size = le64(d + 0x10);
	krn_size = le64(d + 0x18);
	input_count = le32(d + 0x20);
	version = le32(d + 0x24);

	if (payload != anec_size - ANEC_M2_HEADER_SIZE) {
		return fail("header payload size disagrees with file size");
	}
	if (version != 1) {
		return fail("anec header version word is not the emitted 1");
	}
	/* PROVEN by the encoder parity suite (760/760 cases pass) for
	 * input_count in {1,2}: inputs map to ANEC channels 5+k in
	 * declaration order, output to channel 4. The 3-input case is
	 * INFERRED from the Parakeet select-8head island (channel 7 is
	 * the cond operand); no decoded fw site explicitly enumerates
	 * channel 7 as a runtime input, but the byte-identical match to
	 * the lab Python builder confirms the pattern. input_count > 3
	 * has no receipt; refuse rather than guess a channel 8+. */
	if (input_count < 1 || input_count > 3) {
		return fail("inputCount outside [1,3]");
	}
	if (krn_size > payload) {
		return fail("constant region is larger than the payload");
	}
	const_off = payload - krn_size;
	if (const_off & 0x3f) {
		return fail("constant region is not 64-byte aligned (the "
			    "encoder emits align_up(stream, 64))");
	}
	if (tsk_size > const_off) {
		return fail("task stream reaches into the constant region");
	}

	/* io table: H14 channel contract (H14Program.cpp:547-561, proven on
	 * hardware): output = channel 4, input k = channel 5+k. Emission
	 * order: inputs ascending, then the output. */
	model->io_count = input_count + 1;
	for (k = 0; k < model->io_count; k++) {
		struct ane_m2_io *io = &model->io[k];
		uint32_t b;
		uint32_t tiles;

		if (k < input_count) {
			b = 5 + k;
			io->dir = 0;
		} else {
			b = 4;
			io->dir = 1;
		}
		/* The call checker rejects io ids equal to the kernel/text
		 * section ids 2/3 (fw135 0x48ee0-0x48f10); ids >= 5 cannot
		 * hit them, but stay explicit. */
		if (b >= TILE_COUNT || b == 2 || b == 3) {
			return fail("io channel id collides with a section id");
		}
		/* Entry size = the channel allocation, tiles[b] units of
		 * 0x4000 B (the lab builder's allocation_bytes; the add
		 * fixture carries tiles[4..6] == 2 -> 0x8000). The nchw
		 * layout is informational and not part of the derivation. */
		tiles = le32(d + 0x28 + b * 4);
		if (!tiles || tiles > (1u << 20)) {
			return fail("unusable tile count for an io channel");
		}
		io->buffer_id = b;
		io->size = (uint64_t)tiles << ANE_M2_TILE_UNIT_SHIFT;
	}

	/* Descriptor section: the raw task stream (16-byte zero frame, the
	 * tasks, their alignment filler), walked to count the tasks. The
	 * task header word (bits 26:16) declares the task length; copying
	 * only a prefix drops tail records and wedges the TQ. */
	if (tsk_size < FRAME_BYTES) {
		return fail("task stream is shorter than one frame");
	}
	desc = sec_alloc(secs, ANE_M2_SEC_DESCRIPTOR, tsk_size);
	if (!desc) {
		return -ENOMEM;
	}
	memcpy(desc, d + ANEC_M2_HEADER_SIZE, tsk_size);
	for (k = 0; k < FRAME_BYTES; k++) {
		if (desc[k]) {
			return fail("task frame not zero");
		}
	}
	err = split_h14_tasks(desc, tsk_size, tasks, ANE_M2_MAX_TASKS,
			      &ntasks);
	if (err) {
		return err;
	}
	if (!ntasks) {
		return fail("the task stream holds no task");
	}
	if (ntasks != task_count) {
		return fail("walked task count disagrees with the header "
			    "taskCount");
	}
	if (first_task != tasks[0].words * 4) {
		/* PROVEN by the encoder: firstTaskBytes is the walked
		 * first task's byte size (decoder/encoders parity
		 * agreement). The 9 stage 1-4 fixtures all match;
		 * mismatches here are tampered bytes or an encoder
		 * bug. */
		return fail("firstTaskBytes disagrees with the walked first "
			    "task");
	}

/* Derive the BAR slots using the extents rule. The rule picks each
	 * slot's tag from the slot's max payload plus the bound channel
	 * allocations; it falls back to kernel-base (tag 2) only when slot
	 * <= 1 and the register is a TileDMA source base (the legacy
	 * convention used by real-div-scalar, clip-*, matvec, and the
	 * kernel-resident rms reads). Cross-task scratch-eligible
	 * conflicts merge to scratch_bufid (0x40); everything else
	 * refuses. */
	{
		uint32_t scratch_bufid = scratch_bufid_from_env();
		int scratch_used = 0;

		err = derive_refs(desc, tasks, ntasks, model, 0 /*extents*/,
				  scratch_bufid, &scratch_used);
		if (err) {
			return err;
		}
		model->scratch_io_index = scratch_used
			? (uint32_t)model->io_count : UINT32_MAX;
	}

	/* ANE_M2_OPREFS="slot:tag,slot:tag,...": replace the derived ref
	 * set entirely. Lets a device-side hypothesis swap the tag for a
	 * slot (e.g. bind slot 3 to scratch 0x40 or to kernel 2) without
	 * rebuilding the sections by hand. Empty or absent keeps the
	 * derived refs. */
	if (oprefs_apply(model)) {
		return fail("ANE_M2_OPREFS parsing failed");
	}
	{
		uint32_t i;
		uint32_t scratch_refs = 0;

		for (i = 0; i < model->call_ref_count[0]; i++) {
			if (model->call_refs[0][i].tag == ANE_M2_SCRATCH_BUFID) {
				scratch_refs++;
			}
		}
		if (scratch_refs > 1) {
			return fail("multiple BAR slots resolve to "
				    "scratch_bufid 0x40; only a single "
				    "scratch buffer is supported");
		}
		model->scratch_io_index = scratch_refs
			? (uint32_t)model->io_count : UINT32_MAX;
	}

	/* If the scratch merge fired (either by derive_refs OR by
	 * OPREFS naming scratch_bufid), append the scratch entry to the
	 * io table. The scratch bufferId is 0x40 (above the channel-id
	 * range and not 2/3); the entry's direction is a host-internal
	 * value (2) so ane_m2_send/read skip it. The scratch BO size is
	 * computed from BAR-ref extents at the merged slot, optionally
	 * forced via ANE_M2_SCRATCH. */
	if (model->scratch_io_index != UINT32_MAX) {
		uint64_t scratch_bytes = 0;
		uint64_t env_bytes = 0;
		uint64_t declared_scratch;
		const char *env = getenv("ANE_M2_SCRATCH");
		struct ane_m2_io *scratch_io;
		uint32_t scratch_slot = 0;
		uint32_t i;
		int found = 0;

		for (i = 0; i < model->call_ref_count[0]; i++) {
			if (model->call_refs[0][i].tag == ANE_M2_SCRATCH_BUFID) {
				scratch_slot = model->call_refs[0][i].slot;
				found = 1;
				break;
			}
		}
		if (!found) {
			return fail("scratch merge requested but no ref "
				    "uses scratch_bufid 0x40");
		}
		err = scratch_size_bytes(desc, tasks, ntasks, scratch_slot,
					 model->io[input_count].size,
					 &scratch_bytes);
		if (err) {
			return err;
		}
		/* The compiler declares the scratch it needs as tiles[3] of
		 * the header; the firmware writes that whole region, while
		 * the BAR-ref walk sees only the offsets the descriptors
		 * reference (16 KiB of payload for the MobileNet ring).
		 * Mapping the walk value alone leaves the tail unmapped and
		 * the DART faults (NO-PTE). 0 means not declared (every
		 * pre-ring fixture), so the walk value stands. */
		declared_scratch = (uint64_t)le32(d + 0x28 + 3 * 4)
				   << ANE_M2_TILE_UNIT_SHIFT;
		if (declared_scratch > scratch_bytes) {
			scratch_bytes = declared_scratch;
		}
		if (env && env[0] != '\0') {
			const char *p = env;
			char *end = NULL;

			while (*p && isspace((unsigned char)*p)) {
				p++;
			}
			if (*p == '\0' || *p == '-' || *p == '+') {
				return fail("ANE_M2_SCRATCH must be a "
					    "non-negative integer");
			}
			errno = 0;
			env_bytes = strtoull(p, &end, 0);
			if (errno == ERANGE || end == p || *end != '\0') {
				return fail("ANE_M2_SCRATCH parse failed or "
					    "overflowed");
			}
		}
		if (env_bytes > scratch_bytes) {
			scratch_bytes = env_bytes;
		}
		/* Add guard page for kernel reads past end. */
		if (scratch_bytes > UINT64_MAX - 0x4000ull) {
			return fail("scratch buffer size overflows uint64");
		}
		scratch_bytes += 0x4000ull;
		if (model->io_count >= ANE_M2_MAX_BINDS) {
			return fail("io table full; cannot add scratch entry");
		}
		scratch_io = &model->io[model->io_count];
		scratch_io->buffer_id = ANE_M2_SCRATCH_BUFID;
		scratch_io->dir = 2;
		scratch_io->size = scratch_bytes;
		model->io_count++;
	}

	/* Kernel/constant section: the raw constant region, sized by the
	 * header (0x80 B for the clip fold, 128 KiB for matvec weights). */
	kern = sec_alloc(secs, ANE_M2_SEC_KERNEL, krn_size);
	if (!kern) {
		return -ENOMEM;
	}
	memcpy(kern, d + ANEC_M2_HEADER_SIZE + const_off, krn_size);

	return emit_io_sections(model, secs, desc, tsk_size);
}

int ane_m2_program_build(const void *anec, uint64_t anec_size,
			 struct ane_m2_model *model,
			 struct ane_m2_sections *secs)
{
	int err = program_build(anec, anec_size, model, secs);

	if (err) {
		ane_m2_sections_free(secs);
	}
	return err;
}

void ane_m2_sections_free(struct ane_m2_sections *secs)
{
	int i;

	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		free(secs->sec[i].data);
	}
	memset(secs, 0, sizeof(*secs));
}

/* ---- device path ---- */

struct ane_m2_ctx {
	struct ane_m2_model model;
	struct ane_m2_sections secs; /* CPU copies, kept for debugging */
	uint32_t prog_id;
	uint32_t proc_id;
	struct ane_bo sec_bo[ANE_M2_SEC_COUNT];
	struct ane_bo io_bo[ANE_M2_MAX_BINDS];
};

/* The engine reads and writes slightly past the end of a surface: measured
 * 2026-09-30 on the island programs, DART faults at exactly the end of the
 * output BO (write) and at end + 0x100 of an input BO (read). One extra
 * DART page (16 KiB) behind every BO keeps those accesses mapped. */
static int ane_m2_parse_guard(uint64_t *out)
{
	const char *e = getenv("ANE_M2_GUARD");
	char *end = NULL;
	unsigned long long v;

	if (!e) {
		*out = 0x4000ull;
		return 0;
	}
	if (!*e || *e == '-' || *e == '+') {
		return -EINVAL;
	}
	errno = 0;
	v = strtoull(e, &end, 0);
	if (errno == ERANGE || end == e || *end != '\0') {
		return -EINVAL;
	}
	*out = (uint64_t)v;
	return 0;
}

uint64_t ane_m2_guard(void)
{
	uint64_t guard = 0x4000ull;

	if (ane_m2_parse_guard(&guard) < 0) {
		return 0x4000ull;
	}
	return guard;
}

int ane_m2_bo_size(uint64_t logical_size, uint64_t *out_size)
{
	uint64_t guard = 0;
	uint64_t total = 0;
	int err;

	if (!out_size) {
		return -EINVAL;
	}
	err = ane_m2_parse_guard(&guard);
	if (err) {
		ane_m2_err("invalid ANE_M2_GUARD value\n");
		return err;
	}
	if (__builtin_add_overflow(logical_size, guard, &total) ||
	    total > (uint64_t)SIZE_MAX) {
		ane_m2_err("BO size overflow for %llu + guard %llu\n",
			   (unsigned long long)logical_size,
			   (unsigned long long)guard);
		return -EOVERFLOW;
	}
	*out_size = total;
	return 0;
}

static int bo_alloc(struct ane_nn *nn, struct ane_bo *bo, uint64_t size)
{
	uint64_t alloc_size = 0;
	struct drm_ane_bo_init args = { 0 };
	struct drm_ane_bo_free f = { 0 };
	int err;

	err = ane_m2_bo_size(size, &alloc_size);
	if (err) {
		return err;
	}
	args.size = alloc_size;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_BO_INIT, &args) < 0) {
		ane_m2_err("DRM_IOCTL_ANE_BO_INIT failed for %llu bytes\n",
			   (unsigned long long)size);
		return -EINVAL;
	}
	bo->size = alloc_size;
	bo->handle = args.handle;
	bo->offset = args.offset;
	bo->map = mmap(0, bo->size, PROT_READ | PROT_WRITE, MAP_SHARED, nn->fd,
		       bo->offset);
	if (bo->map == MAP_FAILED) {
		bo->map = NULL;
		f.handle = bo->handle;
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &f);
		bo->handle = 0;
		ane_m2_err("failed to mmap BO of %llu bytes\n",
			   (unsigned long long)size);
		return -EINVAL;
	}
	return 0;
}

/* BO_FREE releases only the CPU mapping and handle; the kernel keeps every
 * IOVA in this program reserved until reboot (IOVA lifetime v1), so freeing
 * is safe and the program stays kernel-visible. */
static void bo_release(struct ane_nn *nn, struct ane_bo *bo)
{
	struct drm_ane_bo_free f = { 0 };

	if (bo->map) {
		munmap(bo->map, bo->size);
		bo->map = NULL;
	}
	if (bo->handle) {
		f.handle = bo->handle;
		ioctl(nn->fd, DRM_IOCTL_ANE_BO_FREE, &f);
		bo->handle = 0;
	}
}

struct ane_m2_prog_ref {
	int fd;
	uint32_t prog_id;
	uint32_t refs;
};

/* Kernel fd->progs tracks each prog_id once per DRM file (not per open).
 * Keep a per-(fd, prog_id) userspace reference count so a shared fd with
 * multiple ane_nn handles only emits DRM_IOCTL_ANE_PROG_RELEASE when the
 * last handle referencing that program closes or unwinds. */
static pthread_mutex_t ane_m2_prog_refs_lock = PTHREAD_MUTEX_INITIALIZER;
static struct ane_m2_prog_ref *ane_m2_prog_refs;
static size_t ane_m2_prog_refs_len;
static size_t ane_m2_prog_refs_cap;

static int ane_m2_prog_ref_add(int fd, uint32_t prog_id)
{
	size_t i;
	size_t next_cap;
	struct ane_m2_prog_ref *grown;

	pthread_mutex_lock(&ane_m2_prog_refs_lock);
	for (i = 0; i < ane_m2_prog_refs_len; i++) {
		if (ane_m2_prog_refs[i].fd == fd &&
		    ane_m2_prog_refs[i].prog_id == prog_id) {
			if (ane_m2_prog_refs[i].refs == UINT32_MAX) {
				pthread_mutex_unlock(&ane_m2_prog_refs_lock);
				return -EOVERFLOW;
			}
			ane_m2_prog_refs[i].refs++;
			pthread_mutex_unlock(&ane_m2_prog_refs_lock);
			return 0;
		}
	}
	if (ane_m2_prog_refs_len == ane_m2_prog_refs_cap) {
		next_cap = ane_m2_prog_refs_cap ? ane_m2_prog_refs_cap * 2 : 8;
		if (next_cap > SIZE_MAX / sizeof(*grown)) {
			pthread_mutex_unlock(&ane_m2_prog_refs_lock);
			return -ENOMEM;
		}
		grown = realloc(ane_m2_prog_refs, next_cap * sizeof(*grown));
		if (!grown) {
			pthread_mutex_unlock(&ane_m2_prog_refs_lock);
			return -ENOMEM;
		}
		ane_m2_prog_refs = grown;
		ane_m2_prog_refs_cap = next_cap;
	}
	ane_m2_prog_refs[ane_m2_prog_refs_len].fd = fd;
	ane_m2_prog_refs[ane_m2_prog_refs_len].prog_id = prog_id;
	ane_m2_prog_refs[ane_m2_prog_refs_len].refs = 1;
	ane_m2_prog_refs_len++;
	pthread_mutex_unlock(&ane_m2_prog_refs_lock);
	return 0;
}

static int ane_m2_prog_ref_drop(int fd, uint32_t prog_id)
{
	size_t i;

	pthread_mutex_lock(&ane_m2_prog_refs_lock);
	for (i = 0; i < ane_m2_prog_refs_len; i++) {
		if (ane_m2_prog_refs[i].fd == fd &&
		    ane_m2_prog_refs[i].prog_id == prog_id) {
			if (ane_m2_prog_refs[i].refs > 1) {
				ane_m2_prog_refs[i].refs--;
				pthread_mutex_unlock(&ane_m2_prog_refs_lock);
				return 0;
			}
			ane_m2_prog_refs_len--;
			ane_m2_prog_refs[i] =
				ane_m2_prog_refs[ane_m2_prog_refs_len];
			if (ane_m2_prog_refs_len == 0) {
				free(ane_m2_prog_refs);
				ane_m2_prog_refs = NULL;
				ane_m2_prog_refs_cap = 0;
			}
			pthread_mutex_unlock(&ane_m2_prog_refs_lock);
			return 1;
		}
	}
	pthread_mutex_unlock(&ane_m2_prog_refs_lock);
	return 1;
}

static void ane_m2_prog_release_ioctl(struct ane_nn *nn, uint32_t prog_id)
{
	struct drm_ane_prog_release release;
	int saved_errno = errno;

	/* Drop this file's reference on a program it loaded or looked up
	 * (DRM_ANE_PROG_RELEASE, owner-voluntary). The driver unloads when
	 * this was the last reference; a refusal (held_out, HELD state) is
	 * not fatal since the firmware slot is reclaimed at fd close.
	 * Older ABI-2 kernels (including in-tree linux-aurora 7.3.0
	 * ane_t6021) predate DRM_ANE_PROG_RELEASE and return -EINVAL
	 * (from drm_ioctl() when nr >= num_ioctls) or -ENOTTY; stay
	 * quiet on those since release.pad is 0 here and the slot is
	 * reclaimed on fd close, while still logging real errors. */
	release.prog_id = prog_id;
	release.pad = 0;
	release.held_out = 0;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_PROG_RELEASE, &release) < 0 &&
	    errno != EINVAL && errno != ENOTTY) {
		ane_m2_err("DRM_IOCTL_ANE_PROG_RELEASE failed: %s\n",
			   strerror(errno));
	}
	errno = saved_errno;
}

static void ane_m2_prog_release(struct ane_nn *nn, uint32_t prog_id)
{
	int saved_errno = errno;

	if (ane_m2_prog_ref_drop(nn->fd, prog_id)) {
		ane_m2_prog_release_ioctl(nn, prog_id);
	}
	errno = saved_errno;
}

static void ane_m2_ctx_free(struct ane_nn *nn, struct ane_m2_ctx *ctx,
			    int created_secs, int created_ios)
{
	int i;

	for (i = 0; i < created_secs; i++) {
		bo_release(nn, &ctx->sec_bo[i]);
	}
	for (i = 0; i < created_ios; i++) {
		bo_release(nn, &ctx->io_bo[i]);
	}
	ane_m2_sections_free(&ctx->secs);
	free(ctx);
}

static int ane_m2_fread_all(const char *path, void **out, uint64_t *out_size)
{
	FILE *fp;
	long end;
	uint8_t *buf;

	fp = fopen(path, "rb");
	if (!fp) {
		ane_m2_err("failed to open anec %s\n", path);
		return -EINVAL;
	}
	if (fseek(fp, 0, SEEK_END)) {
		fclose(fp);
		return -EINVAL;
	}
	end = ftell(fp);
	if (end < 0 || fseek(fp, 0, SEEK_SET)) {
		fclose(fp);
		return -EINVAL;
	}
	buf = malloc((uint64_t)end);
	if (!buf) {
		fclose(fp);
		return -ENOMEM;
	}
	if (fread(buf, 1, (uint64_t)end, fp) != (uint64_t)end) {
		ane_m2_err("short read on %s\n", path);
		free(buf);
		fclose(fp);
		return -EINVAL;
	}
	fclose(fp);
	*out = buf;
	*out_size = (uint64_t)end;
	return 0;
}

/* The driver's PROG_LOAD dedup key: SHA-256 over every section's
 * (u64 id, u64 size, bytes), sections in id order. Uses the automatic
 * compression path. */
int ane_m2_program_digest(const struct ane_m2_sections *secs,
			  uint8_t out[ANE_SHA256_LEN])
{
	return ane_m2_program_digest_ctx(NULL, secs, out);
}

/* Same, with the compression path chosen by the caller: PORTABLE = 1
 * forces the reference C block (tests), 0 uses the context's default.
 * CTX may be NULL for the automatic path. */
int ane_m2_program_digest_ctx(struct ane_sha256_ctx *c,
			      const struct ane_m2_sections *secs,
			      uint8_t out[ANE_SHA256_LEN])
{
	struct ane_sha256_ctx local;
	unsigned i;

	if (!c) {
		ane_sha256_init(&local);
		c = &local;
	}
	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		uint64_t hdr[2] = { ane_m2_section_ids[i],
				    secs->sec[i].size };

		if (!secs->sec[i].data || !secs->sec[i].size) {
			return -EINVAL;
		}
		ane_sha256_update(c, hdr, sizeof(hdr));
		ane_sha256_update(c, secs->sec[i].data,
				  secs->sec[i].size);
	}
	ane_sha256_final(c, out);
	return 0;
}

/* Context-controlled compression path: PORTABLE_ONLY = 1 forces the
 * reference C block (tests), 0 uses the automatic selection. */
int ane_m2_program_digest_ex(const struct ane_m2_sections *secs,
			     uint8_t out[ANE_SHA256_LEN], int portable_only)
{
	struct ane_sha256_ctx c;
	int err;

	ane_sha256_init(&c);
	ane_sha256_ctx_force_portable(&c, portable_only);
	err = ane_m2_program_digest_ctx(&c, secs, out);
	return err;
}

int ane_m2_open(struct ane_nn *nn, const char *path,
		const struct ane_m2_port_spec *ports, uint32_t port_count)
{
	struct ane_m2_ctx *ctx;
	struct drm_ane_section sec_args[ANE_M2_SEC_COUNT];
	struct drm_ane_generic_bind binds[ANE_M2_MAX_BINDS] = { 0 };
	struct drm_ane_prog_load load;
	struct drm_ane_proc_create create;
	uint8_t *buf = NULL;
	uint64_t size = 0;
	uint32_t i;
	uint32_t order[ANE_M2_SEC_COUNT];
	uint32_t tmp;
	uint8_t digest[ANE_SHA256_LEN];
	int found = 0;
	int has_prog = 0;
	int created_ios = 0;
	int err;

	ctx = calloc(1, sizeof(*ctx));
	if (!ctx) {
		return -ENOMEM;
	}

	err = ane_m2_fread_all(path, (void **)&buf, &size);
	if (err) {
		free(ctx);
		return err;
	}
	if (size >= sizeof(struct anec)) {
		memcpy(&nn->anec, buf, sizeof(struct anec));
	}

	err = ports
		? ane_m2_program_build_ports(buf, size, ports, port_count,
					     &ctx->model, &ctx->secs)
		: ane_m2_program_build(buf, size, &ctx->model, &ctx->secs);
	free(buf);
	if (err) {
		ane_m2_err("failed to build sections from %s\n", path);
		ane_m2_sections_free(&ctx->secs);
		free(ctx);
		return err;
	}

	/* Cross-process reuse: this digest is the driver's own PROG_LOAD
	 * dedup key (u64 id, u64 size, bytes, sections in id order). On
	 * a hit the program is already HELD -- skip the six section BOs
	 * entirely (a 223 MiB duplicate once had no dma32 window to land
	 * in) and reuse the held program's identity; the firmware keeps
	 * reading the sections the first loader supplied, so it never
	 * sees a different IOVA. No lookup support (-ENOTTY, older
	 * kernel) or a miss falls through to the classic path. */
	if (ane_m2_program_digest(&ctx->secs, digest) == 0) {
		struct drm_ane_prog_lookup lk = { 0 };

		lk.digest_ptr = (uint64_t)(uintptr_t)digest;
		lk.digest_len = ANE_SHA256_LEN;
		if (ioctl(nn->fd, DRM_IOCTL_ANE_PROG_LOOKUP, &lk) == 0) {
			found = lk.found_out;
			ctx->prog_id = found ? lk.prog_id_out : 0;
			if (found) {
				err = ane_m2_prog_ref_add(nn->fd, ctx->prog_id);
				if (err) {
					if (err == -ENOMEM) {
						ane_m2_prog_release_ioctl(
							nn, ctx->prog_id);
					}
					goto error;
				}
				has_prog = 1;
			}
		}
	}

	/* Largest section first: the dma32 window serves the big
	 * contiguous request while its largest hole is still fresh, and
	 * the small sections fill what remains. ctx->sec_bo[] stays
	 * indexed by section slot; only the visit order changes. */
	for (i = 0; i < ANE_M2_SEC_COUNT && !found; i++) {
		order[i] = i;
	}
	for (i = 0; i < ANE_M2_SEC_COUNT && !found; i++) {
		uint32_t j;

		for (j = i + 1; j < ANE_M2_SEC_COUNT; j++) {
			if (ctx->secs.sec[order[j]].size >
			    ctx->secs.sec[order[i]].size) {
				tmp = order[i];
				order[i] = order[j];
				order[j] = tmp;
			}
		}
	}
	for (i = 0; i < ANE_M2_SEC_COUNT && !found; i++) {
		uint32_t slot = order[i];

		err = bo_alloc(nn, &ctx->sec_bo[slot],
			       ctx->secs.sec[slot].size);
		if (err) {
			goto error;
		}
		memcpy(ctx->sec_bo[slot].map, ctx->secs.sec[slot].data,
		       ctx->secs.sec[slot].size);
	}

	for (i = 0; i < ctx->model.io_count; i++, created_ios++) {
		err = bo_alloc(nn, &ctx->io_bo[i], ctx->model.io[i].size);
		if (err) {
			goto error;
		}
		memset(ctx->io_bo[i].map, 0, ctx->model.io[i].size);
	}

	/* PROG_LOAD: section list plus one generic bind per io buffer.
	 * The M2 driver accepts the binds for ABI compatibility and
	 * ignores them: the LOAD record already carries each section's
	 * IOVA and size, and the generic section image inside
	 * generic.bin is fully prepared here. Skipped on a lookup hit:
	 * the held program already has its identity. */
	for (i = 0; i < ANE_M2_SEC_COUNT && !found; i++) {
		sec_args[i].id = ane_m2_section_ids[i];
		sec_args[i].bo_handle = ctx->sec_bo[i].handle;
		sec_args[i].size = ctx->secs.sec[i].size;
		sec_args[i].offset = 0;
	}
	for (i = 0; i < ctx->model.io_count && !found; i++) {
		binds[i].buffer_id = ctx->model.io[i].buffer_id;
		binds[i].bo_handle = ctx->io_bo[i].handle;
		/* The host's scratch entry (model.io[i].dir == 2) is
		 * presented to the driver / firmware as type 0 (input):
		 * the firmware doesn't care about type for BAR resolution
		 * (validateCall 0x48df8 only checks bufferId), and type 0
		 * keeps the kernel-side binder happy. */
		binds[i].type = ctx->model.io[i].dir == 2
			? 0 : ctx->model.io[i].dir;
		binds[i].size = ctx->model.io[i].size;
	}
	load.sections_ptr = (uint64_t)(uintptr_t)sec_args;
	load.generic_ptr = (uint64_t)(uintptr_t)binds;
	load.section_count = ANE_M2_SEC_COUNT;
	load.generic_count = ctx->model.io_count;
	load.prog_id_out = 0;
	load.pad = 0;
	if (!found && ioctl(nn->fd, DRM_IOCTL_ANE_PROG_LOAD, &load) < 0) {
		err = -errno;
		ane_m2_err("DRM_IOCTL_ANE_PROG_LOAD failed: %s\n", strerror(errno));
		goto error;
	}
	if (!found) {
		ctx->prog_id = load.prog_id_out;
		err = ane_m2_prog_ref_add(nn->fd, ctx->prog_id);
		if (err) {
			if (err == -ENOMEM) {
				ane_m2_prog_release_ioctl(nn, ctx->prog_id);
			}
			goto error;
		}
		has_prog = 1;
	}

	create.prog_id = ctx->prog_id;
	create.proc_id_out = 0;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_PROC_CREATE, &create) < 0) {
		err = -errno;
		ane_m2_err("DRM_IOCTL_ANE_PROC_CREATE failed: %s\n", strerror(errno));
		goto error;
	}
	ctx->proc_id = create.proc_id_out;

	/* The firmware owns the section bytes now: on a first load the
	 * driver keeps the section BOs held until reboot (fw_ref), and on
	 * a dedup hit this BO is a copy the firmware never reads. Either
	 * way the client copy is dead; holding it pins a full duplicate
	 * of every loaded program inside the sub-4-GiB window for the
	 * life of the nn, which is what refuses a resident session's
	 * later BO_INIT once the unique set is cached. bo_release zeroes
	 * handle and map, so ane_m2_close frees nothing twice. */
	for (i = 0; i < ANE_M2_SEC_COUNT; i++) {
		bo_release(nn, &ctx->sec_bo[i]);
	}

	/* Populate nn->anec src_count/dst_count from ctx->model.io (excluding
	 * scratch dir == 2) so ane_src_count/ane_dst_count reflect the actual
	 * ABI-2 port table rather than the ANEC format-version header word. */
	{
		uint32_t sc = 0;
		uint32_t dc = 0;

		for (i = 0; i < ctx->model.io_count; i++) {
			if (ctx->model.io[i].dir == 0) {
				sc++;
			} else if (ctx->model.io[i].dir == 1) {
				dc++;
			}
		}
		memcpy((uint8_t *)&nn->anec + offsetof(struct anec, src_count),
		       &sc, sizeof(sc));
		memcpy((uint8_t *)&nn->anec + offsetof(struct anec, dst_count),
		       &dc, sizeof(dc));
	}

	nn->m2 = ctx;
	return 0;

error:
	/* Release any program reference taken by PROG_LOOKUP or PROG_LOAD so
	 * a failed IO bo_alloc or PROC_CREATE does not pin a firmware slot
	 * or fd->progs entry until the fd closes. */
	if (has_prog) {
		ane_m2_prog_release(nn, ctx->prog_id);
	}
	/* Slot indices are visited out of size order, so free every slot:
	 * bo_release is a no-op on the never-created ones. */
	ane_m2_ctx_free(nn, ctx, ANE_M2_SEC_COUNT, created_ios);
	return err;
}

void ane_m2_close(struct ane_nn *nn)
{
	struct ane_m2_ctx *ctx = nn->m2;

	if (!ctx) {
		return;
	}
	nn->m2 = NULL;
	ane_m2_prog_release(nn, ctx->prog_id);
	ane_m2_ctx_free(nn, ctx, ANE_M2_SEC_COUNT, (int)ctx->model.io_count);
}

int ane_m2_exec_batch(struct ane_nn *nn, uint32_t batch)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct drm_ane_exec_io io[ANE_M2_MAX_BINDS];
	struct drm_ane_exec args;
	uint32_t i;

	if (!ctx) {
		return -EINVAL;
	}
	ane_latency_touch();
	for (i = 0; i < ctx->model.io_count; i++) {
		io[i].buffer_id = ctx->model.io[i].buffer_id;
		io[i].bo_handle = ctx->io_bo[i].handle;
		io[i].type = ctx->model.io[i].dir == 2
			? 0 : ctx->model.io[i].dir;
		io[i].flags = 0;
		io[i].dma = 0;
		io[i].size = ctx->model.io[i].size;
	}
	args.prog_id = ctx->prog_id;
	args.proc_id = ctx->proc_id;
	args.priority = ANE_M2_PRIORITY_DEFAULT;
	args.timeout_ms = ANE_M2_EXEC_TIMEOUT_MS;
	args.count = ctx->model.io_count;
	/* 0 and 1 are one call; 2..16 batch that many calls on one
	 * EXEC (uapi drm_ane_exec.pad). */
	args.pad = batch;
	args.io_ptr = (uint64_t)(uintptr_t)io;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_EXEC, &args) < 0) {
		ane_m2_err("DRM_IOCTL_ANE_EXEC failed: %s\n", strerror(errno));
		return -EINVAL;
	}
	return 0;
}

int ane_m2_exec(struct ane_nn *nn)
{
	return ane_m2_exec_batch(nn, 0);
}

static struct ane_m2_io *nth_io(struct ane_m2_ctx *ctx, uint32_t dir,
				uint32_t idx)
{
	uint32_t seen = 0;
	uint32_t i;

	for (i = 0; i < ctx->model.io_count; i++) {
		if (ctx->model.io[i].dir != dir) {
			continue;
		}
		if (seen == idx) {
			return &ctx->model.io[i];
		}
		seen++;
	}
	return NULL;
}

int ane_m2_send(struct ane_nn *nn, const void *from, uint32_t idx)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct ane_m2_io *io;

	if (!ctx || !(io = nth_io(ctx, 0, idx))) {
		return -EINVAL;
	}
	memcpy(ctx->io_bo[io - ctx->model.io].map, from, io->size);
	return 0;
}

int ane_m2_read(struct ane_nn *nn, void *to, uint32_t idx)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct ane_m2_io *io;

	if (!ctx || !(io = nth_io(ctx, 1, idx))) {
		return -EINVAL;
	}
	memcpy(to, ctx->io_bo[io - ctx->model.io].map, io->size);
	return 0;
}

/* Zero-copy channel access, the m2 half of ane_chan_map: every io BO is
 * mmap'd at open and the mapping lives for the nn's lifetime, so handing
 * out the
 * pointer skips the whole-surface memcpy ane_m2_send/read pay per call.
 * *out_bytes is the declared surface size -- the BO's guard tail
 * (ANE_M2_BO_GUARD) is never exposed. Scratch (dir 2) stays unreachable
 * through the public dir 0/1 positions. */
int ane_m2_chan_map(struct ane_nn *nn, int dir, uint32_t idx, void **out_ptr,
		    uint64_t *out_bytes)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct ane_m2_io *io;
	void *p;

	if (!ctx || !out_ptr || !out_bytes || (dir != 0 && dir != 1) ||
	    !(io = nth_io(ctx, dir, idx))) {
		return -EINVAL;
	}
	p = ctx->io_bo[io - ctx->model.io].map;
	if (!p) {
		return -EINVAL;
	}
	*out_ptr = p;
	*out_bytes = io->size;
	return 0;
}

/* The BO handle bound to nn's port at direction `dir`, dir-position
 * `pos` -- the same positions send/read take. Handles are what EXEC
 * binds per call, so a handle taken here can be borrowed into another
 * program's exec through ane_m2_exec_map. */
int ane_m2_io_handle(struct ane_nn *nn, uint32_t dir, uint32_t pos,
		     uint32_t *handle)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct ane_m2_io *io;

	if (!ctx || !(io = nth_io(ctx, dir, pos)) ||
	    (dir != 0 && dir != 1)) {
		return -EINVAL;
	}
	*handle = ctx->io_bo[io - ctx->model.io].handle;
	return 0;
}

/* Fill io[] for one EXEC: the program's own io BOs, with each borrow
 * pair redirecting the port at its dir-position to the borrowed
 * handle. Shared by ane_m2_exec_map and ane_m2_exec_list. */
static void ane_m2_fill_ios(struct ane_m2_ctx *ctx,
			    const struct ane_borrow *borrows,
			    uint32_t nborrows, struct drm_ane_exec_io *io)
{
	uint32_t i, in_pos, out_pos;
	uint32_t in_seen = 0, out_seen = 0;

	for (i = 0; i < ctx->model.io_count; i++) {
		uint32_t handle = ctx->io_bo[i].handle;
		uint32_t b;

		if (ctx->model.io[i].dir == 0) {
			in_pos = in_seen++;
			for (b = 0; b < nborrows; b++) {
				if (!borrows[b].dir &&
				    borrows[b].pos == in_pos) {
					handle = borrows[b].bo_handle;
					break;
				}
			}
		} else if (ctx->model.io[i].dir == 1) {
			out_pos = out_seen++;
			for (b = 0; b < nborrows; b++) {
				if (borrows[b].dir == 1 &&
				    borrows[b].pos == out_pos) {
					handle = borrows[b].bo_handle;
					break;
				}
			}
		}
		io[i].buffer_id = ctx->model.io[i].buffer_id;
		io[i].bo_handle = handle;
		io[i].type = ctx->model.io[i].dir == 2
			? 0 : ctx->model.io[i].dir;
		io[i].flags = 0;
		io[i].dma = 0;
		io[i].size = ctx->model.io[i].size;
	}
}

/* EXEC with per-call BO-handle overrides: each borrow pair redirects
 * input dir-position `in_pos` to `bo_handle`, so the consumer reads
 * whatever that BO last held -- a producer's output, or a shared input
 * -- with no host copy and no change to the loaded program's own
 * buffers (ctx->io_bo is untouched, so the same ctx can serve callers
 * holding different borrow sets). */
int ane_m2_exec_map(struct ane_nn *nn, const struct ane_borrow *borrows,
		    uint32_t nborrows)
{
	struct ane_m2_ctx *ctx = nn->m2;
	struct drm_ane_exec_io io[ANE_M2_MAX_BINDS];
	struct drm_ane_exec args;

	if (!ctx) {
		return -EINVAL;
	}
	ane_latency_touch();
	ane_m2_fill_ios(ctx, borrows, nborrows, io);
	args.prog_id = ctx->prog_id;
	args.proc_id = ctx->proc_id;
	args.priority = ANE_M2_PRIORITY_DEFAULT;
	args.timeout_ms = ANE_M2_EXEC_TIMEOUT_MS;
	args.count = ctx->model.io_count;
	args.pad = 0;
	args.io_ptr = (uint64_t)(uintptr_t)io;
	if (ioctl(nn->fd, DRM_IOCTL_ANE_EXEC, &args) < 0) {
		ane_m2_err("DRM_IOCTL_ANE_EXEC failed: %s\n", strerror(errno));
		return -EINVAL;
	}
	return 0;
}

#define ANE_M2_EXEC_LIST_INLINE_IOS ANE_M2_MAX_BINDS

/* EXEC_LIST: n independent calls in one ioctl (uapi drm_ane_exec_list).
 * Every nn must be an m2 program opened on the same fd - the borrow
 * pairs of each element resolve handles in that one namespace, so an
 * element's input may be the previous element's output BO with the
 * data never leaving the device. Returns 0; -ENOTTY or -EINVAL when the
 * driver has no EXEC_LIST (nothing was posted; drm_ioctl answers EINVAL
 * for an nr past the driver's table); other failures return -errno
 * after logging. */
int ane_m2_exec_list(struct ane_nn **nns,
		     const struct ane_borrow *const *borrows,
		     const uint32_t *nborrows, uint32_t n)
{
	struct drm_ane_exec_list list;
	struct drm_ane_exec execs[ANE_M2_EXEC_LIST_MAX];
	struct drm_ane_exec_io inline_ios[ANE_M2_EXEC_LIST_INLINE_IOS], *ios = inline_ios;
	struct drm_ane_exec_io *io;
	size_t io_count = 0;
	uint32_t k;
	int fd = -1, ret = 0;

	if (!nns || n < 1 || n > ANE_M2_EXEC_LIST_MAX) {
		return -EINVAL;
	}
	for (k = 0; k < n; k++) {
		const struct ane_m2_ctx *ctx = nns[k] ? nns[k]->m2 : NULL;

		if (!ctx || (fd >= 0 && nns[k]->fd != fd)) {
			return -EINVAL;
		}
		fd = nns[k]->fd;
		io_count += ctx->model.io_count;
	}
	/* The ioctl takes each IO slice by pointer and count, so no per-call
	 * stride or padding is needed. A batch with up to 64 total ports uses
	 * only 2 KiB of inline IO scratch; larger batches allocate just the
	 * live descriptors. The fill below writes all ABI fields. */
	if (io_count > ANE_M2_EXEC_LIST_INLINE_IOS) {
		ios = malloc(io_count * sizeof(*ios));
		if (!ios)
			return -ENOMEM;
	}
	io = ios;
	for (k = 0; k < n; k++) {
		struct ane_m2_ctx *ctx = nns[k]->m2;

		ane_m2_fill_ios(ctx, borrows ? borrows[k] : NULL,
				nborrows ? nborrows[k] : 0, io);
		execs[k].prog_id = ctx->prog_id;
		execs[k].proc_id = ctx->proc_id;
		execs[k].priority = ANE_M2_PRIORITY_DEFAULT;
		execs[k].timeout_ms = ANE_M2_EXEC_TIMEOUT_MS;
		execs[k].count = ctx->model.io_count;
		execs[k].pad = 0;
		execs[k].io_ptr = (uint64_t)(uintptr_t)io;
		io += ctx->model.io_count;
	}
	ane_latency_touch();
	list.execs_ptr = (uint64_t)(uintptr_t)execs;
	list.count = n;
	list.pad = 0;
	if (ioctl(fd, DRM_IOCTL_ANE_EXEC_LIST, &list) < 0) {
		ret = -errno;
		if (ret != -ENOTTY && ret != -EINVAL) {
			ane_m2_err("DRM_IOCTL_ANE_EXEC_LIST failed: %s\n",
				   strerror(errno));
		}
	}
	if (ios != inline_ios)
		free(ios);
	return ret;
}

uint64_t ane_m2_src_size(struct ane_nn *nn, uint32_t idx)
{
	struct ane_m2_io *io;

	if (!nn->m2 || !(io = nth_io(nn->m2, 0, idx))) {
		return 0;
	}
	return io->size;
}

uint64_t ane_m2_dst_size(struct ane_nn *nn, uint32_t idx)
{
	struct ane_m2_io *io;

	if (!nn->m2 || !(io = nth_io(nn->m2, 1, idx))) {
		return 0;
	}
	return io->size;
}
