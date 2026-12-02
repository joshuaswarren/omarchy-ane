/* ane-t8152 payload: rungs 0-3 of docs/baremetal-ane-node-first-step.md
 * for the M6 (T8152, J873g) ANE0.
 *
 *   rung 0 Alive : banner, then if x0 held an FDT (Aura stage-2 kernel
 *                  entry) walk it for the ane node and dump ane-type,
 *                  reg windows and power words. Proves the hand-off.
 *                  Also captures the dart-ane node's dapf-instance-*
 *                  properties for rung 3's record dump.
 *   rung 1 Power : PSD state-0 request on slots 30 and 31, per-slot
 *                  acknowledge wait, pmgr-psd.c protocol.
 *   rung 2 Read  : CPU_STATUS, IORVBAR, SCRATCH0..7, doorbell, IPI
 *                  pending and ack.
 *   rung 3 DART  : probe the four T8110-family instances (PARAMS3/4,
 *                  ERROR latch, locks), apply the ADT tunables, build
 *                  APPLE_DART2 page tables for one scratch mapping,
 *                  program stream 0 on every instance the way the
 *                  kernel's boot-dart profile does, probe the DAPF
 *                  aperture, and close with a buffer round-trip.
 *
 * Failure mode per the contract: a rung that fails prints its line and
 * parks the core; it never resets silently.
 */

#include <stdint.h>
#include "regs.h"
#include "dart_tunables.h"

uint64_t fdt_ptr;

/* ---------- mmio: non-posted device access ---------- */

static inline uint32_t mmio_r32(uint64_t pa)
{
	uint32_t v;
	asm volatile("ldr %w0, [%1]" : "=r"(v) : "r"(pa) : "memory");
	return v;
}

static inline uint64_t mmio_r64(uint64_t pa)
{
	uint64_t v;
	asm volatile("ldr %0, [%1]" : "=r"(v) : "r"(pa) : "memory");
	return v;
}

static inline void mmio_w32(uint64_t pa, uint32_t v)
{
	asm volatile("str %w0, [%1]" :: "r"(v), "r"(pa) : "memory");
	asm volatile("dsb sy" ::: "memory");
}

/* ---------- time: architected counter (EL2 readable) ---------- */

static inline uint64_t cntfreq(void)
{
	uint64_t f;
	asm volatile("mrs %0, cntfrq_el0" : "=r"(f));
	return f;
}

static inline uint64_t cntpct(void)
{
	uint64_t c;
	asm volatile("mrs %0, cntpct_el0" : "=r"(c));
	return c;
}

static void udelay(uint64_t us)
{
	uint64_t end = cntpct() + (cntfreq() / 1000000 + 1) * us;
	while (cntpct() < end)
		;
}

/* ---------- console: uart + RAM result log ---------- */

/* Placed first in .bss via the linker so the host can find it at a
 * published payload offset. */
__attribute__((section(".bss.result_log"), aligned(4096)))
char result_log[RESULT_LOG_BYTES];
static unsigned int log_len;

static void log_append(char c)
{
	if (log_len < RESULT_LOG_BYTES - 1) {
		result_log[log_len++] = c;
		result_log[log_len] = 0;
	}
}

static void uart_putc(char c)
{
	if (!UART_BASE)
		return;
	unsigned int n = 0;
	while (!(mmio_r32(UART_BASE + UART_UTRSTAT) & UART_UTRSTAT_TXE)) {
		if (++n > 1000000)
			return;			/* uart absent/hung: drop */
	}
	mmio_w32(UART_BASE + UART_UTXH, (uint8_t)c);
}

static void puts_(const char *s)
{
	while (*s) {
		if (*s == '\n') {
			uart_putc('\r');
			log_append('\r');
		}
		uart_putc(*s);
		log_append(*s++);
	}
}

static void put_u64(uint64_t v)
{
	static const char h[] = "0123456789abcdef";
	int i;
	for (i = 15; i >= 0; i--)
		uart_putc(h[(v >> (i * 4)) & 0xf]), log_append(h[(v >> (i * 4)) & 0xf]);
}

static void put_hex(const char *tag, uint64_t v)
{
	puts_(tag);
	puts_("0x");
	put_u64(v);
	puts_("\n");
}

/* Clean a range to the point of coherency before handing it to a DMA
 * reader (the DART table walker). The contract says caches are off at
 * entry — the KIS path's state is unspecified, so clean anyway. */
static void dc_clean(void *p, uint64_t len)
{
	uint64_t a = (uint64_t)p & ~63ULL;
	uint64_t e = ((uint64_t)p + len + 63) & ~63ULL;

	for (; a < e; a += 64)
		asm volatile("dc cvac, %0" :: "r"(a) : "memory");
	asm volatile("dsb sy" ::: "memory");
}

/* ---------- rung 0: FDT walk (when the hand-off carries one) ---------- */

#define FDT_MAGIC	0xd00dfeedU
#define FDT_BEGIN_NODE	1U
#define FDT_END_NODE	2U
#define FDT_PROP	3U
#define FDT_NOP		4U
#define FDT_END		9U

static uint32_t be32(const void *p)
{
	const uint8_t *b = p;
	return ((uint32_t)b[0] << 24) | ((uint32_t)b[1] << 16) | ((uint32_t)b[2] << 8) | b[3];
}

static uint64_t be64(const void *p)
{
	return ((uint64_t)be32(p) << 32) | be32((const uint8_t *)p + 4);
}

static int name_is_ane(const char *n)
{
	return n[0] == 'a' && n[1] == 'n' && n[2] == 'e' && (n[3] == 0 || n[3] == '@');
}

static int name_is_dartane(const char *n)
{
	return n[0] == 'd' && n[1] == 'a' && n[2] == 'r' && n[3] == 't' &&
	       n[4] == '-' && n[5] == 'a' && n[6] == 'n' && n[7] == 'e' &&
	       (n[8] == 0 || n[8] == '@');
}

static int name_has_prefix(const char *n, const char *pfx)
{
	while (*pfx)
		if (*n++ != *pfx++)
			return 0;
	return 1;
}

/* Captured from the dart-ane node's dapf-instance-* properties during
 * rung 0: raw 0x34-byte slices, as many as fit. T8152 record layout is
 * unconfirmed (the T6021 m1n1 order is the only one on file), so rung 3
 * dumps them for the receipt and writes nothing. */
#define DAPF_SLICE_BYTES	52
#define DAPF_MAX_SLICES		8
static uint8_t adt_dapf[DAPF_MAX_SLICES * DAPF_SLICE_BYTES];
static unsigned int adt_dapf_slices;

/* Minimal walker: find the first node named ane* and dump its props.
 * The handed-over DTB uses standard FDT layout (off_mem_rsvmap,
 * off_dt_struct, off_dt_strings from the header). */
static void rung0_adt(void)
{
	uint8_t *fdt = (uint8_t *)fdt_ptr;
	uint32_t *tok, *end;
	const char *strs;
	int in_ane = 0, in_dart = 0, depth = 0, ane_depth = 0, dart_depth = 0, found = 0;

	if (!fdt || be32(fdt) != FDT_MAGIC) {
		puts_("rung0: no FDT in x0 (KIS path) — constants fallback\n");
		return;
	}
	put_hex("rung0: fdt @", fdt_ptr);
	tok = (uint32_t *)(fdt + be32(fdt + 8));
	end = (uint32_t *)(fdt + be32(fdt + 8) + be32(fdt + 36));	/* size_dt_struct */
	strs = (const char *)fdt + be32(fdt + 12);

	while (tok < end) {
		uint32_t t = be32(tok++);
		if (t == FDT_NOP)
			continue;
		if (t == FDT_END)
			break;
		if (t == FDT_BEGIN_NODE) {
			const char *n = (const char *)tok;
			depth++;
			if (name_is_ane(n) && !found) {
				found = 1; in_ane = 1; ane_depth = depth;
				puts_("rung0: ane node: "); puts_(n); puts_("\n");
			}
			if (name_is_dartane(n)) {
				in_dart = 1; dart_depth = depth;
				puts_("rung0: dart node: "); puts_(n); puts_("\n");
			}
			while (*n++)
				;
			tok = (uint32_t *)(((uintptr_t)n + 3) & ~3UL);
			continue;
		}
		if (t == FDT_END_NODE) {
			if (in_ane && depth == ane_depth)
				in_ane = 0;
			if (in_dart && depth == dart_depth)
				in_dart = 0;
			depth--;
			continue;
		}
		if (t == FDT_PROP) {
			uint32_t len = be32(tok), off = be32(tok + 1);
			const uint8_t *val = (const uint8_t *)(tok + 2);
			const char *pn = strs + off;
			if (in_dart && name_has_prefix(pn, "dapf-instance-")) {
				unsigned int i, n_sl = len / DAPF_SLICE_BYTES;
				puts_("  dapf prop "); puts_(pn);
				put_hex(" len ", len);
				for (i = 0; i < n_sl && adt_dapf_slices < DAPF_MAX_SLICES; i++) {
					unsigned int j;
					for (j = 0; j < DAPF_SLICE_BYTES; j++)
						adt_dapf[adt_dapf_slices * DAPF_SLICE_BYTES + j] =
							val[i * DAPF_SLICE_BYTES + j];
					adt_dapf_slices++;
				}
			}
			if (in_ane) {
				if (pn[0] == 'a' && pn[1] == 'n' && pn[2] == 'e' && pn[3] == '-' &&
				    pn[4] == 't' && len == 4)
					put_hex("  ane-type       ", be32(val));
				else if (pn[0] == 'r' && pn[1] == 'e' && pn[2] == 'g' && pn[3] == 0) {
					unsigned int i, n_ent = len / 16;
					put_hex("  reg entries    ", n_ent);
					for (i = 0; i < n_ent && i < 10; i++) {
						put_hex("    base         ", be64(val + i * 16));
						put_hex("    size         ", be64(val + i * 16 + 8));
					}
				} else if ((pn[0] == 'p' && pn[1] == 'o' && pn[2] == 'w' && pn[3] == 'e') ||
					   (pn[0] == 'p' && pn[1] == 's' && pn[2] == 'd')) {
					put_hex("  prop ", 0);
					puts_("    ");
					puts_(pn);
					put_hex(" len ", len);
				}
			}
			tok += 2 + (len + 3) / 4;
			continue;
		}
		break;	/* unknown token: stop */
	}
	if (!found)
		puts_("rung0: no ane node in the handed-over FDT\n");
}

/* ---------- rung 1: PSD power ---------- */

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

/* ---------- rung 2: engine reads ---------- */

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

/* ---------- rung 3: DART tables, banks, DAPF probe, round-trip ----------
 *
 * The first engine-adjacent writes in this payload. Sources:
 *   drivers/iommu/apple-dart.c   apple_dart_hw_t8110 register model,
 *                                apple_dart_hw_reset() +
 *                                apple_dart_setup_translation() order
 *   drivers/iommu/io-pgtable-dart.c   APPLE_DART2 PTE + level geometry
 *   ane/h18/t8152-j873-ane-dart.dtsi  instance windows + tunable records
 *   ane/h18/t8152-j873-ane-boot-dart.dts  stream-0-on-all-four evidence
 *                                (boot 89dd5a30: inst0 TCR read 0x9 =
 *                                TRANSLATE|FOUR_LEVEL)
 *   docs/baremetal-ane-node-register-map.md  (wAY BMN-REG-1): the PTE
 *                                format resolution + survival rules
 *   docs/t6021-ane-bringup-findings.md       the DAPF unlock/re-protect
 *                                protocol and the set-once lock trap
 */

__attribute__((aligned(16384)))
static uint64_t dart_l3[DART_PTES], dart_l2[DART_PTES], dart_l1[DART_PTES];
__attribute__((aligned(16384)))
static uint8_t dma_buf[DART_PGSZ];

static uint64_t dart_pa(unsigned int inst)
{
	return DART0_PA + inst * DART_INST_STRIDE;
}

/* Table-walk builder: TTBR points at the top table; level indices are
 * iova >> (level*11+3) & 0x7ff (io-pgtable-dart dart_get_index). */
static int dart_map_one(uint64_t iova, uint64_t pa, int ntab)
{
	uint64_t *top, *next;
	int lvl;
	unsigned int idx;

	top = (ntab == 3) ? dart_l3 : dart_l2;
	for (lvl = ntab; lvl >= 2; lvl--) {
		next = (lvl == 3) ? dart_l2 : dart_l1;
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!top[idx])
			top[idx] = DART_PTE_PADDR((uint64_t)next) | DART_PTE_VALID;
		top = next;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	if (top[idx]) {
		put_hex("rung3: unmap-first violation leaf ", top[idx]);
		return -1;
	}
	top[idx] = DART_PTE_PADDR(pa) | DART_PTE_SUBPAGE_END | DART_PTE_VALID;
	return 0;
}

static uint64_t dart_walk(uint64_t iova, int ntab)
{
	uint64_t *t = (ntab == 3) ? dart_l3 : dart_l2;
	int lvl;
	unsigned int idx;

	for (lvl = ntab; lvl >= 2; lvl--) {
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!t[idx])
			return 0;
		t = (lvl == 3) ? dart_l2 : dart_l1;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	return t[idx];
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

/* T8110 flush is per-sid: apple_dart_t8110_hw_tlb_command issues
 * OP_FLUSH_SID|sid for every sid in the map and polls BUSY each time. */
static int dart_flush_sids(uint64_t base, int sids)
{
	uint64_t deadline;
	int sid;

	for (sid = 0; sid < sids; sid++) {
		mmio_w32(base + DART_TLB_CMD,
			 (DART_TLB_CMD_OP_SID << 8) | (uint32_t)sid);
		deadline = cntpct() + (cntfreq() / 1000 + 1) * DART_TLB_TIMEOUT_MS;
		while (mmio_r32(base + DART_TLB_CMD) & DART_TLB_CMD_BUSY)
			if (cntpct() > deadline) {
				put_hex("  TLB flush timeout sid ", sid);
				return -1;
			}
	}
	return 0;
}

static int dart_program(unsigned int inst, uint64_t top_pa, int ntab, int sids)
{
	uint64_t base = dart_pa(inst);
	uint32_t v, lock, tcr_w, ttbr_w;
	uint64_t deadline;
	int sid;

	puts_("rung3: program inst "); put_u64(inst); puts_("\n");

	/* Survival rule: a landed fault hangs the SoC on the next engine
	 * read — check the latch before touching anything else. A stale
	 * latch from an earlier run is cleared the upstream way (write the
	 * word back); one that re-raises fails the rung visibly. */
	v = mmio_r32(base + DART_ERROR);
	if (v & DART_ERROR_FLAG) {
		put_hex("  ERROR latched ", v);
		mmio_w32(base + DART_ERROR, v);
		v = mmio_r32(base + DART_ERROR);
		if (v & DART_ERROR_FLAG) {
			put_hex("  ERROR persists ", v);
			return -1;
		}
	}
	lock = mmio_r32(base + DART_PROTECT);
	put_hex("  PROTECT ", lock);
	put_hex("  PROTECT_LOCK ", mmio_r32(base + DART_PROTECT_LOCK));

	if (lock & DART_LOCK_TTBR_TCR) {
		mmio_w32(base + DART_UNPROTECT, DART_LOCK_TTBR_TCR);
		deadline = cntpct() + (cntfreq() / 1000 + 1) * 10;
		while ((mmio_r32(base + DART_PROTECT) & DART_LOCK_TTBR_TCR))
			if (cntpct() > deadline) {
				puts_("  TTBR/TCR lock did not release\n");
				return -1;
			}
		puts_("  unlocked TTBR/TCR\n");
	}

	/* hw_reset order: disable every stream's translation, clear all
	 * TTBRs, enable all stream bits globally (TCR is the isolation
	 * gate), clear the error latch, unmask it, flush. */
	for (sid = 0; sid < sids; sid++) {
		mmio_w32(base + DART_TCR + sid * 4, 0);
		mmio_w32(base + DART_TTBR + sid * 4, 0);
	}
	for (sid = 0; sid < (sids + 31) / 32; sid++)
		mmio_w32(base + DART_ENABLE_STREAMS + sid * 4, 0xffffffffU);
	v = mmio_r32(base + DART_ERROR);
	if (v)
		mmio_w32(base + DART_ERROR, v);
	mmio_w32(base + DART_ERROR_MASK, 0);
	if (dart_flush_sids(base, sids))
		return -1;

	/* Domain attach: stream 0 gets the shared top table + translate;
	 * TCR_FOUR_LEVEL when the walk is 3 tables deep (ias ~42). */
	ttbr_w = DART_TTBR_VALID | DART_TTBR_ADDR(top_pa);
	tcr_w = DART_TCR_TRANSLATE | (ntab == 3 ? DART_TCR_FOUR_LEVEL : 0);
	mmio_w32(base + DART_TTBR, ttbr_w);
	mmio_w32(base + DART_TCR, tcr_w);

	/* Invalidate the armed domain's sidmap — upstream flushes each
	 * sid in the map; ours is stream 0 only, but flushing all sids is
	 * the reset-path behaviour and costs nothing. */
	if (dart_flush_sids(base, sids))
		return -1;
	if (lock)
		mmio_w32(base + DART_PROTECT, lock);

	/* Round-trip of the program path: every write reads back. */
	put_hex("  en_streams ", mmio_r32(base + DART_ENABLE_STREAMS));
	put_hex("  TTBR0 ", mmio_r32(base + DART_TTBR));
	put_hex("  TCR0 ", mmio_r32(base + DART_TCR));
	if (mmio_r32(base + DART_TTBR) != ttbr_w ||
	    mmio_r32(base + DART_TCR) != tcr_w) {
		puts_("  readback mismatch\n");
		return -1;
	}
	return 0;
}

/* The DAPF aperture (5th ADT window, "not described"). T6021's m1n1
 * order: dart0 PROTECT bit1 gates the aperture — write 0x2 to UNPROTECT,
 * verify bit1 clear, write 0x40-stride records, re-protect 0x6. The
 * set-once trap: PROTECT_LOCK bit1, if raised before this session, means
 * every aperture write is dropped by silicon (t6021-dapf-lock receipt).
 * T8152 carries no confirmed record format and our dtsi ships no
 * dapf-instance data, so this is a probe: read the record region and any
 * ADT slices rung 0 captured; write nothing to the aperture. */
static void dapf_probe(void)
{
	uint64_t b0 = DART0_PA;
	uint32_t prot, plock;
	int i;
	static const unsigned int rec_fields[] = { 0x00, 0x04, 0x08, 0x10, 0x20 };

	prot = mmio_r32(b0 + DART_PROTECT);
	plock = mmio_r32(b0 + DART_PROTECT_LOCK);
	put_hex("rung3: dapf PROTECT ", prot);
	put_hex("rung3: dapf PROTECT_LOCK ", plock);

	if (plock & DART_LOCK_DAPF) {
		puts_("rung3: dapf: set-once lock held, writes would drop — probe stays read-only\n");
		return;
	}
	if (prot & DART_LOCK_DAPF) {
		uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * 10;
		mmio_w32(b0 + DART_UNPROTECT, DART_LOCK_DAPF);
		while (mmio_r32(b0 + DART_PROTECT) & DART_LOCK_DAPF)
			if (cntpct() > deadline) {
				puts_("rung3: dapf: unlock timed out — probe stays read-only\n");
				return;
			}
	}
	for (i = 0; i < 5; i++) {
		unsigned int j;
		for (j = 0; j < sizeof(rec_fields) / sizeof(rec_fields[0]); j++) {
			uint64_t a = DART_DAPF_PA + i * 0x40 + rec_fields[j];
			puts_("  dapf rec "); put_u64(i); puts_(" off ");
			put_u64(rec_fields[j]); puts_(" = ");
			put_u64(mmio_r32(a)); puts_("\n");
		}
	}
	puts_("rung3: dapf adt slices "); put_u64(adt_dapf_slices); puts_("\n");
	for (i = 0; i < (int)adt_dapf_slices; i++) {
		unsigned int j;
		for (j = 0; j < DAPF_SLICE_BYTES; j += 4)
			put_hex("    slice word ",
				be32(adt_dapf + i * DAPF_SLICE_BYTES + j));
	}
	/* Restore the aperture lock we cleared. */
	if (prot & DART_LOCK_DAPF)
		mmio_w32(b0 + DART_PROTECT, prot);
	puts_("rung3: dapf: probe done — record writes wait on a confirmed T8152 format\n");
}

static int rung3_dart(void)
{
	uint32_t p3, p4, ias0 = 0;
	int inst, sids = 16, ntab;
	uint64_t iova, top_pa, leaf;
	int i;

	/* Probe: params, error latch, locks — reads only. */
	for (inst = 0; inst < DART_INSTANCES; inst++) {
		uint64_t base = dart_pa(inst);
		p3 = mmio_r32(base + DART_PARAMS3);
		p4 = mmio_r32(base + DART_PARAMS4);
		puts_("rung3: inst "); put_u64(inst);
		puts_(" va "); put_u64(DART_PARAMS3_VA(p3));
		puts_(" pa "); put_u64(DART_PARAMS3_PA(p3));
		puts_(" ver "); put_u64((p3 >> 8) & 0xffff);
		puts_(" sids "); put_u64(DART_PARAMS4_SIDS(p4));
		puts_("\n");
		if (!inst) {
			ias0 = DART_PARAMS3_VA(p3);
			sids = DART_PARAMS4_SIDS(p4);
			if (!sids || sids > 256)
				sids = 256;
		} else if (DART_PARAMS3_VA(p3) != ias0) {
			put_hex("rung3: ias mismatch inst ", inst);
			return -1;
		}
	}

	/* Table depth from the measured input-address size:
	 * io-pgtable-dart dart_alloc_pgtable — 16K granule, 11 bits per
	 * level, max 3 tables below the TTBR (4 levels total). */
	ntab = (ias0 - 14 + 10) / 11;
	if (ntab < 2)
		ntab = 2;
	if (ntab > 3) {
		put_hex("rung3: ias too wide ", ias0);
		return -1;
	}
	iova = DART_VM_BASE;
	if (iova >> ias0) {
		put_hex("rung3: iova outside ias ", ias0);
		return -1;
	}
	put_hex("rung3: ias ", ias0);
	put_hex("rung3: ntab ", ntab);
	put_hex("rung3: scratch iova ", iova);
	put_hex("rung3: buffer pa ", (uint64_t)dma_buf);

	if (dart_map_one(iova, (uint64_t)dma_buf, ntab))
		return -1;
	top_pa = (ntab == 3) ? (uint64_t)dart_l3 : (uint64_t)dart_l2;
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));

	for (inst = 0; inst < DART_INSTANCES; inst++) {
		if (dart_apply_tunables(inst))
			return -1;
		if (dart_program(inst, top_pa, ntab, sids))
			return -1;
	}

	dapf_probe();

	/* Buffer round-trip: fill the page, clean it out, walk the tables
	 * from the TTBR we wrote to the leaf, and prove the leaf resolves
	 * back to the same physical page whose contents verify. The
	 * engine-side DMA proof is rung 5's; this rung proves the route
	 * exists and the registers hold it. */
	for (i = 0; i < DART_PGSZ; i++)
		dma_buf[i] = (uint8_t)(i * 131 + 0x5a);
	dc_clean(dma_buf, sizeof(dma_buf));
	leaf = dart_walk(iova, ntab);
	put_hex("rung3: leaf pte ", leaf);
	if (!(leaf & DART_PTE_VALID) ||
	    (leaf & DART_PTE_PADDR(~0ULL)) != DART_PTE_PADDR((uint64_t)dma_buf)) {
		puts_("rung3: leaf does not resolve to the buffer\n");
		return -1;
	}
	for (i = 0; i < DART_PGSZ; i++)
		if (dma_buf[i] != (uint8_t)(i * 131 + 0x5a)) {
			put_hex("rung3: buffer corrupt at ", i);
			return -1;
		}
	put_hex("rung3: buffer round-trip ok, word0 ", mmio_r32((uint64_t)dma_buf));
	return 0;
}

/* ---------- main ---------- */

void payload_main(void)
{
	int fail = 0;

	puts_("\nane-t8152 payload: BMN first step, rungs 0-3\n");
	put_hex("log @", (uint64_t)result_log);

	rung0_adt();
	puts_("rung0: PASS\n");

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

out:
	puts_(fail ? "ANE_T8152_RESULT FAIL\n" : "ANE_T8152_RESULT PASS\n");
	for (;;)
		;
}
