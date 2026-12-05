/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/* See ane_chain_plan.h - byte-identical emitters for the Python
 * builder's ANCP image, handle table and prime requests. */
#include "ane_chain_plan.h"

#include <stdlib.h>
#include <string.h>

static void put16(uint8_t *p, uint16_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v)
{
	put16(p, (uint16_t)v);
	put16(p + 2, (uint16_t)(v >> 16));
}

static void put64(uint8_t *p, uint64_t v)
{
	put32(p, (uint32_t)v);
	put32(p + 4, (uint32_t)(v >> 32));
}

static uint32_t get32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
	       ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t get64(const uint8_t *p)
{
	return (uint64_t)get32(p) | ((uint64_t)get32(p + 4) << 32);
}

static int name_write(uint8_t *dst, const char *name, size_t cap)
{
	size_t n = strlen(name);

	if (n > cap)
		n = cap;
	memcpy(dst, name, n);
	return 0;
}

uint32_t ancp_crc32(const uint8_t *buf, size_t len)
{
	static uint32_t tab[256];
	static int tab_init;
	uint32_t crc = 0xFFFFFFFFu;
	size_t i;

	if (!tab_init) {
		uint32_t c;
		size_t k;

		for (i = 0; i < 256; i++) {
			c = (uint32_t)i;
			for (k = 0; k < 8; k++)
				c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
			tab[i] = c;
		}
		tab_init = 1;
	}
	for (i = 0; i < len; i++)
		crc = tab[(crc ^ buf[i]) & 0xFF] ^ (crc >> 8);
	return crc ^ 0xFFFFFFFFu;
}

static int plan_bounds(const struct ancp_plan *plan)
{
	if (plan->n_programs > ANCP_MAX_PROGRAMS ||
	    plan->n_steps > ANCP_MAX_STEPS ||
	    plan->n_slots > ANCP_MAX_SLOTS ||
	    plan->n_bindings > ANCP_MAX_BINDINGS)
		return -1;
	return 0;
}

int ancp_emit_handle_table(const struct ancp_plan *plan, uint8_t *out)
{
	size_t j;

	if (plan->n_bank1 > ANCP_HANDLE_BANK_CAP ||
	    plan->n_bank2 > ANCP_HANDLE_BANK_CAP)
		return -1;
	memset(out, 0, ANCP_HANDLE_SIZE);
	put32(out + 0x00, (uint32_t)plan->n_bank1);
	put32(out + 0x04, (uint32_t)plan->n_bank2);
	for (j = 0; j < plan->n_bank1; j++) {
		uint8_t *r = out + ANCP_HANDLE_BANK1_OFF +
			    j * ANCP_HANDLE_ENTRY_STRIDE;

		put32(r, plan->bank1[j].handle);
		put32(r + 4, 0);
		put64(r + 8, plan->bank1[j].off);
		put64(r + 16, plan->bank1[j].size);
	}
	for (j = 0; j < plan->n_bank2; j++) {
		uint8_t *r = out + ANCP_HANDLE_BANK2_OFF +
			    j * ANCP_HANDLE_ENTRY_STRIDE;

		put32(r, plan->bank2[j].handle);
		put32(r + 4, 0);
		put64(r + 8, plan->bank2[j].off);
		put64(r + 16, plan->bank2[j].size);
	}
	return 0;
}

int ancp_emit_image(const struct ancp_plan *plan, uint8_t *out)
{
	size_t i;
	size_t used;
	uint32_t crc;

	if (plan_bounds(plan))
		return -1;
	memset(out, 0, ANCP_SIZE);
	put32(out + ANCP_HDR_OFF + 0x00, ANCP_MAGIC);
	put32(out + ANCP_HDR_OFF + 0x04, ANCP_VERSION);
	put32(out + ANCP_HDR_OFF + 0x08, (uint32_t)plan->n_programs);
	put32(out + ANCP_HDR_OFF + 0x0c, (uint32_t)plan->n_steps);
	put32(out + ANCP_HDR_OFF + 0x10, (uint32_t)plan->n_slots);
	put32(out + ANCP_HDR_OFF + 0x14, (uint32_t)plan->n_bindings);
	put64(out + ANCP_HDR_OFF + 0x18, plan->arena_base);
	put64(out + ANCP_HDR_OFF + 0x20, plan->arena_size);
	for (i = 0; i < plan->n_programs; i++) {
		const struct ancp_program *p = &plan->programs[i];
		uint8_t *r = out + ANCP_PROG_OFF + i * ANCP_PROG_STRIDE;

		put64(r + 0x00, 0);
		name_write(r + 0x08, p->name, 15);
		put32(r + 0x18, p->engine);
		put32(r + 0x1c, p->kern_slot);
		put64(r + 0x20, p->bufs);
		put64(r + 0x28, p->text);
		put64(r + 0x30, p->kern);
		put64(r + 0x38, p->text_const);
	}
	for (i = 0; i < plan->n_steps; i++) {
		const struct ancp_step *s = &plan->steps[i];
		uint8_t *r = out + ANCP_STEP_OFF + i * ANCP_STEP_STRIDE;

		if (s->n_binds &&
		    (s->first_bind >= plan->n_bindings ||
		     s->n_binds > plan->n_bindings - s->first_bind))
			return -1;
		put32(r + 0x00, s->program_idx);
		put32(r + 0x04, s->engine);
		put32(r + 0x08, s->n_binds ? s->first_bind : ANCP_SLOT_FREE);
		put32(r + 0x0c, s->n_binds);
		put64(r + 0x10, 0);
		put64(r + 0x18, 0);
	}
	for (i = 0; i < plan->n_slots; i++) {
		const struct ancp_slot *s = &plan->slots[i];
		uint8_t *r = out + ANCP_SLOT_OFF + i * ANCP_SLOT_STRIDE;

		put64(r + 0x00, s->off);
		put64(r + 0x08, s->size);
		put32(r + 0x10, s->lo);
		put32(r + 0x14, s->hi);
		name_write(r + 0x18, s->name, 31);
		put32(r + 0x38, s->n_names);
	}
	for (i = 0; i < plan->n_bindings; i++) {
		const struct ancp_binding *b = &plan->bindings[i];
		uint8_t *r = out + ANCP_BIND_OFF + i * ANCP_BIND_STRIDE;

		put32(r + 0x00, b->surface);
		put32(r + 0x04, b->dir);
		put32(r + 0x08, b->slot);
		put32(r + 0x0c, b->step);
		put64(r + 0x10, 0);
	}
	if (ancp_emit_handle_table(plan, out + ANCP_HANDLE_OFF))
		return -1;
	used = ANCP_BIND_OFF + plan->n_bindings * ANCP_BIND_STRIDE;
	if (ANCP_HANDLE_OFF + ANCP_HANDLE_SIZE > used)
		used = ANCP_HANDLE_OFF + ANCP_HANDLE_SIZE;
	crc = ancp_crc32(out + ANCP_HDR_SIZE, used - ANCP_HDR_SIZE);
	put32(out + ANCP_HDR_OFF + 0x28, crc);
	return 0;
}

int ancp_emit_inputs_ready(const struct ancp_plan *plan,
			   const struct ancp_step *step,
			   size_t step_index,
			   uint8_t *out, size_t *n_written)
{
	uint32_t count = 0;
	uint32_t j;

	*n_written = 0;
	if (step->n_binds &&
	    (step->first_bind >= plan->n_bindings ||
	     step->n_binds > plan->n_bindings - step->first_bind))
		return -1;
	for (j = 0; j < step->n_binds; j++) {
		const struct ancp_binding *b =
			&plan->bindings[step->first_bind + j];

		if (b->dir == 0)
			count++;
	}
	if (!count)
		return 0;
	if (count > 0xFF)
		return -1;
	memset(out, 0, ANCP_INPUTS_READY_SIZE);
	put64(out + 0x08, (uint64_t)step->program_idx + 1);
	put32(out + 0x10, (uint32_t)step_index);
	put32(out + 0x14, count);
	count = 0;
	for (j = 0; j < step->n_binds; j++) {
		const struct ancp_binding *b =
			&plan->bindings[step->first_bind + j];
		uint32_t ord;
		uint64_t addr;

		if (b->dir != 0)
			continue;
		if (b->slot >= plan->n_slots)
			return -1;
		ord = plan->input_set_of[b->slot];
		if (ord == ANCP_SLOT_FREE)
			return -1;
		addr = plan->arena_base + plan->slots[b->slot].off;
		put32(out + 0x18 + count * 4, ord);
		put64(out + 0x418 + count * 8, addr);
		count++;
	}
	put32(out + 0xC10, 0);
	*n_written = ANCP_INPUTS_READY_SIZE;
	return 0;
}

int ancp_emit_output_enqueue(const struct ancp_plan *plan,
			     const struct ancp_step *step,
			     const struct ancp_binding *b,
			     uint8_t *out)
{
	uint32_t ord;

	if (b->dir != 1 || b->slot >= plan->n_slots)
		return -1;
	ord = plan->output_set_of[b->slot];
	if (ord == ANCP_SLOT_FREE || ord >= ANCP_OUTPUT_SET_MAX)
		return -1;
	memset(out, 0, ANCP_OUTPUT_ENQUEUE_SIZE);
	put64(out + 0x08, (uint64_t)step->program_idx + 1);
	put32(out + 0x14, ord);
	put64(out + 0x18, plan->arena_base + plan->slots[b->slot].off);
	return 0;
}

int ancp_verify_image(const uint8_t *img, size_t len)
{
	uint32_t n_progs, n_steps, n_slots, n_binds, crc;
	size_t used;

	if (len != ANCP_SIZE)
		return -1;
	if (get32(img + ANCP_HDR_OFF) != ANCP_MAGIC ||
	    get32(img + ANCP_HDR_OFF + 0x04) != ANCP_VERSION)
		return -1;
	n_progs = get32(img + ANCP_HDR_OFF + 0x08);
	n_steps = get32(img + ANCP_HDR_OFF + 0x0c);
	n_slots = get32(img + ANCP_HDR_OFF + 0x10);
	n_binds = get32(img + ANCP_HDR_OFF + 0x14);
	if (n_progs > ANCP_MAX_PROGRAMS || n_steps > ANCP_MAX_STEPS ||
	    n_slots > ANCP_MAX_SLOTS || n_binds > ANCP_MAX_BINDINGS)
		return -1;
	used = ANCP_BIND_OFF + (size_t)n_binds * ANCP_BIND_STRIDE;
	if (ANCP_HANDLE_OFF + ANCP_HANDLE_SIZE > used)
		used = ANCP_HANDLE_OFF + ANCP_HANDLE_SIZE;
	crc = get32(img + ANCP_HDR_OFF + 0x28);
	if (crc != ancp_crc32(img + ANCP_HDR_SIZE, used - ANCP_HDR_SIZE))
		return -1;
	return 0;
}

void ancp_plan_free(struct ancp_plan *plan)
{
	free((void *)plan->programs);
	free((void *)plan->steps);
	free((void *)plan->slots);
	free((void *)plan->bindings);
	free((void *)plan->bank1);
	free((void *)plan->bank2);
	free((void *)plan->input_set_of);
	free((void *)plan->output_set_of);
	memset(plan, 0, sizeof(*plan));
}

/* Ordinal of s among the distinct slots bound in direction dir, or
 * ANCP_SLOT_FREE when s is never bound that way. Matches the builder:
 * ordinals rank the distinct bound slots in slot order (slots <= 64,
 * so a u64 mask is exact). */
static uint32_t set_ordinal(const struct ancp_binding *binds,
			  size_t n_binds, uint32_t dir, uint32_t s)
{
	uint64_t below = 0;
	int bound = 0;
	size_t j;

	for (j = 0; j < n_binds; j++) {
		if (binds[j].dir != dir)
			continue;
		if (binds[j].slot == s)
			bound = 1;
		else if (binds[j].slot < s)
			below |= 1ull << binds[j].slot;
	}
	return bound ? (uint32_t)__builtin_popcountll(below)
		     : ANCP_SLOT_FREE;
}

int ancp_parse_image(const uint8_t *img, size_t len,
		     struct ancp_plan *out)
{
	size_t i;

	memset(out, 0, sizeof(*out));
	if (ancp_verify_image(img, len))
		return -1;
	out->n_programs = get32(img + ANCP_HDR_OFF + 0x08);
	out->n_steps = get32(img + ANCP_HDR_OFF + 0x0c);
	out->n_slots = get32(img + ANCP_HDR_OFF + 0x10);
	out->n_bindings = get32(img + ANCP_HDR_OFF + 0x14);
	out->arena_base = get64(img + ANCP_HDR_OFF + 0x18);
	out->arena_size = get64(img + ANCP_HDR_OFF + 0x20);
	out->programs = calloc(out->n_programs ? out->n_programs : 1,
			       sizeof(*out->programs));
	out->steps = calloc(out->n_steps ? out->n_steps : 1,
			    sizeof(*out->steps));
	out->slots = calloc(out->n_slots ? out->n_slots : 1,
			    sizeof(*out->slots));
	out->bindings = calloc(out->n_bindings ? out->n_bindings : 1,
			       sizeof(*out->bindings));
	out->bank1 = calloc(ANCP_HANDLE_BANK_CAP,
			    sizeof(*out->bank1));
	out->bank2 = calloc(ANCP_HANDLE_BANK_CAP,
			    sizeof(*out->bank2));
	out->input_set_of = calloc(out->n_slots ? out->n_slots : 1,
				 sizeof(*out->input_set_of));
	out->output_set_of = calloc(out->n_slots ? out->n_slots : 1,
				  sizeof(*out->output_set_of));
	if (!out->programs || !out->steps || !out->slots ||
	    !out->bindings || !out->bank1 || !out->bank2 ||
	    !out->input_set_of || !out->output_set_of)
		goto oom;
	for (i = 0; i < out->n_programs; i++) {
		const uint8_t *r = img + ANCP_PROG_OFF +
				   i * ANCP_PROG_STRIDE;
		struct ancp_program *p = &((struct ancp_program *)
					   out->programs)[i];

		memcpy(p->name, r + 0x08, 15);
		p->name[15] = 0;
		p->engine = get32(r + 0x18);
		p->kern_slot = get32(r + 0x1c);
		p->bufs = get64(r + 0x20);
		p->text = get64(r + 0x28);
		p->kern = get64(r + 0x30);
		p->text_const = get64(r + 0x38);
	}
	for (i = 0; i < out->n_steps; i++) {
		const uint8_t *r = img + ANCP_STEP_OFF +
				   i * ANCP_STEP_STRIDE;
		struct ancp_step *s = &((struct ancp_step *)
					out->steps)[i];

		s->program_idx = get32(r + 0x00);
		s->engine = get32(r + 0x04);
		s->first_bind = get32(r + 0x08);
		s->n_binds = get32(r + 0x0c);
		if (s->program_idx >= out->n_programs)
			goto bad;
		if (s->n_binds &&
		    (s->first_bind >= out->n_bindings ||
		     s->n_binds > out->n_bindings - s->first_bind))
			goto bad;
	}
	for (i = 0; i < out->n_slots; i++) {
		const uint8_t *r = img + ANCP_SLOT_OFF +
				   i * ANCP_SLOT_STRIDE;
		struct ancp_slot *s = &((struct ancp_slot *)
					out->slots)[i];

		s->off = get64(r + 0x00);
		s->size = get64(r + 0x08);
		s->lo = get32(r + 0x10);
		s->hi = get32(r + 0x14);
		memcpy(s->name, r + 0x18, 31);
		s->name[31] = 0;
		s->n_names = get32(r + 0x38);
	}
	for (i = 0; i < out->n_bindings; i++) {
		const uint8_t *r = img + ANCP_BIND_OFF +
				   i * ANCP_BIND_STRIDE;
		struct ancp_binding *b = &((struct ancp_binding *)
					   out->bindings)[i];

		b->surface = get32(r + 0x00);
		b->dir = get32(r + 0x04);
		b->slot = get32(r + 0x08);
		b->step = get32(r + 0x0c);
		if (b->dir > 1 || b->slot >= out->n_slots ||
		    b->step >= out->n_steps)
			goto bad;
	}
	{
		const uint8_t *h = img + ANCP_HANDLE_OFF;

		out->n_bank1 = get32(h + 0x00);
		out->n_bank2 = get32(h + 0x04);
		if (out->n_bank1 > ANCP_HANDLE_BANK_CAP ||
		    out->n_bank2 > ANCP_HANDLE_BANK_CAP)
			goto bad;
		for (i = 0; i < out->n_bank1; i++) {
			const uint8_t *r = h + ANCP_HANDLE_BANK1_OFF +
					   i * ANCP_HANDLE_ENTRY_STRIDE;
			struct ancp_handle *e =
				&((struct ancp_handle *)out->bank1)[i];

			e->handle = get32(r + 0x00);
			e->off = get64(r + 0x08);
			e->size = get64(r + 0x10);
		}
		for (i = 0; i < out->n_bank2; i++) {
			const uint8_t *r = h + ANCP_HANDLE_BANK2_OFF +
					   i * ANCP_HANDLE_ENTRY_STRIDE;
			struct ancp_handle *e =
				&((struct ancp_handle *)out->bank2)[i];

			e->handle = get32(r + 0x00);
			e->off = get64(r + 0x08);
			e->size = get64(r + 0x10);
		}
	}
	for (i = 0; i < out->n_slots; i++) {
		((uint32_t *)out->input_set_of)[i] =
			set_ordinal(out->bindings, out->n_bindings, 0,
				    (uint32_t)i);
		((uint32_t *)out->output_set_of)[i] =
			set_ordinal(out->bindings, out->n_bindings, 1,
				    (uint32_t)i);
	}
	return 0;

bad:
oom:
	ancp_plan_free(out);
	return -1;
}
