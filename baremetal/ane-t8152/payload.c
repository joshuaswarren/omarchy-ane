/* ane-t8152 payload: rungs 0-5 of docs/baremetal-ane-node-first-step.md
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
 *   rung 4 HELLO : verify iBoot left IORVBAR at the preload IOVA, set
 *                  CPU_CONTROL.RUN, and run the RTKit management
 *                  exchange on the Postoffice alias channel (HELLO v12
 *                  reply, EPMAP answer + endpoint start, AP power ON) —
 *                  the kernel's rtkit_start scope. RUN comes early
 *                  here: HELLO has no sender until the coprocessor
 *                  runs, and the kernel does the same inside
 *                  ane_h18_core_start. The RVBAR write stays with
 *                  rung 5: iBoot already leaves the expected value.
 *   rung 5 Start : the shipped-system SCRATCH handshake — carve the
 *                  surfaces the firmware asks for, publish the
 *                  0x174-byte init block, wake it, take the channel
 *                  table, own the H2T rings, READY in SCRATCH3 and
 *                  answer SHAREDMALLOC through the settle — the
 *                  kernel's handshake=1 + hs_chan=1 scope.
 *
 * Failure mode per the contract: a rung that fails prints its line and
 * parks the core; it never resets silently.
 */

#include <stdint.h>
#include "regs.h"
#include "dart_tunables.h"

uint64_t fdt_ptr;
uint64_t entry_mode;	/* start.S: 0 = chainload (x0 = BootArgs), else kernel record (x0 = FDT) */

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

/* 128-bit doorbell record (lo + hi) — the TLBI aperture's atom */
static inline void mmio_w128(uint64_t pa, uint64_t lo, uint64_t hi)
{
	asm volatile("stp %0, %1, [%2]" :: "r"(lo), "r"(hi), "r"(pa) : "memory");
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

/* The mirror for firmware-written data the host is about to read. */
static void dc_inval(void *p, uint64_t len)
{
	uint64_t a = (uint64_t)p & ~63ULL;
	uint64_t e = ((uint64_t)p + len + 63) & ~63ULL;

	for (; a < e; a += 64)
		asm volatile("dc ivac, %0" :: "r"(a) : "memory");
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

/* The handed-over FDT carries ADT node names verbatim: "ane0" (and
 * "ane1" on dual-ANE parts), "dart-ane0" — not the Linux-style
 * "ane@419600000" unit-address form. Accept a digit or '@' (or end)
 * after the prefix; the earlier NUL/'@'-only matcher missed the real
 * nodes and the walk found nothing (BMN-AUDIT-4). */
static int name_is_ane(const char *n)
{
	return n[0] == 'a' && n[1] == 'n' && n[2] == 'e' &&
	       (n[3] == 0 || n[3] == '@' || (n[3] >= '0' && n[3] <= '9'));
}

static int name_is_dartane(const char *n)
{
	return n[0] == 'd' && n[1] == 'a' && n[2] == 'r' && n[3] == 't' &&
	       n[4] == '-' && n[5] == 'a' && n[6] == 'n' && n[7] == 'e' &&
	       (n[8] == 0 || n[8] == '@' || (n[8] >= '0' && n[8] <= '9'));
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

/* Minimal walker: find every node named ane* and dump its props —
 * T8152 ships ane0 and ane1, and the spec asks for `ane*` props, not
 * the first match (BMN-AUDIT-4). The handed-over DTB uses standard
 * FDT layout (off_mem_rsvmap, off_dt_struct, off_dt_strings from the
 * header). */
static int rung0_adt(void)
{
	uint8_t *fdt = (uint8_t *)fdt_ptr;
	uint32_t *tok, *end;
	const char *strs;
	int in_ane = 0, in_dart = 0, depth = 0, ane_depth = 0, dart_depth = 0, found = 0;

	if (!fdt || be32(fdt) != FDT_MAGIC) {
		if (entry_mode)
			puts_("rung0: no FDT in x0 — constants fallback\n");
		else
			puts_("rung0: chainload ADT hand-off (no FDT parse) —"
			      " constants fallback\n");
		return 1;	/* documented constants fallback: the rung is green */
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
			if (name_is_ane(n) && !in_ane) {
				found = 1; in_ane = 1; ane_depth = depth;
				puts_("rung0: ane node: "); puts_(n); puts_("\n");
			}
			if (name_is_dartane(n) && !in_dart) {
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
	if (!found) {
		puts_("rung0: no ane node in the handed-over FDT\n");
		return 0;	/* a walked FDT with no ane* node fails the rung */
	}
	return 1;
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
static int dart_ntab, dart_sids;	/* rung 3's table depth and stream count, for rung 4's flush */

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

static void dart_unmap_one(uint64_t iova, int ntab)
{
	uint64_t *t = (ntab == 3) ? dart_l3 : dart_l2;
	int lvl;
	unsigned int idx;

	for (lvl = ntab; lvl >= 2; lvl--) {
		idx = (iova >> DART_LEVEL_SHIFT(lvl)) & (DART_PTES - 1);
		if (!t[idx])
			return;
		t = (lvl == 3) ? dart_l2 : dart_l1;
	}
	idx = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	t[idx] = 0;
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

/* gen3/SPTM invalidation is the shared TLBI doorbell, not the DART's
 * 0x80 command — on gen3 that register answers translation queries
 * instead of flushing (register map; aurora apple-dart.c). For each
 * sid write the 16-byte record (lo + zero) to the dart-tlbi-aperture,
 * lo = VALID | route | sid, route read back from DART +0x4604, then
 * broadcast tlbi vale1os — the DART snoops that for its TLB. */
static int dart_flush_sids(uint64_t base, int sids)
{
	uint32_t route = mmio_r32(base + DART_TLBI_ROUTE) & 0xf;
	int sid;

	/* Aurora's apple_dart_gen3_hw_invalidate_tlb pairs the doorbell
	 * record with its own tlbi per SID; batching the writes then
	 * issuing one tlbi only invalidates the last SID (w7B finding 1).
	 * Also guard HCR_EL2: under VHE Aurora clears TGE so the broadcast
	 * tlbi applies to the expected regime (w7B finding 2); save,
	 * clear TGE (bit 27), flush, restore. */
	uint64_t hcr;
	asm volatile("mrs %0, hcr_el2" : "=r"(hcr));
	uint64_t hcr_saved = hcr;
	if (hcr & (1ULL << 27)) {
		hcr &= ~(1ULL << 27);
		asm volatile("msr hcr_el2, %0" :: "r"(hcr));
		asm volatile("isb" ::: "memory");
	}
	for (sid = 0; sid < sids; sid++) {
		mmio_w128(DART_TLBI_APERTURE,
			  DART_TLBI_VALID |
			  ((uint64_t)route << DART_TLBI_ROUTE_SHIFT) |
			  ((uint64_t)sid << DART_TLBI_SID_SHIFT), 0);
		/* tlbi vale1os, xzr — one per SID doorbell record.
		 * .inst because older assemblers lack the alias. */
		asm volatile(".inst 0xd50881bf" ::: "memory");
		asm volatile("dsb sy" ::: "memory");
	}
	if (hcr_saved != hcr) {
		asm volatile("msr hcr_el2, %0" :: "r"(hcr_saved));
		asm volatile("isb" ::: "memory");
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
	iova = DART_BUF_IOVA;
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
	dart_ntab = ntab;
	dart_sids = sids;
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
	/* The scratch page was the proof, not a held window: drop its
	 * leaf so rung 5's handshake surfaces can take this span. */
	dart_unmap_one(iova, ntab);
	dc_clean(dart_l1, sizeof(dart_l1));
	return 0;
}

/* ---------- rung 4: Postoffice + RTKit management handshake ----------
 *
 * Sources:
 *   ane/h18/ane_h18.h:58-62,154-172  alias channel address, counted-FIFO
 *                                  status fields, RTKit type table
 *   ane/h18/ane_h18_main.c           ane_h18_po_load16/po_store16 (one
 *                                  paired 16-byte access per message),
 *                                  ane_h18_rtkit_step + the rtkit_start
 *                                  replies, ane_h18_core_start's RUN
 *                                  then poll order
 *   linux-aurora drivers/soc/apple/{mailbox.c,rtkit.c}  the dialect
 *
 * HELLO has no sender until the coprocessor runs, so this rung owns the
 * CPU_CONTROL.RUN write — the first engine-side write of the payload.
 * The posted-write trap applies: the write goes through the same
 * non-posted device access the rest of the payload uses. The RVBAR
 * write stays with rung 5; this rung only verifies iBoot left the
 * preload IOVA there, maps the staged firmware segments into the
 * payload's DART tables at their IOVAs, and fails visibly if the
 * staging is absent. */

static void po_load16(uint64_t pa, uint32_t w[4])
{
	uint64_t lo, hi;
	asm volatile("ldp %0, %1, [%2]" : "=&r"(lo), "=&r"(hi) : "r"(pa) : "memory");
	asm volatile("dmb sy" ::: "memory");
	w[0] = (uint32_t)lo;
	w[1] = (uint32_t)(lo >> 32);
	w[2] = (uint32_t)hi;
	w[3] = (uint32_t)(hi >> 32);
}

static void po_store16(uint64_t pa, const uint32_t w[4])
{
	uint64_t lo = ((uint64_t)w[1] << 32) | w[0];
	uint64_t hi = ((uint64_t)w[3] << 32) | w[2];
	asm volatile("dsb sy" ::: "memory");
	asm volatile("stp %0, %1, [%2]" :: "r"(lo), "r"(hi), "r"(pa) : "memory");
	asm volatile("dsb sy" ::: "memory");
}

/* Store one management message (endpoint 0) in TX as one paired store,
 * waiting briefly for a free slot; the firmware drains TX as it runs. */
static int rtk_tx(uint64_t msg0)
{
	uint32_t w[4] = { (uint32_t)msg0, (uint32_t)(msg0 >> 32), 0, 0 };
	uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_BOOT_WAIT_MS;

	while (!(mmio_r32(POFFICE_STATUS) & POFFICE_ST_TX_MASK))
		if (cntpct() > deadline) {
			put_hex("rung4: TX never freed, status ", mmio_r32(POFFICE_STATUS));
			return -1;
		}
	po_store16(POFFICE_TX, w);
	put_hex("rung4: tx ", msg0);
	return 0;
}

static struct {
	uint32_t eps[8];		/* announced endpoint bitmap */
	unsigned int sent;
	int hello, epmap_last, ap_sent, ap_on, app_started;
} rtk;

static int rtk_send(uint64_t msg0)
{
	if (rtk.sent >= POFFICE_MAXSEND) {
		put_hex("rung4: send cap reached, not sending ", msg0);
		return -1;
	}
	if (rtk_tx(msg0))
		return -1;
	rtk.sent++;
	return 0;
}

/* The kernel's other candidates: base-bank channels 12, 24 and 25 are
 * popped for logging each poll (ane_h18_po_pop on po_chan 0..2); only
 * the alias channel carries the answered exchange. If HELLO ever
 * arrives on a base channel the log names it — the failure readout
 * then says where the channel really is. */
#define POFFICE_BASE	0x316000000ULL
#define PO_STRIDE	0x80
static const unsigned int po_cand[3] = { 12, 24, 25 };

static int po_pop_log(unsigned int chan)
{
	uint64_t ap = POFFICE_BASE + chan * PO_STRIDE;
	uint32_t w[4] = { 0 };
	uint64_t msg0, msg1;

	if (!(mmio_r32(ap + 0x20) & POFFICE_ST_RX_MASK))
		return 0;
	po_load16(ap + 0x00, w);
	msg0 = ((uint64_t)w[1] << 32) | w[0];
	msg1 = ((uint64_t)w[3] << 32) | w[2];
	puts_("rung4: base ch"); put_u64(chan);
	put_hex(" msg0 ", msg0);
	put_hex(" msg1 ", msg1);
	return 1;
}

/* One management exchange: pop one RX message and answer it the way
 * ane_h18_rtkit_step does with rtkit_start=1. Returns 1 when a message
 * was read. */
static int rtk_step(void)
{
	uint32_t w[4] = { 0 };
	uint64_t msg0, msg1, reply;
	unsigned int type;

	if (!(mmio_r32(POFFICE_STATUS) & POFFICE_ST_RX_MASK))
		return 0;
	po_load16(POFFICE_RX, w);
	put_hex("rung4: rx w0 ", w[0]);
	put_hex("rung4: rx w1 ", w[1]);
	put_hex("rung4: rx w2 ", w[2]);
	put_hex("rung4: rx w3 ", w[3]);
	msg0 = ((uint64_t)w[1] << 32) | w[0];
	msg1 = ((uint64_t)w[3] << 32) | w[2];
	type = (unsigned int)(msg0 >> RTK_TYPE_SHIFT) & 0xff;
	put_hex("rung4: type ", type);
	put_hex("rung4: ep ", msg1 & 0xff);
	if (msg1 & 0xff)
		return 1;	/* another endpoint: logged, never answered */

	if (type == RTK_HELLO) {
		unsigned int minv = msg0 & 0xffff, maxv = (msg0 >> 16) & 0xffff;
		if (minv > RTK_VERSION || maxv < RTK_VERSION) {
			put_hex("rung4: fw versions out of range ", msg0);
			return 1;
		}
		reply = ((uint64_t)RTK_HELLO_REPLY << RTK_TYPE_SHIFT) |
			((uint64_t)RTK_VERSION << 16) | RTK_VERSION;
		if (!rtk_send(reply))
			rtk.hello = 1;
	} else if (type == RTK_EPMAP) {
		unsigned int base = RTK_EPMAP_BASE(msg0), i;
		int last = !!(msg0 & RTK_EPMAP_LAST);
		for (i = 0; i < 32; i++)
			if (msg0 & (1ULL << i)) {
				unsigned int ep = base * 32 + i;
				put_hex("rung4: endpoint ", ep);
				if (ep < sizeof(rtk.eps) * 8)
					rtk.eps[ep / 32] |= 1U << (ep % 32);
			}
		reply = ((uint64_t)RTK_EPMAP << RTK_TYPE_SHIFT) |
			(msg0 & (7ULL << 32)) | (last ? RTK_EPMAP_LAST : 1ULL);
		if (rtk_send(reply))
			return 1;
		if (last) {
			rtk.epmap_last = 1;
			for (i = 0; i < sizeof(rtk.eps) * 8; i++)
				if ((rtk.eps[i / 32] & (1U << (i % 32))) && rtk_system_ep(i))
					if (rtk_send(RTK_STARTEP_MSG(i)))
						break;
		}
	} else if (type == RTK_IOP_PWR_ACK) {
		put_hex("rung4: iop power ack ", msg0 & 0xffff);
		if (!rtk.ap_sent && (msg0 & 0xff) == RTK_PWR_ON &&
		    !rtk_send(((uint64_t)RTK_AP_PWR << RTK_TYPE_SHIFT) | RTK_PWR_ON))
			rtk.ap_sent = 1;
	} else if (type == RTK_AP_PWR) {
		put_hex("rung4: ap power ack ", msg0 & 0xffff);
		if ((msg0 & 0xff) == RTK_PWR_ON && !rtk.app_started) {
			unsigned int i;
			rtk.ap_on = 1;
			rtk.app_started = 1;
			for (i = RTK_APP_EP; i < sizeof(rtk.eps) * 8; i++)
				if (rtk.eps[i / 32] & (1U << (i % 32)))
					if (rtk_send(RTK_STARTEP_MSG(i)))
						break;
		}
	} else if (type == RTK_IOP_IDLE) {
		puts_("rung4: firmware reports iop idle\n");
	}
	return 1;
}

static int rung4_rtkit(void)
{
	uint64_t deadline, off;
	uint32_t st;
	unsigned int msgs = 0, inst;

	/* iBoot stages the ANE firmware at its preload IOVAs and leaves
	 * IORVBAR pointing at TEXT|valid (the ane_h18 soc row's
	 * rvbar_expect). If that staging is absent the coprocessor has
	 * nowhere to run — this is the doc's rung-5 kill case, so fail
	 * before writing RUN. */
	st = mmio_r32(ASC_CPU_STATUS);
	put_hex("rung4: CPU_STATUS ", st);
	put_hex("rung4: IORVBAR    ", mmio_r64(ASC_RVBAR));
	if (mmio_r64(ASC_RVBAR) != RVBAR_EXPECT) {
		puts_("rung4: IORVBAR is not the preload IOVA — firmware staging (rung 5) needed first\n");
		return -1;
	}
	/* Rung 3's tables replaced whatever the stage-1 boot left: map
	 * the staged firmware TEXT and DATA segments at their IOVAs
	 * before RUN so an engine-side access resolves to the image,
	 * not a hole (the kernel's handshake=1 does the same into the
	 * default DMA domain; the ane_h18_soc.c fw_seg row carries the
	 * addresses). */
	for (off = 0; off < FW_TEXT_SIZE; off += DART_PGSZ)
		if (dart_map_one(FW_TEXT_IOVA + off, FW_TEXT_PA + off, dart_ntab)) {
			put_hex("rung4: fw text map fail at ", off);
			return -1;
		}
	for (off = 0; off < FW_DATA_SIZE; off += DART_PGSZ)
		if (dart_map_one(FW_DATA_IOVA + off, FW_DATA_PA + off, dart_ntab)) {
			put_hex("rung4: fw data map fail at ", off);
			return -1;
		}
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids)) {
			put_hex("rung4: tlb flush fail inst ", inst);
			return -1;
		}
	puts_("rung4: firmware segments mapped\n");
	if (!(st & CPU_ST_RUNNING)) {
		puts_("rung4: CPU_CONTROL <- RUN (first engine-side write)\n");
		mmio_w32(ASC_CPU_CONTROL, mmio_r32(ASC_CPU_CONTROL) | CPU_RUN);
	} else {
		puts_("rung4: core already running, RUN write skipped\n");
	}

	/* Poll the channel the way ane_h18_core_start does: read RX while
	 * it fills, answer management messages, bound the whole exchange.
	 * No message-count cap: the deadline bounds every loop (a flood
	 * of chunks still drains, and a flood that never empties still
	 * times out), and the kernel's 8-message cap is per boot-wait
	 * window, not per exchange. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_HELLO_WAIT_MS;
	for (;;) {
		int i;
		while (rtk_step() && cntpct() < deadline)
			msgs++;
		for (i = 0; i < 3; i++)
			msgs += po_pop_log(po_cand[i]);
		if (rtk.hello && rtk.epmap_last)
			break;
		if (cntpct() > deadline) {
			put_hex("rung4: TIMEOUT cpu_status ", mmio_r32(ASC_CPU_STATUS));
			put_hex("rung4: TIMEOUT po_status ", mmio_r32(POFFICE_STATUS));
			put_hex("rung4: hello ", rtk.hello);
			put_hex("rung4: epmap_last ", rtk.epmap_last);
			return -1;
		}
		udelay(500);
	}
	/* Handshake complete. Drain for a short grace so the stragglers
	 * (IOP power ack, AP power ack, IOP idle) are still answered — the
	 * kernel keeps rtkit_stepping through its whole wait. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * RTK_BOOT_WAIT_MS;
	for (;;) {
		if (cntpct() > deadline)
			break;
		if (rtk_step()) {
			msgs++;
			continue;
		}
		udelay(500);
	}
	put_hex("rung4: msgs seen ", msgs);
	put_hex("rung4: msgs sent ", rtk.sent);
	put_hex("rung4: ap power on ", rtk.ap_on);
	put_hex("rung4: cpu_status ", mmio_r32(ASC_CPU_STATUS));
	return 0;
}

/* ---------- rung 5: shipped-system SCRATCH handshake ----------
 *
 * Sources:
 *   ane/h18/ane_h18.h:63-104         handshake constants, channel
 *                                  table layout, SHAREDMALLOC entry
 *                                  contract
 *   ane/h18/ane_h18_main.c           ane_h18_handshake (init block
 *                                  field map, the wake, the table
 *                                  wait), ane_h18_chan_step (table
 *                                  checks, H2T ownership, SCRATCH3),
 *                                  ane_h18_chan_poll +
 *                                  ane_h18_mal_step (IPI ack, the
 *                                  SHAREDMALLOC answer protocol)
 *
 * The doc's "poll the scratch ready word" rung: the firmware was
 * staged by the loader and is running (rung 4); this rung brings it
 * to command-ready — surfaces, init block, wake, channel table,
 * ring ownership, the SCRATCH3 handshake and a bounded settle that
 * answers the firmware's memory requests the way the kernel's
 * keep_alive session does. Command submission stays with rung 6. */

__attribute__((aligned(16384)))
static uint8_t hs_pool_mem[HS_POOL_SIZE];
__attribute__((aligned(16384)))
static uint8_t hs_ipc_mem[HS_IPC_MAX];
__attribute__((aligned(16384)))
static uint8_t hs_mal_mem[HS_MAL_CARVE];
__attribute__((aligned(16384)))
static uint8_t hs_heap_mem[HS_HEAP_CARVE];

static uint64_t hs_ipc_size, hs_heap_size, mal_off;
static uint64_t mal_buf_iova[HS_MAL_MAX_BUFS];
static uint64_t mal_buf_size[HS_MAL_MAX_BUFS];	/* for the rung-6 event bounds check */
static unsigned int mal_buf_n, mal_cursor, mal_slots, mal_bit;
static uint64_t *mal_ring;

struct hs_ring {
	uint64_t *base;		/* cpu pointer into a surface */
	uint64_t iova, slots;
	uint32_t bit, type;
	char name[HS_CH_NAME_LEN];
};
static struct hs_ring ch[HS_CH_COUNT];

static uint32_t le32(const void *p)
{
	const uint8_t *b = p;
	return b[0] | (b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

static uint64_t le64(const void *p)
{
	const uint8_t *b = p;
	uint64_t v = 0;
	int i;

	for (i = 0; i < 8; i++)
		v |= (uint64_t)b[i] << (8 * i);
	return v;
}

static void hs_put(uint8_t *b, unsigned int off, unsigned int sz, uint64_t v)
{
	unsigned int i;

	for (i = 0; i < sz; i++)
		b[off + i] = (uint8_t)(v >> (8 * i));
}

static int name_eq(const char *a, const char *b)
{
	while (*a && *a == *b) {
		a++;
		b++;
	}
	return *a == *b;
}

static int dart_map_range(uint64_t iova, uint64_t pa, uint64_t size)
{
	uint64_t off;

	for (off = 0; off < size; off += DART_PGSZ)
		if (dart_map_one(iova + off, pa + off, dart_ntab))
			return -1;
	return 0;
}

/* iova -> cpu pointer when the whole span lies inside one surface;
 * which surface is recorded so a ring can be required to sit in the
 * table's own surface (the kernel's rule). */
static int surf_of(uint64_t iova, uint64_t len)
{
	if (iova >= HS_POOL_IOVA && iova + len <= HS_POOL_IOVA + HS_POOL_SIZE)
		return 0;
	if (iova >= HS_IPC_IOVA && iova + len <= HS_IPC_IOVA + hs_ipc_size)
		return 1;
	if (iova >= HS_HEAP_IOVA && iova + len <= HS_HEAP_IOVA + hs_heap_size)
		return 2;
	return -1;
}

static uint8_t *surf_ptr(unsigned int s, uint64_t iova)
{
	if (!s)
		return hs_pool_mem + (iova - HS_POOL_IOVA);
	if (s == 1)
		return hs_ipc_mem + (iova - HS_IPC_IOVA);
	return hs_heap_mem + (iova - HS_HEAP_IOVA);
}

/* One SHAREDMALLOC answer step, ane_h18_mal_step: read the cursor
 * slot, classify the entry, answer MALLOC from the carve and FREE
 * with a bare ack, ring the ring's doorbell bit, advance the cursor.
 * A refused or malformed entry fails the rung (the kernel stops
 * answering; a blocked firmware shows up as the settle never
 * clearing — both are visible). */
static int mal_poll(void)
{
	uint64_t *slot, hdr, size, mode;
	unsigned int i;

	if (!mal_ring)
		return 0;
	slot = mal_ring + mal_cursor * 8;
	dc_inval(slot, HS_CH_SLOT);
	hdr = slot[0];
	if (hdr & 1)
		return 0;
	size = slot[1];
	mode = slot[2];
	if (!hdr && !size)
		return 0;
	if (!hdr && mode <= 0xffffffffULL) {	/* MALLOC */
		if (size % DART_PGSZ || size > HS_MAL_MAX_SIZE || mal_off + size > HS_MAL_CARVE) {
			put_hex("rung5: fw MALLOC refused, size ", size);
			return -1;
		}
		for (i = 0; i < mal_buf_n; i++)
			if (!mal_buf_iova[i])
				break;
		if (i >= HS_MAL_MAX_BUFS) {
			put_hex("rung5: fw MALLOC refused, bufs ", mal_buf_n);
			return -1;
		}
		mal_buf_iova[i] = HS_MAL_IOVA + mal_off;
		mal_buf_size[i] = size;
		mal_off += size;
		if (i == mal_buf_n)
			mal_buf_n++;
		put_hex("rung5: fw MALLOC size ", size);
		put_hex("rung5:   -> iova ", mal_buf_iova[i]);
		slot[1] = 0;
		slot[2] = i + 1;
		dc_clean(slot, HS_CH_SLOT);
		slot[0] = mal_buf_iova[i] | 1;
		dc_clean(slot, HS_CH_SLOT);
	} else if (!size && !mode) {		/* FREE: hdr is the iova */
		put_hex("rung5: fw FREE ", hdr);
		slot[1] = 0;
		slot[2] = 0;
		dc_clean(slot, HS_CH_SLOT);
		slot[0] = 1;
		dc_clean(slot, HS_CH_SLOT);
		for (i = 0; i < mal_buf_n; i++)
			if (mal_buf_iova[i] == hdr) {
				mal_buf_iova[i] = 0;
				mal_buf_size[i] = 0;
				break;
			}
	} else {
		put_hex("rung5: mal bad entry ", hdr);
		put_hex("rung5: mal bad size ", size);
		put_hex("rung5: mal bad mode ", mode);
		return -1;
	}
	mmio_w32(MBI_DOORBELL, 1U << mal_bit);
	mal_cursor = (mal_cursor + 1) % mal_slots;
	return 1;
}

static int rung5_handshake(void)
{
	uint64_t deadline, table, pub, off;
	uint32_t w[8], s0, s1, s7;
	uint32_t last3[3] = { ~0u, ~0u, ~0u };
	uint8_t *blk;
	unsigned int i, k;
	int inst, t_surf;

	/* The kernel handshakes only with AP power ON acknowledged —
	 * rung 4's drain may end before the ack arrives. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	while (!rtk.ap_on) {
		rtk_step();
		if (cntpct() > deadline) {
			puts_("rung5: AP power ON never acknowledged\n");
			return -1;
		}
		udelay(200);
	}

	for (i = 0; i < 8; i++) {
		w[i] = mmio_r32(MBI_SCRATCH(i));
		put_hex("rung5: scratch ", w[i]);
	}
	if (w[7] != HS_READY) {
		put_hex("rung5: SCRATCH7 not READY ", w[7]);
		return -1;
	}
	if (w[0] >= HS_REQ_LIMIT) {
		put_hex("rung5: SCRATCH0 above limit ", w[0]);
		return -1;
	}
	hs_ipc_size = (uint64_t)w[1] + 1;
	if (hs_ipc_size < DART_PGSZ)
		hs_ipc_size = DART_PGSZ;
	hs_ipc_size = (hs_ipc_size + DART_PGSZ - 1) & ~((uint64_t)DART_PGSZ - 1);
	hs_heap_size = w[3] ? ((w[3] + DART_PGSZ - 1) & ~((uint64_t)DART_PGSZ - 1)) : 0;
	put_hex("rung5: fw wants ipc ", hs_ipc_size);
	put_hex("rung5: fw wants heap ", hs_heap_size);
	if (hs_ipc_size > HS_IPC_MAX || hs_heap_size > HS_HEAP_CARVE) {
		puts_("rung5: firmware request above the carve\n");
		return -1;
	}

	if (dart_map_range(HS_POOL_IOVA, (uint64_t)hs_pool_mem, HS_POOL_SIZE) ||
	    dart_map_range(HS_IPC_IOVA, (uint64_t)hs_ipc_mem, hs_ipc_size) ||
	    dart_map_range(HS_MAL_IOVA, (uint64_t)hs_mal_mem, HS_MAL_CARVE) ||
	    (hs_heap_size && dart_map_range(HS_HEAP_IOVA, (uint64_t)hs_heap_mem, hs_heap_size)))
		return -1;
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l1, sizeof(dart_l1));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids))
			return -1;
	puts_("rung5: surfaces mapped\n");

	/* The init block, ane_h18_handshake's field map — everything not
	 * listed stays zero. */
	blk = hs_pool_mem;
	for (i = 0; i < HS_BLOCK_SIZE; i++)
		blk[i] = 0;
	hs_put(blk, 0x00, 8, FW_TEXT_IOVA);
	hs_put(blk, 0x08, 8, HS_IPC_IOVA);
	hs_put(blk, 0x10, 8, HS_CFG_SIZE);
	hs_put(blk, 0x18, 8, 0x10000000ULL - HS_CFG_SIZE);
	hs_put(blk, 0x20, 8, hs_heap_size ? HS_HEAP_IOVA : 0);
	hs_put(blk, 0x28, 8, w[3]);
	hs_put(blk, 0x50, 8, (uint64_t)w[1] + 1);
	hs_put(blk, 0x58, 8, HS_POOL_IOVA);
	hs_put(blk, 0x60, 8, HS_POOL_SIZE);
	hs_put(blk, 0x68, 4, 0x40);
	hs_put(blk, 0x6c + 0xc0, 4, 4);
	dc_clean(blk, HS_BLOCK_SIZE);
	pub = HS_POOL_IOVA;
	put_hex("rung5: init block at iova ", pub);
	mmio_w32(MBI_SCRATCH(0), (uint32_t)pub);
	mmio_w32(MBI_SCRATCH(1), (uint32_t)(pub >> 32));
	mmio_w32(MBI_SCRATCH(7), HS_WAKE);

	/* Wait for the firmware's table address; the kernel keeps
	 * answering RTKit management through this window, so do we. */
	table = 0;
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	for (;;) {
		s0 = mmio_r32(MBI_SCRATCH(0));
		s1 = mmio_r32(MBI_SCRATCH(1));
		s7 = mmio_r32(MBI_SCRATCH(7));
		if (s0 != last3[0] || s1 != last3[1] || s7 != last3[2]) {
			put_hex("rung5: s0 ", s0);
			put_hex("rung5: s1 ", s1);
			put_hex("rung5: s7 ", s7);
			last3[0] = s0;
			last3[1] = s1;
			last3[2] = s7;
		}
		rtk_step();
		table = ((uint64_t)s1 << 32) | s0;
		if (table != pub && s7 == HS_READY)
			break;
		if (cntpct() > deadline) {
			puts_("rung5: no table address in time\n");
			return -1;
		}
		udelay(1000);
	}
	put_hex("rung5: table iova ", table);

	/* Check the table the way ane_h18_chan_step does before any
	 * ring write: sane entries, rings inside the table's surface,
	 * nothing overlapping the table or another ring. */
	t_surf = surf_of(table, HS_CH_COUNT * HS_CH_ENTRY);
	if (t_surf < 0) {
		put_hex("rung5: table not in our surfaces ", table);
		return -1;
	}
	for (i = 0; i < HS_CH_COUNT; i++) {
		const uint8_t *e = surf_ptr(t_surf, table) + i * HS_CH_ENTRY;
		uint64_t size, ring;
		int r_surf;

		dc_inval((void *)e, HS_CH_ENTRY);
		for (k = 0; k < HS_CH_NAME_LEN; k++)
			ch[i].name[k] = e[k];
		ch[i].name[HS_CH_NAME_LEN - 1] = 0;
		ch[i].type = le32(e + 0x40);
		ch[i].bit = le32(e + 0x44);
		size = le64(e + 0x48);
		ring = le64(e + 0x50);
		puts_("rung5: chan "); put_u64(i);
		puts_(" name "); puts_(ch[i].name);
		puts_(" type "); put_u64(ch[i].type);
		put_hex(" bit ", ch[i].bit);
		put_hex(" slots ", size);
		put_hex(" ring ", ring);
		r_surf = surf_of(ring, size * HS_CH_SLOT);
		if (!ch[i].name[0] || ch[i].type > 2 || ch[i].bit >= 32 ||
		    !size || size > HS_CH_MAX_SLOTS || ring % HS_CH_SLOT || r_surf != t_surf) {
			put_hex("rung5: chan entry fails checks ", i);
			return -1;
		}
		ch[i].iova = ring;
		ch[i].slots = size;
		ch[i].base = (uint64_t *)surf_ptr(r_surf, ring);
	}
	for (i = 0; i < HS_CH_COUNT; i++) {
		uint64_t lo = ch[i].iova, hi = lo + ch[i].slots * HS_CH_SLOT;
		for (k = 0; k < i; k++)
			if (lo < ch[k].iova + ch[k].slots * HS_CH_SLOT && hi > ch[k].iova) {
				put_hex("rung5: rings overlap ", i);
				return -1;
			}
		if (lo < table + HS_CH_COUNT * HS_CH_ENTRY && hi > table) {
			put_hex("rung5: ring overlaps table ", i);
			return -1;
		}
	}
	/* Own every H2T slot, then READY in SCRATCH3. */
	for (i = 0; i < HS_CH_COUNT; i++) {
		uint8_t *e;
		if (ch[i].type)
			continue;
		e = (uint8_t *)ch[i].base;
		for (k = 0; k < ch[i].slots; k++) {
			uint8_t *s = e + k * HS_CH_SLOT;
			for (off = 0; off < 24; off++)
				s[off] = 0;
			s[0] = 1;
		}
		dc_clean(e, ch[i].slots * HS_CH_SLOT);
	}
	for (i = 0; i < HS_CH_COUNT; i++)
		if (ch[i].type == 1 && name_eq(ch[i].name, "SHAREDMALLOC")) {
			mal_ring = ch[i].base;
			mal_slots = ch[i].slots;
			mal_bit = ch[i].bit;
			mal_cursor = 0;
		}
	if (!mal_ring)
		puts_("rung5: no SHAREDMALLOC ring; fw memory asks unanswered\n");
	mmio_w32(MBI_SCRATCH(3), HS_READY);
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_WAIT_MS;
	for (;;) {
		s7 = mmio_r32(MBI_SCRATCH(3));
		if (!s7)
			break;
		rtk_step();
		if (cntpct() > deadline) {
			put_hex("rung5: SCRATCH3 stuck at ", s7);
			return -1;
		}
		udelay(1000);
	}
	puts_("rung5: SCRATCH3 cleared — channels live\n");

	/* The settle: let the firmware run while answering what it asks
	 * for — RTKit management, the SHAREDMALLOC ring, and an IPI
	 * ack the way the kernel's chan_poll does. */
	deadline = cntpct() + (cntfreq() / 1000 + 1) * HS_SETTLE_MS;
	for (;;) {
		uint32_t pend;
		if (cntpct() > deadline)
			break;
		rtk_step();
		pend = mmio_r32(MBI_IPI_PENDING);
		if (pend)
			mmio_w32(MBI_IPI_ACK, pend);
		if (mal_poll() < 0) {
			puts_("rung5: SHAREDMALLOC answer failed\n");
			return -1;
		}
		udelay(1000);
	}
	put_hex("rung5: mal bufs granted ", mal_buf_n);
	put_hex("rung5: mal carve used ", mal_off);
	put_hex("rung5: msgs during hs ", rtk.sent);
	put_hex("rung5: cpu_status ", mmio_r32(ASC_CPU_STATUS));
	return 0;
}

/* ---------- rung 6: the pinned matvec on the IO ring ---------- */

extern const uint8_t prog_anep_start[], prog_anep_end[];

/* Program surfaces sit in a different top-level window (0x3xxxxxxxx)
 * than the handshake surfaces, so they take their own mid and leaf
 * tables; rung 3's single chain stays untouched. */
__attribute__((aligned(16384)))
static uint64_t dart_l2_pg[DART_PTES], dart_l1_pg[DART_PTES];
static int dart_l2_pg_idx = -1;

static int dart_map_pg_one(uint64_t iova, uint64_t pa)
{
	uint64_t pte;
	unsigned int i3, i2, i1;

	i3 = (iova >> DART_LEVEL_SHIFT(3)) & (DART_PTES - 1);
	i2 = (iova >> DART_LEVEL_SHIFT(2)) & (DART_PTES - 1);
	i1 = (iova >> DART_LEVEL_SHIFT(1)) & (DART_PTES - 1);
	pte = DART_PTE_PADDR((uint64_t)dart_l2_pg) | DART_PTE_VALID;
	if (dart_ntab == 3) {
		if (!dart_l3[i3])
			dart_l3[i3] = pte;
		else if (dart_l3[i3] != pte)
			return -1;
		if (dart_l2_pg_idx < 0)
			dart_l2_pg_idx = i2;
		else if (dart_l2_pg_idx != (int)i2)
			return -1;
		if (!dart_l2_pg[i2])
			dart_l2_pg[i2] = DART_PTE_PADDR((uint64_t)dart_l1_pg) | DART_PTE_VALID;
	} else {
		pte = DART_PTE_PADDR((uint64_t)dart_l1_pg) | DART_PTE_VALID;
		if (!dart_l2[i2])
			dart_l2[i2] = pte;
		else if (dart_l2[i2] != pte)
			return -1;
	}
	if (dart_l1_pg[i1]) {
		put_hex("rung6: unmap-first violation leaf ", dart_l1_pg[i1]);
		return -1;
	}
	dart_l1_pg[i1] = DART_PTE_PADDR(pa) | DART_PTE_SUBPAGE_END | DART_PTE_VALID;
	return 0;
}

static int dart_map_pg(uint64_t iova, uint64_t pa, uint64_t size)
{
	uint64_t off;

	for (off = 0; off < size; off += DART_PGSZ)
		if (dart_map_pg_one(iova + off, pa + off))
			return -1;
	return 0;
}

/* The program surfaces: every section and buffer the firmware is
 * handed is a 16 KiB aligned slice of this carve, so the payload
 * never takes a heap. */
__attribute__((aligned(16384)))
static uint8_t pg_arena[PG_ARENA];
static uint64_t pg_arena_off;

static uint8_t *pg_alloc(uint64_t size)
{
	uint8_t *p;

	if (pg_arena_off + size > PG_ARENA)
		return 0;
	p = pg_arena + pg_arena_off;
	pg_arena_off += size;
	return p;
}

/* The ANEP file, parsed the way ane_h18_prog_parse checks it. */
static struct {
	struct { uint32_t id; uint64_t size, off; } sec[PROG_MAX_SECS];
	struct { uint32_t id, dir; uint64_t size, doff, dsize; } io[PROG_MAX_IO];
	unsigned int nsec, nio;
} pd;

static int pg_parse(const uint8_t *d, uint64_t n)
{
	uint64_t fsize, total = 0, pos;
	uint32_t nsec, nio, i, j;

	if (n < 0x20 || le32(d) != PROG_MAGIC || le32(d + 4) != PROG_VERSION) {
		puts_("rung6: not an ANEP v1 blob\n");
		return -1;
	}
	nsec = le32(d + 8);
	nio = le32(d + 12);
	fsize = le64(d + 16);
	if (fsize != n) {
		puts_("rung6: ANEP size field != blob size\n");
		return -1;
	}
	if (!nsec || nsec > PROG_MAX_SECS || !nio || nio > PROG_MAX_IO) {
		puts_("rung6: section/buffer count out of range\n");
		return -1;
	}
	pos = 0x20 + (uint64_t)(nsec + nio) * 0x20;
	if (pos > n) {
		puts_("rung6: record tables do not fit\n");
		return -1;
	}
	pd.nsec = nsec;
	pd.nio = nio;
	for (i = 0; i < nsec; i++) {
		const uint8_t *r = d + 0x20 + (uint64_t)i * 0x20;
		uint32_t id = le32(r);
		uint64_t size = le64(r + 8), off = le64(r + 16);

		if (id < 1 || id > PROG_MAX_SECS || !size || size > PROG_MAX_BUF ||
		    off % 16 || off < pos || off > n || size > n - off) {
			puts_("rung6: section record out of range\n");
			return -1;
		}
		for (j = 0; j < i; j++)
			if (pd.sec[j].id == id) {
				puts_("rung6: two sections with the same id\n");
				return -1;
			}
		pd.sec[i].id = id;
		pd.sec[i].size = size;
		pd.sec[i].off = off;
		total += size;
	}
	for (i = 0; i < nio; i++) {
		const uint8_t *r = d + 0x20 + ((uint64_t)nsec + i) * 0x20;
		uint32_t id = le32(r), dir = le32(r + 4);
		uint64_t size = le64(r + 8), doff = le64(r + 16), dsize = le64(r + 24);

		if (dir > 2 || !size || size > PROG_MAX_BUF || dsize > size ||
		    (dsize && (doff > n || dsize > n - doff))) {
			puts_("rung6: buffer record out of range\n");
			return -1;
		}
		for (j = 0; j < i; j++)
			if (pd.io[j].id == id) {
				puts_("rung6: two buffers with the same id\n");
				return -1;
			}
		pd.io[i].id = id;
		pd.io[i].dir = dir;
		pd.io[i].size = size;
		pd.io[i].doff = doff;
		pd.io[i].dsize = dsize;
		total += size;
	}
	if (total > PROG_MAX_BYTES) {
		puts_("rung6: buffers together over the limit\n");
		return -1;
	}
	return 0;
}

/* A cpu pointer for len bytes at a firmware address in any buffer the
 * firmware was given: the handshake surfaces and the SHAREDMALLOC
 * carve (ane_h18_prog_cpu). NULL if the span is not fully inside one
 * surface. */
static uint8_t *fw_ptr(uint64_t iova, uint64_t len)
{
	unsigned int i;
	int s = surf_of(iova, len);

	if (s >= 0)
		return surf_ptr(s, iova);
	for (i = 0; i < mal_buf_n; i++)
		if (mal_buf_iova[i] && iova >= mal_buf_iova[i] &&
		    iova + len <= mal_buf_iova[i] + mal_buf_size[i])
			return hs_mal_mem + (mal_buf_iova[i] - HS_MAL_IOVA) + (iova - mal_buf_iova[i]);
	return 0;
}

/* Keep the firmware alive during every rung-6 wait: RTKit management,
 * the SHAREDMALLOC ring (the kernel notes the firmware waits for its
 * answer with no timeout) and the IPI ack. */
static int fw_service(void)
{
	uint32_t pend;

	rtk_step();
	pend = mmio_r32(MBI_IPI_PENDING);
	if (pend)
		mmio_w32(MBI_IPI_ACK, pend);
	return mal_poll();
}

static uint16_t le16(const void *p)
{
	const uint8_t *b = p;
	return b[0] | (b[1] << 8);
}

/* The command and event rings from the channel table. */
static struct hs_ring *io_ring, *t2h_ring;
static unsigned int io_cursor, t2h_cursor;
static int t2h_fin;

/* Give every firmware-posted IO_T2H slot back and flag the finish
 * event of our cookie (ane_h18_prog_t2h: header = event iova, len at
 * +1; the event is 0x28 bytes with the cookie at +8 and state at
 * +0x1c, state 1 = the procedure finished). */
static void t2h_drain(void)
{
	unsigned int n = 0;

	if (!t2h_ring)
		return;
	while (n < t2h_ring->slots) {
		uint64_t *slot = t2h_ring->base + (uint64_t)t2h_cursor * 8;
		uint64_t hdr, len, cookie;
		const uint8_t *ev;

		dc_inval(slot, HS_CH_SLOT);
		hdr = slot[0];
		if ((hdr & 1) || !hdr)
			break;
		len = slot[1];
		ev = len >= 0x20 && len <= 0x1000 ? fw_ptr(hdr, len) : 0;
		if (ev) {
			dc_inval((void *)ev, len);
			cookie = le64(ev + 8);
			if (cookie == PROG_COOKIE && le32(ev + 0x1c) == 1)
				t2h_fin = 1;
		} else {
			put_hex("rung6: t2h event iova unreadable ", hdr);
		}
		slot[0] = hdr | 1;
		dc_clean(slot, HS_CH_SLOT);
		mmio_w32(MBI_DOORBELL, 1U << t2h_ring->bit);
		t2h_cursor = (t2h_cursor + 1) % t2h_ring->slots;
		n++;
	}
}

/* One command on the IO ring, ane_h18_cmd_body: the block in the pool
 * surface, slot header = its iova, doorbell BIT(bit), then wait for
 * the firmware to hand the slot back (header | 1) with a zero
 * acknowledgement at +6 and the command id still at +4. The wait keeps
 * answering the firmware; every wait is deadline-bounded. */
static int pg_cmd_body(unsigned int op, uint64_t len, const uint8_t *body, uint64_t body_len)
{
	uint64_t *slot = io_ring->base + (uint64_t)io_cursor * 8;
	uint8_t *cmd = hs_pool_mem + HS_CMD_OFF;
	uint64_t dma = HS_POOL_IOVA + HS_CMD_OFF, deadline, hdr, i;

	if (len > HS_CMD_BLOCK || body_len > len || (body_len && len - body_len < 8)) {
		put_hex("rung6: cmd len does not fit ", len);
		return -1;
	}
	dc_inval(slot, HS_CH_SLOT);
	if (!(slot[0] & 1)) {
		put_hex("rung6: IO slot not host owned at cursor ", io_cursor);
		return -1;
	}
	for (i = 0; i < HS_CMD_BLOCK; i++)
		cmd[i] = 0;
	cmd[4] = op;
	cmd[5] = op >> 8;
	if (body_len)
		for (i = 0; i < body_len; i++)
			cmd[len - body_len + i] = body[i];
	dc_clean(cmd, HS_CMD_BLOCK);
	slot[1] = len;
	slot[2] = len;
	dc_clean(slot, HS_CH_SLOT);
	slot[0] = dma;
	dc_clean(slot, HS_CH_SLOT);
	put_hex("rung6: cmd ", op);
	mmio_w32(MBI_DOORBELL, 1U << io_ring->bit);
	deadline = cntpct() + (cntfreq() / 1000 + 1) * PG_CMD_WAIT_MS;
	for (;;) {
		if (fw_service() < 0) {
			puts_("rung6: SHAREDMALLOC answer failed in cmd wait\n");
			return -1;
		}
		t2h_drain();
		dc_inval(slot, HS_CH_SLOT);
		hdr = slot[0];
		if (hdr & 1) {
			dc_inval(cmd, HS_CMD_BLOCK);
			io_cursor = (io_cursor + 1) % io_ring->slots;
			if (hdr != (dma | 1) || slot[1] != len || slot[2] != 0 ||
			    le16(cmd + 4) != op) {
				put_hex("rung6: reply is not this command, hdr ", hdr);
				return -1;
			}
			if (le16(cmd + 6)) {
				put_hex("rung6: fw refused cmd, ack ", le16(cmd + 6));
				return -2;
			}
			return 0;
		}
		if (cntpct() > deadline) {
			put_hex("rung6: no answer to cmd ", op);
			return -3;
		}
		udelay(500);
	}
}

/* settle the way ane_h18_prog_settle does after a command: keep
 * answering the firmware for ms milliseconds. */
static int pg_settle(unsigned int ms)
{
	uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * ms;

	while (cntpct() < deadline) {
		if (fw_service() < 0) {
			puts_("rung6: SHAREDMALLOC answer failed in settle\n");
			return -1;
		}
		t2h_drain();
		udelay(1000);
	}
	return 0;
}

static int rung6_prog(void)
{
	const uint8_t *fw = prog_anep_start;
	uint64_t fwsize = prog_anep_end - prog_anep_start;
	uint8_t cmd[0x400], *sec_va[PROG_MAX_SECS], *io_va[PROG_MAX_IO];
	uint64_t sec_iova[PROG_MAX_SECS], io_iova[PROG_MAX_IO], bufs_at;
	uint32_t prog = ~0u, proc = ~0u, i;
	uint64_t t0, digest = 0, off;
	const uint8_t *blk = hs_pool_mem + HS_CMD_OFF;
	unsigned int inst, s2 = PROG_MAX_SECS, s3 = PROG_MAX_SECS;
	int ret;

	for (i = 0; i < HS_CH_COUNT; i++) {
		if (ch[i].type == 0 && name_eq(ch[i].name, "IO"))
			io_ring = &ch[i];
		if (ch[i].type == 1 && name_eq(ch[i].name, "IO_T2H"))
			t2h_ring = &ch[i];
	}
	if (!io_ring) {
		puts_("rung6: no IO channel in the table\n");
		return -1;
	}
	if (!t2h_ring)
		puts_("rung6: no IO_T2H ring; finish events undrained\n");
	put_hex("rung6: IO slots ", io_ring->slots);
	put_hex("rung6: IO bit ", io_ring->bit);

	if (pg_parse(fw, fwsize))
		return -1;
	put_hex("rung6: anep sections ", pd.nsec);
	put_hex("rung6: anep buffers ", pd.nio);

	/* Surfaces: each section and buffer gets a 16 KiB aligned carve,
	 * copied from the blob, DART-mapped at its load iova. Section 3
	 * goes to the text iova (0x8000 aligned), section 2's tail past
	 * its first 16 KiB goes to the kern iova and takes the LOAD_PROGRAM
	 * record — the H18G kern_slot layout the proven run needed. */
	for (i = 0; i < pd.nsec; i++) {
		if (pd.sec[i].id == 2)
			s2 = i;
		if (pd.sec[i].id == 3)
			s3 = i;
	}
	bufs_at = PG_BUFS_IOVA;
	for (i = 0; i < pd.nsec; i++) {
		uint64_t al = pd.sec[i].id == 3 ? 0x8000 : DART_PGSZ;
		uint64_t sz = (pd.sec[i].size + al - 1) & ~(al - 1);

		sec_va[i] = pg_alloc(sz);
		if (!sec_va[i]) {
			puts_("rung6: arena exhausted on a section\n");
			return -1;
		}
		for (off = 0; off < pd.sec[i].size; off++)
			sec_va[i][off] = fw[pd.sec[i].off + off];
		if (pd.sec[i].id == 3)
			sec_iova[i] = PG_TEXT_IOVA;
		else
			sec_iova[i] = PG_SEC_IOVA + (sec_va[i] - pg_arena);
		if (sec_iova[i] >= PG_SEC_IOVA + PG_SEC_SPAN) {
			puts_("rung6: section iova outside the pg window\n");
			return -1;
		}
		if (dart_map_pg(sec_iova[i], (uint64_t)sec_va[i], sz)) {
			put_hex("rung6: dart map fail sec ", pd.sec[i].id);
			return -1;
		}
	}
	if (s3 == PROG_MAX_SECS || s2 == PROG_MAX_SECS ||
	    pd.sec[s3].size > PG_TEXT_CONST ||
	    pd.sec[s2].size <= PG_KERN_HEAD) {
		puts_("rung6: pack lacks the text/const sections the layout needs\n");
		return -1;
	}
	/* text_const: the const head of section 2 lands inside the text
	 * surface at +0x280 (the proven run's overlap). */
	for (off = 0; off < PG_KERN_HEAD; off++)
		sec_va[s3][PG_TEXT_CONST + off] = fw[pd.sec[s2].off + off];
	{
		uint64_t ksz = pd.sec[s2].size - PG_KERN_HEAD;
		uint8_t *kern = pg_alloc((ksz + DART_PGSZ - 1) & ~(DART_PGSZ - 1));

		if (!kern) {
			puts_("rung6: arena exhausted on the kern surface\n");
			return -1;
		}
		for (off = 0; off < ksz; off++)
			kern[off] = fw[pd.sec[s2].off + PG_KERN_HEAD + off];
		if (dart_map_pg(PG_KERN_IOVA, (uint64_t)kern,
				(ksz + DART_PGSZ - 1) & ~(DART_PGSZ - 1))) {
			puts_("rung6: dart map fail kern\n");
			return -1;
		}
	}
	for (i = 0; i < pd.nio; i++) {
		uint64_t sz = (pd.io[i].size + DART_PGSZ - 1) & ~(DART_PGSZ - 1);

		io_va[i] = pg_alloc(sz);
		if (!io_va[i]) {
			puts_("rung6: arena exhausted on a buffer\n");
			return -1;
		}
		for (off = 0; off < pd.io[i].dsize; off++)
			io_va[i][off] = fw[pd.io[i].doff + off];
		io_iova[i] = bufs_at;
		bufs_at += sz;
		if (dart_map_pg(io_iova[i], (uint64_t)io_va[i], sz)) {
			put_hex("rung6: dart map fail buf ", pd.io[i].id);
			return -1;
		}
	}
	dc_clean(pg_arena, pg_arena_off);
	dc_clean(dart_l3, sizeof(dart_l3));
	dc_clean(dart_l2, sizeof(dart_l2));
	dc_clean(dart_l2_pg, sizeof(dart_l2_pg));
	dc_clean(dart_l1_pg, sizeof(dart_l1_pg));
	for (inst = 0; inst < DART_INSTANCES; inst++)
		if (dart_flush_sids(dart_pa(inst), dart_sids)) {
			put_hex("rung6: tlb flush fail inst ", inst);
			return -1;
		}
	put_hex("rung6: arena used ", pg_arena_off);

	/* macOS's order before the program commands: PRINT_ENABLE,
	 * START, CONFIG_GET, RESOURCE_INFO_GET (the proven run's set — the
	 * module-parameter extras stay off here as they were there). */
	for (i = 0; i < HS_CMD_BLOCK; i++)
		cmd[i] = 0;
	ret = pg_cmd_body(CSNE_PRINT_ENABLE, 12, cmd, 0);
	if (ret)
		return -1;
	ret = pg_cmd_body(CSNE_START, 12, cmd, 0);
	if (ret)
		return -1;
	ret = pg_cmd_body(CSNE_CONFIG_GET, 16, cmd, 0);
	if (ret)
		return -1;
	put_hex("rung6: config_get reply ", le32(blk + 8));
	ret = pg_cmd_body(CSNE_RESOURCE_INFO_GET, 100, cmd, 0);
	if (ret)
		return -1;

	/* LOAD_PROGRAM: nine 0x30-byte section records at +8 (flags 1,
	 * id +4, iova +0x18, size +0x20); section 2's record points at the
	 * kern surface (kern_slot). The program id comes back at +0x1b8. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	for (i = 0; i < pd.nsec; i++) {
		uint8_t *r = cmd + 8 + (uint64_t)(pd.sec[i].id - 1) * 0x30;
		uint64_t iova, size;

		if (pd.sec[i].id == 2) {
			iova = PG_KERN_IOVA;
			size = pd.sec[i].size - PG_KERN_HEAD;
		} else {
			iova = sec_iova[i];
			size = pd.sec[i].size;
		}
		hs_put(r, 0x00, 4, 1);
		hs_put(r, 0x04, 4, pd.sec[i].id);
		hs_put(r, 0x18, 8, iova);
		hs_put(r, 0x20, 8, size);
	}
	hs_put(cmd, 0x1b8, 4, ~0u);
	ret = pg_cmd_body(CSNE_LOAD_PROGRAM, 0x1c0, cmd + 8, 0x1c0 - 8);
	if (ret)
		return -1;
	prog = le32(blk + 0x1b8);
	put_hex("rung6: LOAD_PROGRAM program ", prog);
	if (prog == ~0u)
		return -1;
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	/* CREATE_PROCESS: program id at +8, process id back at +0xc. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, ~0u);
	ret = pg_cmd_body(CSNE_CREATE_PROCESS, 0x10, cmd + 8, 8);
	if (ret)
		goto unload_prog;
	proc = le32(blk + 0xc);
	put_hex("rung6: CREATE_PROCESS process ", proc);
	if (proc == ~0u) {
		ret = -1;
		goto unload_prog;
	}
	if (pg_settle(PG_SETTLE_MS))
		goto unload_both;

	/* PROCEDURE_CALL: prog/proc/priority/cookie/count then one 0x30
	 * byte element per buffer (flags 1, id +4, type +8, iova +0x18,
	 * size +0x20). The finish event carries the cookie and state 1. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	hs_put(cmd, 0x18, 4, PROG_PRIORITY);
	hs_put(cmd, 0x20, 8, PROG_COOKIE);
	hs_put(cmd, 0x28, 4, pd.nio);
	for (i = 0; i < pd.nio; i++) {
		uint8_t *r = cmd + 0x60 + (uint64_t)i * 0x30;

		hs_put(r, 0x00, 4, 1);
		hs_put(r, 0x04, 4, pd.io[i].id);
		hs_put(r, 0x08, 4, pd.io[i].dir == 1 ? 1 : 0);
		hs_put(r, 0x18, 8, io_iova[i]);
		hs_put(r, 0x20, 8, pd.io[i].size);
	}
	t2h_fin = 0;
	t0 = cntpct();
	ret = pg_cmd_body(CSNE_PROCEDURE_CALL, 0x60 + (uint64_t)pd.nio * 0x30,
			  cmd + 8, 0x60 + (uint64_t)pd.nio * 0x30 - 8);
	if (ret)
		goto unload_both;

	/* Wait for the finish event while answering the firmware. */
	{
		uint64_t deadline = cntpct() + (cntfreq() / 1000 + 1) * PG_CMD_WAIT_MS;

		while (!t2h_fin) {
			if (fw_service() < 0) {
				puts_("rung6: SHAREDMALLOC answer failed in finish wait\n");
				goto unload_both;
			}
			t2h_drain();
			if (cntpct() > deadline) {
				puts_("rung6: no finish event\n");
				goto unload_both;
			}
			udelay(500);
		}
	}
	put_hex("rung6: call finished, send-to-event ms ",
		(cntpct() - t0) / (cntfreq() / 1000 + 1));

	/* The proof: FNV-1a over the output buffer's u32 words must be
	 * the pinned digest of the proven run. */
	{
		unsigned int nout = 0;

		for (i = 0; i < pd.nio; i++) {
			uint64_t h = 0xcbf29ce484222325ULL, words, k;
			const uint8_t *o;
			unsigned int nz = 0;

			if (pd.io[i].dir != 1)
				continue;
			nout++;
			o = io_va[i];
			dc_inval((void *)o, pd.io[i].size);
			words = pd.io[i].size / 4;
			for (k = 0; k < words; k++) {
				uint32_t v = le32(o + k * 4);
				nz += v != 0;
				h ^= v;
				h *= 0x100000001b3ULL;
			}
			put_hex("rung6: out buf ", pd.io[i].id);
			put_hex("  nonzero words ", nz);
			put_hex("  digest ", h);
			put_hex("  words ", o[0] | (o[1] << 8) | ((uint64_t)o[2] << 16) | ((uint64_t)o[3] << 24));
			digest = h;
		}
		if (!nout) {
			puts_("rung6: the pack has no output buffer\n");
			goto unload_both;
		}
	}
	if (pg_settle(PG_SETTLE_MS))
		goto unload_both;

	/* Unload: the process first, then the program. */
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	ret = pg_cmd_body(CSNE_TERMINATE_PROCESS, 0x10, cmd + 8, 8);
	if (ret) {
		puts_("rung6: TERMINATE_PROCESS unanswered\n");
		return -1;
	}
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	ret = pg_cmd_body(CSNE_DESTROY_PROGRAM, 0x0c, cmd + 8, 4);
	if (ret) {
		puts_("rung6: DESTROY_PROGRAM unanswered\n");
		return -1;
	}
	if (pg_settle(PG_SETTLE_MS))
		return -1;

	if (digest != PG_OUT_DIGEST) {
		put_hex("rung6: digest mismatch, got ", digest);
		return -1;
	}
	puts_("rung6: matvec digest matches the pinned output\n");
	return 0;

unload_both:
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	hs_put(cmd, 0xc, 4, proc);
	if (pg_cmd_body(CSNE_TERMINATE_PROCESS, 0x10, cmd + 8, 8))
		puts_("rung6: unload: TERMINATE_PROCESS also unanswered\n");
	pg_settle(PG_SETTLE_MS);
unload_prog:
	for (i = 0; i < sizeof(cmd); i++)
		cmd[i] = 0;
	hs_put(cmd, 8, 4, prog);
	if (prog != ~0u && pg_cmd_body(CSNE_DESTROY_PROGRAM, 0x0c, cmd + 8, 4))
		puts_("rung6: unload: DESTROY_PROGRAM also unanswered\n");
	pg_settle(PG_SETTLE_MS);
	return -1;
}

/* ---------- main ---------- */

void payload_main(void)
{
	int fail = 0;

	puts_("\nane-t8152 payload: BMN first step, rungs 0-6\n");
	put_hex("log @", (uint64_t)result_log);

	if (rung0_adt())
		puts_("rung0: PASS\n");
	else {
		puts_("rung0: FAIL (FDT present, no ane* node)\n");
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
