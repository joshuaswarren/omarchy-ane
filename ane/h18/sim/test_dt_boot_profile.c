// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * sim/test_dt_boot_profile.c: the boot-capable transient ANE0 profile contract of ane_h18_dt.c.
 * Drives the real ane_h18_dt.c registered for stage=boot: the DT stage gate admits boot, apply
 * uses the boot blob with its own opt-in key, the live AIC phandle is verified before apply, an
 * existing ANE0 node refuses, and removal is refused while the boot owns the applied nodes.
 * The diagnostic profile must stay byte-identical in behavior. This is a unit sim of control
 * flow and gating, not a hardware or device-tree claim.
 */
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <sys/types.h>

typedef uint8_t u8;
typedef unsigned int u32;
#define __user
#define MODULE_STATE_LIVE 0
#define MODULE_STATE_GOING 1
struct module { int state, refs; } owner;
#define THIS_MODULE (&owner)
#define DEFINE_MUTEX(n) int n
#define mutex_lock(p) ((void)(p))
#define mutex_unlock(p) ((void)(p))
struct device_node { const char *full_name; struct device_node *parent; } fake_root, fragment, overlay, soc, live_root, aic;
struct of_overlay_notify_data { struct device_node *overlay, *target; } notification;
struct notifier_block { int (*notifier_call)(struct notifier_block *, unsigned long, void *); };
struct platform_driver { int unused; };
struct dentry { int unused; } entry;
struct file { int unused; };
struct file_operations { struct module *owner; ssize_t (*write)(struct file *, const char *, size_t, loff_t *); };
#define OF_OVERLAY_PRE_APPLY 1
#define NOTIFY_DONE 0
#define notifier_from_errno(r) (r)
#define IS_ERR_OR_NULL(p) (!(p))
#define PTR_ERR(p) (-ENOMEM)
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)
#define smp_load_acquire(p) __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define smp_store_release(p, value) __atomic_store_n((p), (value), __ATOMIC_RELEASE)
static int apply_rc, remove_rc, apply_id, remove_id, apply_calls, remove_calls, registrations, notifications;
static int checks, bad;
static bool existing, board, chip, soc_present, aic_present;
static u32 aic_phandle = 1, aic_cells = 3;
static const char *overlay_key = "ane-t8152-boot";
static const void *last_blob;
static u32 last_blob_size;
static int node_refs;
static const struct file_operations *control;
static struct notifier_block *notifier;
static void __module_get(struct module *m) { ++m->refs; }
static void module_put(struct module *m) { assert(m->refs > 0); --m->refs; }
static bool of_machine_is_compatible(const char *s) { return !strcmp(s, "apple,j873g") ? board : chip; }
static struct device_node *of_find_node_by_path(const char *s) {
	struct device_node *node = NULL;

	if (!strcmp(s, "/soc"))
		node = soc_present ? &soc : NULL;
	else if (!strcmp(s, "/soc/interrupt-controller@301000000"))
		node = aic_present ? &aic : NULL;
	else if (existing && strstr(s, "ane@"))
		node = &soc;
	if (node) ++node_refs;
	return node;
}
static struct device_node *of_find_compatible_node(void *a, void *b, const char *c) {
	(void)a; (void)b; (void)c;
	if (existing) { ++node_refs; return &soc; }
	return NULL;
}
static void of_node_put(struct device_node *p) { if (p) { assert(node_refs > 0); --node_refs; } }
static int of_property_read_string(struct device_node *p, const char *name, const char **out) { (void)p; (void)name; *out = overlay_key; return 0; }
static int of_property_read_u32(struct device_node *p, const char *name, u32 *v) {
	(void)p;
	if (!strcmp(name, "phandle")) { *v = aic_phandle; return 0; }
	if (!strcmp(name, "#interrupt-cells")) { *v = aic_cells; return 0; }
	return -EINVAL;
}
static struct device_node *of_find_node_by_phandle(u32 ph) { (void)ph; return NULL; }
static bool of_device_is_compatible(struct device_node *n, const char *c) { (void)n; (void)c; return false; }
static int of_overlay_fdt_apply(const void *blob, u32 size, int *id, const struct device_node *base) {
	(void)base; assert(size > 40 && ((const u8 *)blob)[0] == 0xd0);
	last_blob = blob; last_blob_size = size;
	++apply_calls;
	int r = notifier->notifier_call(notifier, OF_OVERLAY_PRE_APPLY, &notification);
	if (r) { *id = 7; return r; }
	*id = apply_id; return apply_rc;
}
static int of_overlay_remove(int *id) { ++remove_calls; *id = remove_id; return remove_rc; }
static int of_overlay_notifier_register(struct notifier_block *n) { notifier = n; ++notifications; return 0; }
static int of_overlay_notifier_unregister(struct notifier_block *n) { assert(notifier == n); --notifications; return 0; }
static int platform_driver_register(struct platform_driver *d) { (void)d; ++registrations; return 0; }
static void platform_driver_unregister(struct platform_driver *d) { (void)d; --registrations; }
static struct dentry *debugfs_create_file(const char *n, int mode, void *parent, void *data, const struct file_operations *ops) {
	(void)parent; (void)data; assert(!strcmp(n, "ane_h18_dt") && mode == 0200); control = ops; return &entry;
}
static void debugfs_remove(struct dentry *p) { assert(p == &entry); control = NULL; }
static int copy_from_user(void *d, const void *s, size_t n) { memcpy(d, s, n); return 0; }
bool ane_h18_boot_overlay_owned;
#define ANE_H18_DT_TEST
#include "../ane_h18_dt.c"

extern const u8 ane_h18_dt_boot_blob[];
extern const u8 ane_h18_dt_blob[];

static ssize_t operation(const char *s) {
	loff_t pos = 0; assert(control && control->owner == THIS_MODULE);
	++owner.refs;
	ssize_t r = control->write(NULL, s, strlen(s), &pos);
	--owner.refs;
	return r;
}
static void chk(int ok, const char *name) {
	printf("  %-72s %s\n", name, ok ? "PASS" : "FAIL");
	++checks;
	if (!ok) { ++bad; printf("    FAILDETAIL %s\n", name); }
}
static void reset(struct platform_driver *d, const char *stage) {
	assert(!dt_pinned && !node_refs); memset(&owner, 0, sizeof(owner));
	apply_rc = remove_rc = 0; apply_id = 7; remove_id = 0;
	apply_calls = remove_calls = registrations = notifications = 0;
	existing = false; board = chip = soc_present = true; aic_present = true;
	aic_phandle = 1; aic_cells = 3; overlay_key = "ane-t8152-boot";
	last_blob = NULL; last_blob_size = 0;
	fake_root.parent = NULL; fragment.parent = &fake_root; overlay.parent = &fragment;
	live_root.full_name = ""; live_root.parent = NULL;
	soc.full_name = "soc"; soc.parent = &live_root;
	aic.full_name = "interrupt-controller@301000000"; aic.parent = &soc;
	notification.overlay = &overlay; notification.target = &soc;
	assert(ane_h18_dt_register(d, "t8152", stage) == 0);
}

int main(void)
{
	static struct platform_driver drv;
	int ret;

	setvbuf(stdout, NULL, _IONBF, 0);
	printf("dt-boot-profile:\n");

	/* DTB1: the stage gate admits boot and the apply control exists for it */
	reset(&drv, "boot");
	chk(control != NULL && notifications == 1, "DTB1 stage=boot: the DT apply control registers");
	ret = operation("apply");
	chk(ret > 0, "DTB1 stage=boot: apply succeeds");
	chk(apply_calls == 1 && last_blob == ane_h18_dt_boot_blob, "DTB1 stage=boot: the boot blob is applied, not the diagnostic blob");
	chk(remove_calls == 0, "DTB1 stage=boot: apply does not remove");
	/* the diagnostic blob stays byte-identical and separate */
	chk(ane_h18_dt_blob != ane_h18_dt_boot_blob, "DTB1 the diagnostic and boot blobs are distinct");

	/* DTB2: removal is refused while the boot owns the applied nodes, allowed once it does not */
	ane_h18_boot_overlay_owned = true;
	ret = operation("remove");
	chk(ret == -EBUSY && remove_calls == 0, "DTB2 removal refused with -EBUSY while the boot owns the nodes");
	ane_h18_boot_overlay_owned = false;
	chk(operation("remove") > 0 && remove_calls == 1 && !dt_pinned, "DTB2 removal succeeds once the boot no longer owns the nodes");
	assert(!dt_pinned);

	/* DTB3: the live AIC is verified before apply */
	reset(&drv, "boot");
	aic_phandle = 2;
	chk(operation("apply") == -ENODEV && apply_calls == 0, "DTB3 a live AIC phandle other than 1 refuses the apply before any overlay call");
	reset(&drv, "boot");
	aic_cells = 2;
	chk(operation("apply") == -ENODEV && apply_calls == 0, "DTB3 a non-three-cell AIC refuses the apply");
	reset(&drv, "boot");
	aic_present = false;
	chk(operation("apply") == -ENODEV && apply_calls == 0, "DTB3 a missing AIC node refuses the apply");

	/* DTB4: an existing ANE0 node refuses through the notify guard */
	reset(&drv, "boot");
	existing = true;
	chk(operation("apply") < 0 && apply_calls == 1, "DTB4 an existing ANE0 node refuses the apply (notifier rejects, apply unwound)");

	/* DTB5: a wrong opt-in key on the overlay is ignored by the notify guard */
	reset(&drv, "boot");
	overlay_key = "ane-t8152-diagnostic";
	chk(operation("apply") == -EPERM && apply_calls == 1 && !dt_pinned, "DTB5 the diagnostic opt-in key is refused with -EPERM and the apply unwinds");

	/* DTB7: the boot blob must export no __symbols__ (the retained live tree has none, so a
	 * symbol export fails overlay admission with -EINVAL) while keeping the overlay-local
	 * phandle fixups that relocate psd_ane0/dart_ane0 on apply */
	{
		const u8 *b = ane_h18_dt_boot_blob;
		size_t n = sizeof(ane_h18_dt_boot_blob), k;
		int sym = 0, fix = 0;

		for (k = 0; k + 12 <= n; k++) {
			if (!memcmp(b + k, "__symbols__\0", 12)) sym = 1;
			if (!memcmp(b + k, "__local_fixups__\0", 17 > n - k ? n - k : 17)) fix = fix || !memcmp(b + k, "__local_fixups__", 16);
		}
		chk(!sym, "DTB7 the boot blob exports no __symbols__");
		chk(fix, "DTB7 the boot blob keeps the __local_fixups__ records");
	}

	/* DTB6: the diagnostic profile is unchanged */
	reset(&drv, "dt");
	overlay_key = "ane-t8152-diagnostic";
	chk(operation("apply") > 0 && apply_calls == 1 && last_blob == ane_h18_dt_blob, "DTB6 stage=dt: the diagnostic blob applies with the diagnostic key");

	printf("%s\n", bad ? "DT-BOOT-PROFILE: FAILED" : "DT-BOOT-PROFILE: all checks PASS");
	return bad ? 1 : 0;
}
