/* ane-t8152 payload entry: stack, bss, resolve the ADT pointer, then
 * payload_main(). Two documented loader entries, one flat image:
 *
 *   offset 0x000 — aura stage-2 kernel record: x0 = prepared FDT
 *                  (physical address), EL2, MMU/caches off, DAIF masked.
 *   offset 0x800 — aura chainload stub `br x4`: x0 = BootArgs phys;
 *                  the ADT is at boot_args.devtree (+0x60), x1..x4
 *                  are stub residue and are not read.
 *
 * The chainload route is the only documented bare-metal Stage-2 path
 * (docs/baremetal-ane-node-entry-contract.md, aura src/chainload.c):
 * the stub copies the staged image to new_base and jumps to
 * new_base + 0x800, so this image places its second entry trampoline
 * exactly there. The kernel-record arm stays reachable through the
 * offset-0 entry for a packaged Image record.
 * (see docs/baremetal-ane-node-first-step.md and aura src/kboot.c
 * kboot_boot_t8152: entry(kernel), args[0]=dt for the kernel path.)
 */

.equ	ADT_PTR_OFF, 0x60

	.section .text._start
	.globl _start

	/* offset 0x0 — kernel-record entry: x0 = prepared FDT */
	b	entry_fdt
	.space	0x800 - 4, 0

	/* offset 0x800 — chainload stub entry: x0 = BootArgs phys */
	b	entry_bootargs

entry_fdt:
	mov	x20, #1			/* x0 is the FDT itself */
	b	_start
entry_bootargs:
	mov	x20, #0			/* x0 is BootArgs; ADT at +0x60 */

_start:
	/* x0 (FDT or BootArgs) goes to x19, mode to x20, while the bss
	 * clear clobbers x0/x1/x9; fdt_ptr, entry_mode and fdt_size sit
	 * in .bss, so the stores must run after the clear. */
	mov	x19, x0

	adrp	x0, stack_top
	add	x0, x0, :lo12:stack_top
	mov	sp, x0

	adrp	x0, bss_start
	add	x0, x0, :lo12:bss_start
	adrp	x1, bss_end
	add	x1, x1, :lo12:bss_end
	sub	x1, x1, x0
	mov	x9, xzr
1:	cmp	x9, x1
	b.hs	2f
	str	xzr, [x0, x9]
	add	x9, x9, #8
	b	1b
2:
	/* resolve the hand-off: the kernel-record route (mode != 0)
	 * hands the FDT in x0. The chainload route leaves the ADT pointer
	 * (u64) and devtree_size (u32) at ADT_PTR_OFF/+0x68 in the boot
	 * structure, per the entry contract. The size must load as a
	 * 32-bit word — an ldp pair would put cmdline[0..3] in the high
	 * half and inflate fdt_size past the walker's bounds. */
	mov	x21, xzr			/* fdt_size = 0 on the FDT route */
	cbnz	x20, 3f
	ldr	w21, [x19, #ADT_PTR_OFF + 8]
	ldr	x19, [x19, #ADT_PTR_OFF]
3:
	adrp	x1, fdt_ptr
	add	x1, x1, :lo12:fdt_ptr
	str	x19, [x1, #0]
	adrp	x1, entry_mode
	add	x1, x1, :lo12:entry_mode
	str	x20, [x1, #0]
	adrp	x1, fdt_size
	add	x1, x1, :lo12:fdt_size
	str	x21, [x1, #0]

	bl	payload_main

4:	wfe
	b	4b

	.section .bss
	.balign 16
	.globl stack_bottom
stack_bottom:
	.space 65536
	.globl stack_top
stack_top:
