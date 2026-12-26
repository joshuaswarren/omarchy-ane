// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */
#ifndef ANE_STAGED_PIPELINE_H
#define ANE_STAGED_PIPELINE_H

#include <pthread.h>
#include <stddef.h>

#define ANE_STAGE_SLOTS 2

typedef int (*ane_stage_fn)(void *data, size_t slot, size_t request);

struct ane_stage_queue {
	pthread_mutex_t lock;
	pthread_cond_t changed;
	ane_stage_fn evaluate;
	void *data;
	size_t count, ready, retired;
	int error;
};

static inline void *ane_stage_worker(void *opaque)
{
	struct ane_stage_queue *q = opaque;

	for (size_t i = 0; i < q->count; i++) {
		int err;

		pthread_mutex_lock(&q->lock);
		while (q->ready == i && !q->error)
			pthread_cond_wait(&q->changed, &q->lock);
		err = q->error;
		pthread_mutex_unlock(&q->lock);
		if (err)
			break;

		err = q->evaluate(q->data, i % ANE_STAGE_SLOTS, i);
		pthread_mutex_lock(&q->lock);
		if (err && !q->error)
			q->error = err;
		q->retired = i + 1;
		pthread_cond_broadcast(&q->changed);
		pthread_mutex_unlock(&q->lock);
		if (err)
			break;
	}
	return NULL;
}

/* The calling thread fills the next host slot. One persistent worker owns
 * exec and result consumption. A slot is not writable again until that
 * request retires (including its output callback). Both callbacks return
 * 0 or a negative errno. On failure wake the other side and join any
 * in-flight work before returning ownership of the two slots. */
static inline int ane_stage_run(size_t count, void *data, ane_stage_fn prepare,
				ane_stage_fn evaluate)
{
	struct ane_stage_queue q = { .evaluate = evaluate, .data = data,
				     .count = count };
	pthread_t worker;
	int ret;

	if (!count)
		return 0;
	ret = pthread_mutex_init(&q.lock, NULL);
	if (ret)
		return -ret;
	ret = pthread_cond_init(&q.changed, NULL);
	if (ret) {
		pthread_mutex_destroy(&q.lock);
		return -ret;
	}
	ret = pthread_create(&worker, NULL, ane_stage_worker, &q);
	if (ret) {
		ret = -ret;
		goto done;
	}
	for (size_t i = 0; i < count; i++) {
		pthread_mutex_lock(&q.lock);
		while (i - q.retired >= ANE_STAGE_SLOTS && !q.error)
			pthread_cond_wait(&q.changed, &q.lock);
		ret = q.error;
		pthread_mutex_unlock(&q.lock);
		if (ret)
			break;

		ret = prepare(data, i % ANE_STAGE_SLOTS, i);
		pthread_mutex_lock(&q.lock);
		if (ret && !q.error)
			q.error = ret;
		ret = q.error;
		if (!ret)
			q.ready = i + 1;
		pthread_cond_broadcast(&q.changed);
		pthread_mutex_unlock(&q.lock);
		if (ret)
			break;
	}
	pthread_join(worker, NULL);
	ret = q.error;
done:
	pthread_cond_destroy(&q.changed);
	pthread_mutex_destroy(&q.lock);
	return ret;
}
#endif
