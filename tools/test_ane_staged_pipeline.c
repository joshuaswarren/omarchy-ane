// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */
#include <assert.h>
#include <errno.h>
#include <stdio.h>

#include "ane_staged_pipeline.h"

struct fake {
	pthread_mutex_t lock;
	pthread_cond_t changed;
	size_t contents[ANE_STAGE_SLOTS], next;
	int exec_active, staged_during_exec;
};

static int fill(void *opaque, size_t slot, size_t request)
{
	struct fake *f = opaque;

	if (request == 1) {
		pthread_mutex_lock(&f->lock);
		while (!f->exec_active)
			pthread_cond_wait(&f->changed, &f->lock);
		f->contents[slot] = request;
		f->staged_during_exec = 1;
		pthread_cond_signal(&f->changed);
		pthread_mutex_unlock(&f->lock);
	} else {
		f->contents[slot] = request;
	}
	return 0;
}

static int eval(void *opaque, size_t slot, size_t request)
{
	struct fake *f = opaque;

	assert(request == f->next++);
	assert(f->contents[slot] == request);
	if (request == 0) {
		pthread_mutex_lock(&f->lock);
		f->exec_active = 1;
		pthread_cond_signal(&f->changed);
		while (!f->staged_during_exec)
			pthread_cond_wait(&f->changed, &f->lock);
		assert(f->contents[slot] == 0);
		assert(f->contents[1] == 1);
		pthread_mutex_unlock(&f->lock);
	}
	return 0;
}

static int nope(void *opaque, size_t slot, size_t request)
{
	(void)opaque;
	(void)slot;
	(void)request;
	return -EIO;
}

static int track(void *opaque, size_t slot, size_t request)
{
	size_t *count = opaque;

	assert(slot == request % ANE_STAGE_SLOTS);
	++*count;
	return 0;
}

int main(void)
{
	struct fake f = { .lock = PTHREAD_MUTEX_INITIALIZER,
			  .changed = PTHREAD_COND_INITIALIZER };
	size_t calls = 0;

	assert(ane_stage_run(17, &f, fill, eval) == 0);
	assert(f.next == 17 && f.staged_during_exec);
	assert(ane_stage_run(0, &calls, nope, nope) == 0);
	assert(ane_stage_run(10, &calls, nope, track) == -EIO);
	assert(calls == 0); /* a failed stage is never executed */
	assert(ane_stage_run(10, &calls, track, nope) == -EIO);
	assert(calls >= 1 && calls <= 2); /* no reuse after worker failure */
	pthread_cond_destroy(&f.changed);
	pthread_mutex_destroy(&f.lock);
	puts("staged pipeline: overlap, order, slot lifetime and failure propagation passed");
	return 0;
}
