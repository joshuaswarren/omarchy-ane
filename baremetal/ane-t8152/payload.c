/* ane-t8152 payload: rungs 0-2 of docs/baremetal-ane-node-first-step.md
 * for the M6 (T8152, J873g) ANE0.
 *
 *   rung 0 Alive : banner, then if x0 held an FDT (Aura stage-2 kernel
 *                  entry) walk it for the ane node and dump ane-type,
 *                  reg windows and power words. Proves the hand-off.
 *   rung 1 Power : PSD state-0 request on slots 30 and 31, per-slot
 *                  acknowledge wait, pmgr-psd.c protocol.
 *   rung 2 Read  : CPU_STATUS, IORVBAR, SCRATCH0..7, doorbell, IPI
 *                  pending and ack. Reads only — no engine-side write
 *                  exists in this payload (the posted-write trap).
 *
 * Failure mode per the contract: a rung that fails prints its line and
 * parks the core; it never resets silently.
 */

#include <stdint.h>
#include "regs.h"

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

/* Minimal walker: find the first node named ane* and dump its props.
 * The handed-over DTB uses standard FDT layout (off_mem_rsvmap,
 * off_dt_struct, off_dt_strings from the header). */
static void rung0_adt(void)
{
	uint8_t *fdt = (uint8_t *)fdt_ptr;
	uint32_t *tok, *end;
	const char *strs;
	int in_ane = 0, depth = 0, ane_depth = 0, found = 0;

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
			while (*n++)
				;
			tok = (uint32_t *)(((uintptr_t)n + 3) & ~3UL);
			continue;
		}
		if (t == FDT_END_NODE) {
			if (in_ane && depth == ane_depth)
				in_ane = 0;
			depth--;
			continue;
		}
		if (t == FDT_PROP) {
			uint32_t len = be32(tok), off = be32(tok + 1);
			const uint8_t *val = (const uint8_t *)(tok + 2);
			const char *pn = strs + off;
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

/* ---------- main ---------- */

void payload_main(void)
{
	int fail = 0;

	puts_("\nane-t8152 payload: BMN first step, rungs 0-2\n");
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

out:
	puts_(fail ? "ANE_T8152_RESULT FAIL\n" : "ANE_T8152_RESULT PASS\n");
	for (;;)
		;
}
