/* The register-sequence steps: rung 1's PSD power mailbox and rung
 * 3's per-instance tunable walk are request/response against the
 * window map — host-provable with a fake register file. Shared by
 * payload.c and test_reg_step.c (the mmio, clock, delay
 * and log helpers stubbed). The tunable tables live in
 * dart_tunables.h. */

static uint64_t psd_pa(unsigned int slot)
{
	return PSD_BASE + ((uint64_t)slot << 8);
}

static int psd_request(unsigned int slot, uint32_t state)
{
	uint64_t pa = psd_pa(slot);
	uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * PSD_TIMEOUT_MS;

	put_hex("rung1: psd request slot ", slot);
	mmio_w32(pa + PSD_REQUEST, state);
	for (;;) {
		if (mmio_r32(pa + PSD_VALID) & 1) {
			uint32_t st = mmio_r32(pa + PSD_STATUS);
			if ((st & PSD_STATE_MASK) == state) {
				put_hex("  ack status ", st);
				return 0;
			}
		}
		if (cntpct() > deadline) {
			put_hex("  TIMEOUT valid ", mmio_r32(pa + PSD_VALID));
			put_hex("  TIMEOUT diag  ", mmio_r32(pa + PSD_DIAG));
			return -1;
		}
		udelay(100);
	}
}

static uint64_t dart_pa(unsigned int inst)
{
	return DART0_PA + inst * DART_INST_STRIDE;
}

static int dart_apply_tunables(unsigned int inst)
{
	const struct dart_tunable *t;
	unsigned int n, i, changed = 0;
	uint64_t base = dart_pa(inst);

	switch (inst) {
	case 0:	t = dart_tun0; n = DART_TUN0_N; break;
	case 3:	t = dart_tun3; n = DART_TUN3_N; break;
	default:	t = dart_tun12; n = DART_TUN12_N; break;
	}
	for (i = 0; i < n; i++) {
		uint32_t old = mmio_r32(base + t[i].off);
		uint32_t v = (old & ~t[i].mask) | t[i].val;
		if (v != old) {
			put_hex("  tunable changed off ", t[i].off);
			put_hex("    old ", old);
			mmio_w32(dart_pa(inst) + t[i].off, v);
			changed++;
		}
	}
	puts_("rung3: inst "); put_u64(inst); puts_(" tunables changed ");
	put_u64(changed); puts_(" of "); put_u64(n); puts_("\n");
	return 0;
}
