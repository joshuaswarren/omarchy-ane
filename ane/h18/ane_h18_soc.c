// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * ane_h18_soc.c: the T8152 rows (ANE0 complete, ANE1 named but incomplete) and the
 * T8132 diagnostic row. Sources in ane_h18.h.
 */
#include "ane_h18.h"

const struct ane_h18_soc ane_t8152_soc = {
	.name = "t8152",
	.engine_idx = 0,
	.ane_type = 784,
	.row_complete = true,
	.default_fw_path = "apple/h18_ane0_fw_kirkland_j8xx.payload.bin",
	.asc_pa = 0x419600000ULL,
	.asc_size = 0x74000,
	.rvbar_pa = 0x419050000ULL,
	.rvbar_size = 0x4000,
	.mbox_pa = 0x316000000ULL,
	.mbox_size = 0x1c000,
	.engine_pa = 0x418000000ULL,
	.engine_size = 0x2000000,
	.scratch_pa = 0x4198a0000ULL,
	.scratch_size = 0x1000,
	.dart_pa = 0x419800000ULL,
	.dart_size = 0xc000,
	.pmc_voters_pa = ANE_H18_PMC_VOTERS_PA,
	.pmc_voters_size = ANE_H18_PMC_VOTERS_SIZE,
	.pmc_rails_pa = ANE_H18_PMC_RAILS_PA,
	.pmc_rails_size = ANE_H18_PMC_RAILS_SIZE,
	.pmc_dcs_level = ANE_H18_PMC_DCS_MAX,
	.pmc_soc_level = ANE_H18_PMC_SOC_MAX,
	.mbox_num = 12,
	.rvbar_expect = 0x10000000001ULL,
	.psd_slot = { 30, 31 },
	/* /arm-io/ane segment-ranges of the saved M6 ADT: TEXT 0x100014e8000 (0xc4000) at IOVA 0x10000000000, DATA 0x100030c4000 (0x2ac000) at
	 * IOVA 0x10000000000 + 0xc4000. IORVBAR 0x10000000001 is the TEXT IOVA with the valid bit. */
	.fw_seg = {
		{ .pa = 0x100014e8000ULL, .size = 0xc4000, .iova = 0x10000000000ULL, .write = false },
		{ .pa = 0x100030c4000ULL, .size = 0x2ac000, .iova = 0x100000c4000ULL, .write = true },
	},
};

/*
 * T8132 (K114c, M5 Max) ANE0 row. ADT ane0@8000000: ane-type 0x222, seven MMIO windows
 * ([0] 0x5080000000/32M engine, [1] 0x280020000/96K, [2] 0x280060000/16K, [3] 0x284000000/256K,
 * [4] 0x212600000/~16M, [5] 0x5880000000/32M, [6] 0x288030000/16K), interrupts 0x3ba/0x3c7,
 * dart-ane0@9800000 compatible "dart,t8110" (mainlined as apple,t8110-dart) with mappers
 * iso1/iso2. Windows [1]/[3] as mbox/asc are inferred from the T8152 shape (its mbox and asc
 * are separate regions of similar size), not hardware-verified.
 *
 * The register offsets the shipped kernel extension of this SoC uses match the T8152 row
 * where the two can be compared: IORVBAR sits at engine+0x1050000 exactly like the T8152
 * row's rvbar_pa, while the SCRATCH7 candidates differ by which branch serves which
 * codename, so both stay in the stage=reads list. Power on this SoC is the pmgr
 * domains only (the overlay carries ps_ane_mpm, ps_ane_tdbase and ps_ane_cpu and no
 * PMP report cell): the ADT has no ps-ane node and no PSD slot number is derivable,
 * and the
 * RTBuddy endpoint table is keyed on ane-type, not a Linux mbox number, so mbox_num
 * stays 0 until a hardware check names it. row_complete stays false until that check
 * validates the inferred windows.
 */
const struct ane_h18_soc ane_t8132_soc = {
	.name = "t8132",
	.ane_type = 546,
	.row_complete = false,
	.asc_pa = 0x284000000ULL,	/* ADT window [3]; inferred role */
	.asc_size = 0x40000,
	.rvbar_pa = 0x5081050000ULL,	/* engine + 0x1050000, the T8152-consistent offset */
	.rvbar_size = 0x4000,
	.mbox_pa = 0x280020000ULL,	/* ADT window [1]; inferred role */
	.mbox_size = 0x18000,
	.engine_pa = 0x5080000000ULL,	/* ADT window [0], the ane node's own base */
	.engine_size = 0x2000000,
	.scratch_pa = 0x5080000000ULL,	/* SCRATCH7 candidates sit inside the engine window */
	.scratch_size = 0x2000000,
	.dart_pa = 0x509000000ULL,	/* ADT dart-ane0 reg[0], the default mapper */
	.dart_size = 0xc000,
	.mbox_num = 0,			/* unknown: no ADT property names it */
	.rvbar_expect = 0x10000000001ULL, /* TEXT IOVA | valid; the plain convention that boots on the T8152 */
	.psd_slot = { 0, 0 },		/* no PSD slot: power is the pmgr domains, no PMP cell */
	.fw_seg = {
		{ .pa = 0x10000de8000ULL, .size = 0xec000, .iova = 0x10000000000ULL, .write = false },
		{ .pa = 0x100022c4000ULL, .size = 0x280000, .iova = 0x100000ec000ULL, .write = true },
	},
};

/*
 * T8152 ANE1 (ADT /arm-io/ane1, second engine on the same die). Every address
 * below is a hardware-verified ADT value from j873g ane1 / dart-ane1: the ane1
 * node has the same ten-window shape as ane0 with asc at 0x481600000, rvbar at
 * 0x481050000, scratch at engine + 0x18a0000 (0x4818a0000), and the engine
 * block at 0x480000000; mbox is the shared Postoffice page with mailbox
 * channel 13; PSD slots are 32 and 33; ane-type is 784.
 *
 * fw_seg is left zeroed because iBoot DRAM placement varies across builds;
 * ANE1 boots via owned_fw=1 (fw_path=auto selects h18_ane1_fw_kirkland_j8xx)
 * and gracefully degrades stage=boot to stage=dt when owned_fw=0.
 */
const struct ane_h18_soc ane_t8152_ane1_soc = {
	.name = "t8152-ane1",
	.engine_idx = 1,
	.ane_type = 784,
	.row_complete = true,
	.default_fw_path = "apple/h18_ane1_fw_kirkland_j8xx.payload.bin",
	.asc_pa = 0x481600000ULL,
	.asc_size = 0x74000,
	.rvbar_pa = 0x481050000ULL,
	.rvbar_size = 0x4000,
	.mbox_pa = 0x316000000ULL,	/* shared Postoffice window, same as ANE0 */
	.mbox_size = 0x1c000,
	.engine_pa = 0x480000000ULL,
	.engine_size = 0x2000000,
	.scratch_pa = 0x4818a0000ULL,	/* engine + 0x18a0000, verified live on j873g */
	.scratch_size = 0x1000,
	.dart_pa = 0x481800000ULL,	/* dart-ane1 reg[0], the default mapper */
	.dart_size = 0xc000,
	.pmc_voters_pa = ANE_H18_PMC_VOTERS_PA,	/* the PMC table is SoC-global, shared by both engines */
	.pmc_voters_size = ANE_H18_PMC_VOTERS_SIZE,
	.pmc_rails_pa = ANE_H18_PMC_RAILS_PA,
	.pmc_rails_size = ANE_H18_PMC_RAILS_SIZE,
	.pmc_dcs_level = ANE_H18_PMC_DCS_MAX,
	.pmc_soc_level = ANE_H18_PMC_SOC_MAX,
	.mbox_num = 13,
	.rvbar_expect = 0x10000000001ULL,
	.psd_slot = { 32, 33 },
	.fw_seg = {
		{ 0 },
		{ 0 },
	},
};
