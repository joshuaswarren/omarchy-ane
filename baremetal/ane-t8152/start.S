/* ane-t8152 payload entry: stack, bss, keep x0 (FDT or 0), then payload_main().
 * Two entry contracts, one image:
 *   KIS chainload: flat at LOAD_ADDR, registers unspecified, x0 ignored.
 *   Aura stage-2 kernel record: x0 = prepared FDT (physical address),
 *   entered at EL2, MMU and caches off, interrupts masked (see
 *   docs/baremetal-ane-node-first-step.md and aura src/kboot.c
 *   kboot_boot_t8152: entry(kernel), args[0]=dt).
 */

	.section .text._start
	.globl _start
_start:
	/* x0 (FDT or 0) goes to x19 while the bss clear clobbers x0/x1/x9;
	 * fdt_ptr itself sits in .bss, so the store must run after the clear. */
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
	adrp	x1, fdt_ptr
	add	x1, x1, :lo12:fdt_ptr
	str	x19, [x1, #0]

	bl	payload_main

3:	wfe
	b	3b

	.section .bss
	.balign 16
	.globl stack_bottom
stack_bottom:
	.space 65536
	.globl stack_top
stack_top:
