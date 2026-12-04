/* SPDX-License-Identifier: MIT */
/* Copyright 2026 Joshua Warren */
/* See ane_chain_plan.h - byte-identical emitters for the Python
 * builder's ANCP image, handle table and prime requests. */
#include "ane_chain_plan.h"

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
