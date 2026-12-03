/* The mil-hwxc H18G ANEP pack for the pinned 256-wide fp16 weighted
 * matvec (the device-proven pack, sha256
 * 32e86745d8ab452939efa72f47aaaeeda18a158b4aa49bb9022c6c651c0971cb).
 * Linked as data; rung 6 parses its ANEP records, maps the surfaces
 * into the DARTs and hands their IOVAs to the firmware. */

	.section .rodata
	.globl prog_anep_start
	.globl prog_anep_end
	.balign 16
prog_anep_start:
	.incbin "matvec-h18g.anep"
	.balign 16
prog_anep_end:
