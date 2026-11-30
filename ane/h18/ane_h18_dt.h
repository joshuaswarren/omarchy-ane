/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/* The module registers its platform driver through these two wrappers: for a
 * known opt-in with an allowed stage they arm the device-tree overlay control
 * (debugfs ane_h18_dt) beside the driver; every other opt-in registers the
 * driver exactly like module_platform_driver. */
int ane_h18_dt_register(struct platform_driver *driver, const char *optin, const char *stage);
void ane_h18_dt_unregister(struct platform_driver *driver, const char *optin, const char *stage);

/* t8152 only: the boot stage sets this while it retains the engine, surfaces or
 * the module pin; the overlay removal refuses while it is set. */
extern bool ane_h18_boot_overlay_owned;

/* t8152 only: the power stage calls this when its lifecycle resolves; safe=false
 * keeps the applied nodes owned until reboot recovery. */
void ane_h18_dt_power_complete(bool safe);
