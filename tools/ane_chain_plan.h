/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/*
 * C companion for tools/ane_chain_plan.py: emits and verifies the same
 * byte layouts - the fixed ANCP plan image under the observed 0xa620
 * plan bound, the 0x1408-byte dual-bank shared-handle table, and the
 * 0xc18 inputs-ready / 0x28 output-set-enqueue prime requests. Which
 * fields are the observed driver ABI and which are this project's own
 * ANCP format is recorded in receipts/2026-12-04-ane-chain-plan-abi/.
 *
 * Pure host code: no libdrm, no ane device. Callers hand the emitter a
 * resolved plan (the Python builder's `plan` dict, or one computed by
 * the driver-side code) and get back wire bytes.
 */
#ifndef ANE_CHAIN_PLAN_H
#define ANE_CHAIN_PLAN_H

#include <stddef.h>
#include <stdint.h>

#define ANCP_MAGIC 0x50434E41u /* 'ANCP' */
#define ANCP_VERSION 1u
#define ANCP_SIZE 0xA620u /* the observed plan-size bound */

#define ANCP_MAX_PROGRAMS 64u
#define ANCP_MAX_STEPS 256u
#define ANCP_MAX_SLOTS 64u /* handle-bank capacity */
#define ANCP_MAX_BINDINGS 512u
#define ANCP_MAX_STEP_IO 8u /* resident ABI per-call surface cap */
#define ANCP_OUTPUT_SET_MAX 0xDu /* observed output-set index bound */

#define ANCP_SLOT_FREE 0xFFFFFFFFu

/* Image section map: header | programs | steps | slots | binds | handles */
#define ANCP_HDR_OFF 0x0000u
#define ANCP_HDR_SIZE 0x40u
#define ANCP_PROG_OFF 0x0040u
#define ANCP_PROG_STRIDE 0x40u
#define ANCP_STEP_OFF (ANCP_PROG_OFF + ANCP_MAX_PROGRAMS * ANCP_PROG_STRIDE)
#define ANCP_STEP_STRIDE 0x28u
#define ANCP_SLOT_OFF (ANCP_STEP_OFF + ANCP_MAX_STEPS * ANCP_STEP_STRIDE)
#define ANCP_SLOT_STRIDE 0x90u
#define ANCP_BIND_OFF (ANCP_SLOT_OFF + ANCP_MAX_SLOTS * ANCP_SLOT_STRIDE)
#define ANCP_BIND_STRIDE 0x18u
#define ANCP_HANDLE_OFF (ANCP_BIND_OFF + ANCP_MAX_BINDINGS * ANCP_BIND_STRIDE)
#define ANCP_HANDLE_SIZE 0x1408u
#define ANCP_HANDLE_BANK1_OFF 0x008u
#define ANCP_HANDLE_BANK2_OFF 0xA08u
#define ANCP_HANDLE_ENTRY_STRIDE 0x28u
#define ANCP_HANDLE_BANK_CAP 0x40u

#define ANCP_INPUTS_READY_SIZE 0xC18u
#define ANCP_OUTPUT_ENQUEUE_SIZE 0x28u

struct ancp_program {
	char name[16];
	uint32_t engine;
	uint32_t kern_slot;
	uint64_t bufs;
	uint64_t text;
	uint64_t kern;
	uint64_t text_const;
};

struct ancp_step {
	uint32_t program_idx;
	uint32_t engine;
	/* Index into plan->bindings of this step's first binding
	 * (ANCP_SLOT_FREE when the step binds nothing), then n_binds
	 * contiguous entries. */
	uint32_t first_bind;
	uint32_t n_binds;
};

struct ancp_slot {
	uint64_t off;
	uint64_t size;
	uint32_t lo;
	uint32_t hi;
	uint32_t n_names;
	char name[32]; /* first value packed into the slot */
};

struct ancp_binding {
	uint32_t surface;
	uint32_t dir; /* 0 = input, 1 = output */
	uint32_t slot;
	uint32_t step;
};

struct ancp_handle {
	uint32_t handle;
	uint64_t off;
	uint64_t size;
};

struct ancp_plan {
	uint64_t arena_base;
	uint64_t arena_size;
	const struct ancp_program *programs;
	size_t n_programs;
	const struct ancp_step *steps;
	size_t n_steps;
	const struct ancp_slot *slots;
	size_t n_slots;
	const struct ancp_binding *bindings;
	size_t n_bindings;
	const struct ancp_handle *bank1;
	size_t n_bank1;
	const struct ancp_handle *bank2;
	size_t n_bank2;
	/* Slot-table ordinals, indexed by slot number; ANCP_SLOT_FREE for
	 * slots never bound in that direction. Length n_slots each. */
	const uint32_t *input_set_of;
	const uint32_t *output_set_of;
};

/* CRC32 (zlib polynomial/seed), exposed for test comparisons. */
uint32_t ancp_crc32(const uint8_t *buf, size_t len);

/* Emit the fixed ANCP image into out[ANCP_SIZE]. Returns 0, -1 on a
 * bound violation or a step's binding group out of table order. */
int ancp_emit_image(const struct ancp_plan *plan, uint8_t *out);

/* Emit the 0x1408 dual-bank shared-handle table into
 * out[ANCP_HANDLE_SIZE]. Returns 0, -1 on bank overflow. */
int ancp_emit_handle_table(const struct ancp_plan *plan, uint8_t *out);

/* Emit one step's 0xc18 inputs-ready request into
 * out[ANCP_INPUTS_READY_SIZE]; *n_written is the request size, or 0
 * when the step has no input bindings (no request to send). Returns
 * 0, -1 on a missing ordinal or count overflow. */
int ancp_emit_inputs_ready(const struct ancp_plan *plan,
			   const struct ancp_step *step,
			   size_t step_index,
			   uint8_t *out, size_t *n_written);

/* Emit one output binding's 0x28 output-set-enqueue request into
 * out[ANCP_OUTPUT_ENQUEUE_SIZE]. Returns 0, -1 when b is not an output
 * binding of this step or its slot has no output-set ordinal. */
int ancp_emit_output_enqueue(const struct ancp_plan *plan,
			     const struct ancp_step *step,
			     const struct ancp_binding *b,
			     uint8_t *out);

/* Verify an ANCP image: magic, version, table counts and the header
 * CRC over [ANCP_HDR_SIZE, used). Returns 0, -1 on any mismatch. */
int ancp_verify_image(const uint8_t *img, size_t len);

/* Parse a verified ANCP image into plan form. Every in-image index is
 * range-checked (step program, binding slot/step, binding-group
 * bounds, handle counts) so a corrupt image cannot produce an
 * out-of-range reference. The arrays out->programs ... out->bank2 and
 * the derived out->input_set_of / out->output_set_of (the same
 * distinct-slot ordinal the builder computes) are malloc'd; release
 * them with ancp_plan_free. Returns 0, -1 on a bad image or an alloc
 * failure (out is left fully freeable either way). */
int ancp_parse_image(const uint8_t *img, size_t len,
		     struct ancp_plan *out);
void ancp_plan_free(struct ancp_plan *plan);

#endif /* ANE_CHAIN_PLAN_H */
