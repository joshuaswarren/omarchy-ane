/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/* Sim shim for the finish-path IRQ: the real kernel gives devm_request_irq,
 * wait_event_timeout and msecs_to_jiffies; the sim harness runs the same wait
 * code on the host, so these reduce to no-ops the harness cannot miss (the
 * sim gates never sleep on an IRQ they do not have). */
#ifndef ANE_H18_SIM_INTERRUPT_H
#define ANE_H18_SIM_INTERRUPT_H

#include <errno.h>

typedef struct { int _unused; } wait_queue_head_t;

enum irqreturn {
	IRQ_NONE = 0,
	IRQ_HANDLED,
};
typedef enum irqreturn irqreturn_t;
typedef irqreturn_t (*irq_handler_t)(int, void *);

#define IRQF_SHARED 0

#define msecs_to_jiffies(ms) ((long)(ms))

#define wait_event_timeout(wq, cond, timeout)                            \
	({                                                               \
		long __t = (long)(timeout);                              \
		while (__t > 0 && !(cond)) {                             \
			usleep_range(1000, 1100);                        \
			__t--;                                           \
		}                                                        \
		__t;                                                     \
	})

struct platform_device;
static inline int platform_get_irq_optional(struct platform_device *pdev, int idx)
{
	(void)pdev;
	(void)idx;
	return -ENXIO; /* the sim never has an IRQ: the poll fallback runs */
}
static inline int devm_request_irq(void *dev, int irq, irq_handler_t h, unsigned long f,
				   const char *name, void *cookie)
{
	(void)dev; (void)irq; (void)h; (void)f; (void)name; (void)cookie;
	return -ENXIO;
}
#define init_waitqueue_head(wq) do { (void)(wq); } while (0)
#define wake_up(wq) do { (void)(wq); } while (0)

/* kernel-side this arrives via linux/compiler_attributes.h; the sim needs
 * it for the guarded dead-code IRQ handler kept for standalone validation */
#ifndef __maybe_unused
#define __maybe_unused __attribute__((unused))
#endif

#endif /* ANE_H18_SIM_INTERRUPT_H */
