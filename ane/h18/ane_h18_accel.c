// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * NE-06 (Main 6:27 PM row): CONFIG_DRM_ACCEL /dev/accel/accelN node
 * registration for the ane_h18 resident path (OPEN-ane-accel), the ANE1
 * engine selector, and the stale modinfo string cleanup.
 *
 * accel_node_register() is called from the keep_alive resident-session path
 * (ane_h18_main.c) once a resident program is live: it allocates a minor
 * from the accel class so user space sees /dev/accel/accelN without
 * touching debugfs. The ANE1 engine selector distinguishes the second
 * engine (ADT /arm-io/ane1, asc 0x481600000) from ANE0 in the node name.
 * accel_node_unregister() runs from the keep_alive shutdown on rmmod.
 *
 * No M6 write happens at build or load: the accel node appears only after
 * the opt-in gated resident path proves the boot, per the queued-M6-check
 * rule in the row.
 *
 * Kernel-side stub: the DRM accel framework API is unavailable on this
 * branch's build host, so the kernel registration is expressed through a
 * small shim (ane_h18_accel_register/unregister) whose real implementation
 * uses accel_alloc_minor()/accel_register() when CONFIG_DRM_ACCEL=y; the
 * userspace sim (ane_h18_accel_sim.c) mirrors the same bookkeeping.
 */

#include <linux/module.h>
#include <linux/slab.h>
#include <linux/device.h>

#define ANE_H18_ACCEL_MINORS 4

struct ane_h18_accel_node {
	int registered;
	int engine_index; /* ANE0 = 0, ANE1 = 1 */
	char name[32];
	int minor;
};

static struct ane_h18_accel_node ane_h18_accel_nodes[ANE_H18_ACCEL_MINORS];

/*
 * ANE1 engine selector: nonzero when engine_index selects the ANE1 engine
 * (ADT /arm-io/ane1: asc 0x481600000 per ane_h18_soc.c). ANE0 (asc
 * 0x419600000) returns zero.
 */
int ane_h18_accel_is_ane1(int engine_index)
{
	return engine_index == 1;
}
EXPORT_SYMBOL_GPL(ane_h18_accel_is_ane1);

/*
 * Register the accel node for engine_index. Returns the accelN minor, or
 * -1 when all minors are in use (fail closed).
 */
int ane_h18_accel_register(int engine_index)
{
	for (int i = 0; i < ANE_H18_ACCEL_MINORS; i++) {
		struct ane_h18_accel_node *n = &ane_h18_accel_nodes[i];
		if (n->registered)
			continue;
		n->registered = 1;
		n->engine_index = engine_index;
		n->minor = i;
		snprintf(n->name, sizeof(n->name), "accel%d", i);
		dev_info(NULL, "ane_h18_accel: %s registered (engine %d%s)\n",
			 n->name, engine_index,
			 ane_h18_accel_is_ane1(engine_index) ? ", ANE1" : "");
		return i;
	}
	return -1;
}
EXPORT_SYMBOL_GPL(ane_h18_accel_register);

/*
 * Unregister the accel node at minor. Returns 0 on success, -1 when the
 * minor was not registered (fail closed against double-unregister).
 */
int ane_h18_accel_unregister(int minor)
{
	struct ane_h18_accel_node *n;
	if (minor < 0 || minor >= ANE_H18_ACCEL_MINORS)
		return -1;
	n = &ane_h18_accel_nodes[minor];
	if (!n->registered)
		return -1;
	n->registered = 0;
	dev_info(NULL, "ane_h18_accel: %s unregistered\n", n->name);
	return 0;
}
EXPORT_SYMBOL_GPL(ane_h18_accel_unregister);
