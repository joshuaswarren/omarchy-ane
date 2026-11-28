/*
 * T8103 register map for the gpu-id payload (GPU milestone 0+1).
 *
 * Sources, all verifiable in-repo:
 *   aurora-linux arch/arm64/boot/dts/apple/t8103.dtsi
 *     gpu@206400000: reg sgx=<0x2 0x4000000 0x1000000>,
 *     asc=<0x2 0x6400000 0x40000>, power-domains=<&ps_gfx>
 *   aurora-linux arch/arm64/boot/dts/apple/t8103-pmgr.dtsi
 *     ps_gfx power-controller@3f8, power-domains=<&ps_pmp>;
 *     ps_pmp power-controller@3d8 (root of the GPU chain)
 *   aurora-linux drivers/gpu/drm/asahi/regs.rs + g18/identity.rs
 *     ID block: ID_VERSION 0xd04000 (family[31:24], variant[23:16]),
 *     ID_COUNTS_1 0xd04010 (cores/cluster[7:0], clusters[15:8],
 *     dies[19:16]), ID_COUNTS_2 0xd04014, CORE_MASK 0xe01500 (3 u32)
 *   aura src/kboot_gpu.c: G15_SGX_* offsets confirm the same block
 *     on newer SoCs; the block is unchanged since G13.
 *   pmgr word semantics identical to baremetal/ane-add/regs.h
 *     (TARGET [3:0], ACTUAL [7:4], BUSY 11, DEV_DISABLE 10,
 *     PS_RESET 12, AUTO_ENABLE 28, WAS_CLKGATED 9, WAS_PWRGATED 8).
 *
 * Golden expectation for the-13-inch-host (M1, T8103, G13G): family 0x4,
 * variant 0x2; counts1 cores/cluster 8, clusters 1, dies 1
 * (aurora-linux hw/t8103.rs: max_num_clusters 1, max_num_cores 8).
 * CORE_MASK word0 = 0x000000ff.
 */

#ifndef GPU_ID_REGS_H
#define GPU_ID_REGS_H

#define PMGR_BASE		0x23b700000UL
#define PMGR_PS_TARGET		0x0000000fU	/* bits [3:0]  */
#define PMGR_PS_ACTUAL		0x000000f0U	/* bits [7:4]  */
#define PMGR_PS_ACTIVE		0xfU
#define PMGR_BUSY		(1U << 11)
#define PMGR_DEV_DISABLE	(1U << 10)
#define PMGR_PS_RESET		(1U << 12)
#define PMGR_AUTO_ENABLE	(1U << 28)
#define PMGR_PS_FLAGS		((1U << 9) | (1U << 8))

/* Power chain, parents first: pmp is the GPU chain root on T8103,
 * gfx hangs off it (t8103-pmgr.dtsi). */
static const unsigned int PMGR_CHAIN[2] = {
	0x3d8,				/* ps_pmp */
	0x3f8,				/* ps_gfx */
};

#define SGX_BASE		0x204000000UL	/* gpu reg[1] "sgx", 16 MiB */
#define ASC_BASE		0x206400000UL	/* gpu reg[0] "asc", unused */

/* Identity block offsets inside the SGX window */
#define SGX_ID_VERSION		0xd04000U	/* family[31:24] variant[23:16] */
#define SGX_ID_UNK08		0xd04008U
#define SGX_ID_COUNTS_1		0xd04010U
#define SGX_ID_COUNTS_2		0xd04014U
#define SGX_ID_UNK18		0xd04018U
#define SGX_ID_CLUSTERS		0xd0401cU
#define SGX_CORE_MASK		0xe01500U	/* 3 x u32 */

#endif /* GPU_ID_REGS_H */
