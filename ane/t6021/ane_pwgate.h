/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * ane_pwgate.h - what the T8112 probe may do about a closed ANE power gate.
 *
 * The platform power-control path (selector 0x70) writes 0 to PWGATE
 * (the "set" window + 0x8b8) and waits for bits 29:28 to read 0
 * (receipts/2026-10-01-t8112-ane). The driver never wrote it. With the
 * pwgate_open module parameter it writes once, and only when the word reads
 * exactly the closed value the boot firmware leaves (0x30000000). Any other
 * word, including an unmapped window (U32_MAX), refuses without a write.
 *
 * Pure function shared by the kernel probe and tools/test_ane_pwgate.c.
 * Consumers provide u32 and bool. This header includes nothing.
 */
#ifndef __ANE_PWGATE_H__
#define __ANE_PWGATE_H__

#define ANE_PWGATE_CLOSED_MASK	0x30000000U	/* bits 29:28 */
#define ANE_PWGATE_CLOSED_WORD	0x30000000U
#define ANE_PWGATE_WAIT_US	100000

enum ane_pwgate_plan {
	ANE_PWGATE_OPEN,	/* bits 29:28 already clear: go on */
	ANE_PWGATE_WRITE,	/* write 0 once, then wait */
	ANE_PWGATE_REFUSE,	/* refuse before any engine read, no write */
};

static inline enum ane_pwgate_plan ane_pwgate_plan(u32 gate, bool opt_in)
{
	if (!(gate & ANE_PWGATE_CLOSED_MASK))
		return ANE_PWGATE_OPEN;
	if (opt_in && gate == ANE_PWGATE_CLOSED_WORD)
		return ANE_PWGATE_WRITE;
	return ANE_PWGATE_REFUSE;
}

enum ane_probe_opt_err {
	ANE_PROBE_OPTS_OK = 0,
	ANE_PROBE_OPTS_STOP_NEEDS_PWGATE_OPEN,
	ANE_PROBE_OPTS_STOP_NO_PWGATE_SOC,
	ANE_PROBE_OPTS_LEGACY_NEEDS_FW_START,
	ANE_PROBE_OPTS_LEGACY_QUERY_NEEDS_LEGACY,
};

/*
 * Early probe option check, before any allocation, firmware preflight,
 * MMIO map or power-domain raise.
 *
 * With stop_after_pwgate=1 the probe stops cleanly after the PWGATE step and
 * read-only CPU_STATUS/RVBAR check, so the firmware-start and legacy-transport
 * parameters are not reached and do not reject the gate-only probe.
 */
static inline enum ane_probe_opt_err
ane_probe_opts_check(bool stop_after_pwgate, bool pwgate_open,
		     u32 pwgate_off, bool fw_start, bool fw_start_rtb_mode,
		     bool legacy_only, bool legacy_query)
{
	if (stop_after_pwgate) {
		if (!pwgate_open)
			return ANE_PROBE_OPTS_STOP_NEEDS_PWGATE_OPEN;
		if (!pwgate_off)
			return ANE_PROBE_OPTS_STOP_NO_PWGATE_SOC;
		return ANE_PROBE_OPTS_OK;
	}
	if (legacy_only && (!fw_start || fw_start_rtb_mode))
		return ANE_PROBE_OPTS_LEGACY_NEEDS_FW_START;
	if (legacy_query && !legacy_only)
		return ANE_PROBE_OPTS_LEGACY_QUERY_NEEDS_LEGACY;
	return ANE_PROBE_OPTS_OK;
}

#endif /* __ANE_PWGATE_H__ */
