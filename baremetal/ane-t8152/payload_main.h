#ifndef PAYLOAD_MAIN_H
#define PAYLOAD_MAIN_H

static void rung2_reads(void)
{
	int i;
	put_hex("rung2: CPU_STATUS  ", mmio_r32(ASC_CPU_STATUS));
	put_hex("rung2: IORVBAR     ", mmio_r64(ASC_RVBAR));
	for (i = 0; i < 8; i++) {
		puts_("  SCRATCH"); put_u64(i); puts_("        ");
		puts_("0x"); put_u64(mmio_r32(MBI_SCRATCH(i))); puts_("\n");
	}
	put_hex("rung2: DOORBELL    ", mmio_r32(MBI_DOORBELL));
	put_hex("rung2: IPI_PENDING ", mmio_r32(MBI_IPI_PENDING));
	put_hex("rung2: IPI_ACK     ", mmio_r32(MBI_IPI_ACK));
	put_hex("rung2: POFF_STATUS ", mmio_r32(POFFICE_STATUS));
}


void payload_main(void)
{
	int fail = 0;

	puts_("\nane-t8152 payload: BMN first step, rungs 0-6\n");
	put_hex("log @", (uint64_t)result_log);

	if (rung0_adt())
		puts_("rung0: PASS\n");
	else {
		puts_("rung0: FAIL (devtree walked, no ane* node)\n");
		fail = 1;
	}

	if (psd_request(PSD_SLOT0, PSD_P0_RUN))
		fail = 1;
	if (psd_request(PSD_SLOT1, PSD_P0_RUN))
		fail = 1;
	if (fail)
		goto out;
	puts_("rung1: PASS\n");

	rung2_reads();
	puts_("rung2: PASS\n");

	if (rung3_dart()) {
		puts_("rung3: FAIL\n");
		fail = 1;
		goto out;
	}
	puts_("rung3: PASS\n");

	if (rung4_rtkit()) {
		puts_("rung4: FAIL\n");
		fail = 1;
		goto out;
	}
	puts_("rung4: PASS\n");

	if (rung5_handshake()) {
		puts_("rung5: FAIL\n");
		fail = 1;
		goto out;
	}
	puts_("rung5: PASS\n");

	if (rung6_prog()) {
		puts_("rung6: FAIL\n");
		fail = 1;
		goto out;
	}
	puts_("rung6: PASS\n");

out:
	puts_(fail ? "ANE_T8152_RESULT FAIL\n" : "ANE_T8152_RESULT PASS\n");
	for (;;)
		;
}

#endif
