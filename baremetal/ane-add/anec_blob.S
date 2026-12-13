	/* Test-side anec blob: same .incbin seam as start.S. */
	.section .rodata
	.globl anec_blob_start
anec_blob_start:
	.incbin ANEC_PATH
	.globl anec_blob_end
anec_blob_end:

	.section .note.GNU-stack,"",@progbits
