/*
 * Host-side proof for the ane-add T8103 payload (BMN-04-1).
 *
 * Compiles the shipped ane_add_io.h/ane_add.h verbatim over a scripted
 * MMIO register file, and drives the real payload_main end to end:
 * PMGR power chain, three Gen1 DART setups, TM enable, the q4
 * enqueue/push register sequence, the two-line IRQ event drain, the
 * queue release, and the valid-lane check — with the real
 * fixtures/h13-anec/add/program-0.anec linked at the anec_blob symbols.
 *
 *   ./test_ane_add            run every case against the real fixture
 *   ./test_ane_add <case>     run one named case
 *
 * The geofail binary links a truncated blob and runs the "geometry"
 * case only.  No hardware, no boot: the register file scripts the
 * device answers the kernel documents (ane_tm.c submit protocol).
 */

#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "regs.h"

#define LO32(x)		((uint32_t)(uintptr_t)(x))

/* ---------- buffers + dart tables (payload-site globals) ---------- */

__attribute__((aligned(4096))) static uint64_t dart_mid[512];
__attribute__((aligned(4096))) static uint64_t dart_leaf[512];

__attribute__((aligned(4096))) static uint8_t buf_btsp[4096];
__attribute__((aligned(4096))) static uint8_t buf_cmd[20480];
__attribute__((aligned(4096))) static uint8_t buf_out[16384];
__attribute__((aligned(4096))) static uint8_t buf_in0[16384];
__attribute__((aligned(4096))) static uint8_t buf_in1[16384];

/* ---------- scripted register file ---------- */

#define NBASE	6
#define REGSLOTS 16384
static uint32_t regf[NBASE][REGSLOTS];

static int slot_of(uintptr_t base)
{
	if (base == ANE_TM) return 4;
	if (base == ANE_TQ) return 5;
	if (base == PMGR_BASE) return 0;
	if (base == DART0) return 1;
	if (base == DART1) return 2;
	if (base == DART2) return 3;
	return -1;
}

struct wrec { uintptr_t base; uint32_t off, v; };
#define WCAP	65536
static struct wrec wlog[WCAP];
static size_t nwr;

/* scripting knobs (reset per case) */
static int pmgr_never;		/* ACTUAL never follows the target */
static int pmgr_busy;		/* ACTUAL lands with BUSY latched */
static int pmgr_slow;		/* reads before ACTUAL lands */
static int pmgr_armed;		/* a chain write armed the transition */
static int pmgr_due;		/* reads left before ACTUAL lands */
static int dart_hang = -1;	/* dart index whose BUSY never clears */
static int dart_busy_due;	/* reads left on STREAM_COMMAND BUSY */
static int dart_fault_armed;	/* fault flag live */
static int dart_fault_idx;	/* which dart reports the fault */
static int evt_overflow;	/* EVTC(line0) reports > 64 */
static int engine_fires = 1;	/* TM_PUSH triggers the fake engine */
static int engine_bad_lane = -1;/* lane the fake engine corrupts */
static uint32_t force_nid;	/* NID1 readback override, 0 = off */
static uint32_t evt_count[2], evt_info[2];

static void engine_run(void);	/* defined after ane_add.h below */

static void mmio_w(uintptr_t base, uint32_t off, uint32_t v)
{
	int s = slot_of(base);
	if (s >= 0 && (off >> 2) < REGSLOTS)
		regf[s][off >> 2] = v;
	if (nwr < WCAP) {
		wlog[nwr].base = base; wlog[nwr].off = off; wlog[nwr].v = v;
		nwr++;
	}
	if (base == PMGR_BASE) {
		pmgr_armed = 1;
		pmgr_due = pmgr_slow;
		return;
	}
	int d = (base == DART0) ? 0 : (base == DART1) ? 1 :
		(base == DART2) ? 2 : -1;
	if (d >= 0 && off == DART_STREAM_COMMAND &&
	    (v & DART_STREAM_CMD_INVAL)) {
		regf[s][off >> 2] = v | DART_STREAM_CMD_BUSY;
		dart_busy_due = 2;
		return;
	}
	if (base == ANE_TM && off == TM_PUSH && engine_fires)
		engine_run();
}

static uint32_t mmio_r(uintptr_t base, uint32_t off)
{
	int s = slot_of(base);
	uint32_t v = (s >= 0 && (off >> 2) < REGSLOTS) ? regf[s][off >> 2]
						    : 0;
	if (base == PMGR_BASE && pmgr_armed) {
		if (pmgr_due > 0) {
			pmgr_due--;
		} else if (!pmgr_never) {
			v &= ~PMGR_PS_ACTUAL;
			v |= PMGR_PS_ACTIVE << 4;
			if (pmgr_busy)
				v |= PMGR_BUSY;
			regf[s][off >> 2] = v;
		}
		return v;
	}
	int d = (base == DART0) ? 0 : (base == DART1) ? 1 :
		(base == DART2) ? 2 : -1;
	if (d >= 0) {
		if (off == DART_STREAM_COMMAND) {
			if (dart_busy_due > 0) {
				dart_busy_due--;
			} else if (d != dart_hang) {
				v &= ~DART_STREAM_CMD_BUSY;
				regf[s][off >> 2] = v;
			}
			return v;
		}
		if (off == DART_ERROR)
			return (dart_fault_armed && d == dart_fault_idx)
				? DART_ERROR_FLAG : 0;
		if (off == DART_ERROR_ADDR_LO) return 0x0001a000;
		if (off == DART_ERROR_ADDR_HI) return 0;
		return v;
	}
	if (base == ANE_TM) {
		if (off == TM_IRQ_EVTC(0) && evt_overflow)
			return 65;
		if (off == TM_IRQ_EVTC(0)) return evt_count[0];
		if (off == TM_IRQ_EVTC(1)) return evt_count[1];
		if (off == TM_IRQ_INFO(0))
			return evt_count[0] ? (evt_count[0]--, evt_info[0]) : 0;
		if (off == TM_IRQ_INFO(1))
			return evt_count[1] ? (evt_count[1]--, evt_info[1]) : 0;
		return v;
	}
	if (base == ANE_TQ && off == TQ_NID1(QID) && force_nid)
		return force_nid;
	return v;
}

static void dsb(void) {}
static void isb(void) {}
static void dc_op_range(void *p, size_t n, int clean)
{
	(void)p; (void)n; (void)clean;
}

/* ---------- uart capture ---------- */

static char out_buf[262144];
static size_t out_n;

static void uart_putc(char c)
{
	if (out_n < sizeof(out_buf) - 1)
		out_buf[out_n++] = c;
}

#include "ane_add_io.h"
#include "ane_add.h"

/* fake engine: on TM_PUSH, emulate the device writing the output tile
 * through the mapped buffers and posting one event on each IRQ line. */
static void engine_run(void)
{
	for (int j = 0; j < NLANES; j++) {
		uint16_t v = (j == engine_bad_lane) ? 0xffff
						    : expected_lane(j);
		*(uint16_t *)(buf_out + j * LANE_BYTES) = v;
	}
	uint32_t info = 0x05000000U | (ANE_FIFO_NID << 16);
	evt_count[0] = evt_count[1] = 1;
	evt_info[0] = evt_info[1] = info;
	regf[slot_of(ANE_TM)][TM_STATUS >> 2] = TM_IS_IDLE;
}

/* ---------- checks ---------- */

static int fails, checks;

static void ok(int cond, const char *msg)
{
	checks++;
	if (!cond) {
		fails++;
		printf("FAIL: %s\n", msg);
	}
}

static int out_has(const char *s)
{
	out_buf[out_n] = 0;
	return strstr(out_buf, s) != NULL;
}

static void reset_state(void)
{
	memset(regf, 0, sizeof regf);
	nwr = 0;
	out_n = 0;
	pmgr_never = pmgr_busy = pmgr_slow = pmgr_armed = pmgr_due = 0;
	dart_hang = -1; dart_busy_due = 0;
	dart_fault_armed = 0; dart_fault_idx = 0;
	evt_overflow = 0; engine_fires = 1; engine_bad_lane = -1;
	force_nid = 0; evt_count[0] = evt_count[1] = 0;
	evt_info[0] = evt_info[1] = 0;
	memset(buf_out, 0, sizeof buf_out);
}

/* next write-log index where (base,off) appears at-or-after i, else -1 */
static long wr_next(uintptr_t base, uint32_t off, long i)
{
	for (; i < (long)nwr; i++)
		if (wlog[i].base == base && wlog[i].off == off)
			return i;
	return -1;
}

/* last write-log index where (base,off) appears strictly before i */
static long wr_last(uintptr_t base, uint32_t off, long i)
{
	for (long j = i - 1; j >= 0; j--)
		if (wlog[j].base == base && wlog[j].off == off)
			return j;
	return -1;
}

static void check_pmgr_order(void)
{
	long at = 0;
	for (unsigned i = 0; i < sizeof(PMGR_CHAIN)/sizeof(PMGR_CHAIN[0]);
	     i++) {
		at = wr_next(PMGR_BASE, PMGR_CHAIN[i], at);
		ok(at >= 0, "pmgr chain write missing/out of order");
		if (at < 0) return;
		ok((wlog[at].v & PMGR_PS_TARGET) == PMGR_PS_ACTIVE &&
		   !(wlog[at].v & (PMGR_DEV_DISABLE | PMGR_PS_RESET |
				   PMGR_AUTO_ENABLE | PMGR_BUSY | PMGR_PS_FLAGS)),
		   "pmgr write did not carry target=0xf");
		at++;
	}
}

static void check_dart_writes(uintptr_t base)
{
	long i = wr_next(base, DART_TTBR, 0);
	ok(i >= 0, "dart ttbr write missing");
	if (i >= 0)
		ok(wlog[i].v ==
		   (DART_TTBR_VALID | (LO32(dart_mid) >> DART_TTBR_SHIFT)),
		   "dart ttbr value wrong");
	i = wr_next(base, DART_TCR, 0);
	ok(i >= 0 && wlog[i].v == DART_TCR_TRANSLATE, "dart tcr wrong");
	i = wr_next(base, DART_STREAM_SELECT, 0);
	ok(i >= 0 && wlog[i].v == 1, "dart stream select wrong");
	i = wr_next(base, DART_STREAM_COMMAND, 0);
	ok(i >= 0 && (wlog[i].v & DART_STREAM_CMD_INVAL),
	   "dart invalidate not issued");
}

/* assert the q4 enqueue lands in payload order, values included */
static void check_enqueue_order(void)
{
	long status = wr_next(ANE_TQ, TQ_STATUS(QID), 0);
	ok(status >= 0 && wlog[status].v == 1, "q4 status write");
	long size1 = wr_next(ANE_TQ, TQ_SIZE1(QID), status);
	ok(size1 >= 0 &&
	   wlog[size1].v == (((ANEC_WANT_TD_SIZE >> 2) - 1) << 16),
	   "q4 size1");
	long addr1 = wr_next(ANE_TQ, TQ_ADDR1(QID), size1);
	ok(addr1 >= 0 && wlog[addr1].v == IOVA_BTSP, "q4 addr1");
	long nid1 = wr_next(ANE_TQ, TQ_NID1(QID), addr1);
	ok(nid1 >= 0 && wlog[nid1].v == ((ANE_FIFO_NID << 8) | 1),
	   "q4 nid1");
	/* named bars overwrite the tile-zero run: last write wins */
	uint32_t want_bdx[5] = { CMD_BUF_BDX, KRN_BUF_BDX, OUT_BDX,
			       IN0_BDX, IN1_BDX };
	uint32_t want_iova[5] = {
		IOVA_CMD,
		IOVA_CMD + ((ANEC_WANT_TSK_SIZE + ANE_CMD_GRAN - 1) &
			    ~(ANE_CMD_GRAN - 1)),
		IOVA_OUT, IOVA_IN0, IOVA_IN1 };
	for (int b = 0; b < 5; b++) {
		long w = wr_last(ANE_TQ, TQ_BAR1(QID, want_bdx[b]), size1);
		ok(w > status && wlog[w].v == want_iova[b],
		   "q4 bar value wrong");
	}
	long push = wr_next(ANE_TM, TM_PUSH, nid1);
	ok(push >= 0 &&
	   wlog[push].v == (TQ_PRTY_TABLE[QID] | ((QID & 7) << 8)),
	   "tm push");
}

static void case_happy(void)
{
	reset_state();
	int rc = payload_main();
	ok(rc == 0, "happy: payload_main returned 0");
	ok(out_has("ANE_ADD_RESULT PASS"), "happy: PASS marker");
	ok(out_has("mismatched lanes: 0/64"), "happy: zero bad lanes");
	ok(out_has("darts: 3x sid0 ttbr+tcr+enable+invalidate"),
	   "happy: dart line");
	ok(out_has("pushed"), "happy: pushed line");
	ok(out_has("tm: TQ_EN |= 0x1000"), "happy: tm line");
	{
		char want[NLANES * 4 + 16];
		int n = sprintf(want, "RESULT_VALID=");
		for (int j = 0; j < NLANES; j++) {
			uint16_t g = expected_lane(j);
			n += sprintf(want + n, "%02x%02x", g & 0xff,
				     g >> 8);
		}
		ok(out_has(want), "happy: RESULT_VALID bytes");
	}
	/* every mapped leaf pte points at its buffer, valid+end */
	struct { uint32_t iova, pages; uint8_t *buf; } maps[5] = {
		{ IOVA_BTSP, 1, buf_btsp }, { IOVA_CMD, 5, buf_cmd },
		{ IOVA_OUT, 4, buf_out }, { IOVA_IN0, 4, buf_in0 },
		{ IOVA_IN1, 4, buf_in1 },
	};
	for (int m = 0; m < 5; m++)
		for (uint32_t i = 0; i < maps[m].pages; i++) {
			uint32_t idx = ((maps[m].iova + i * 4096) >> 12)
				& 0x1ff;
			uint64_t want =
				(((uintptr_t)maps[m].buf + i * 4096) &
				 DART_PTE_ADDR_MASK) |
				DART_PTE_SUBPAGE_END | DART_PTE_VALID;
			ok(dart_leaf[idx] == want, "leaf pte wrong");
		}
	ok((dart_mid[0] & DART_PTE_ADDR_MASK) ==
	   ((uintptr_t)dart_leaf & DART_PTE_ADDR_MASK) &&
	   (dart_mid[0] & DART_PTE_VALID), "dart_mid[0] wrong");
	check_pmgr_order();
	check_dart_writes(DART0);
	check_dart_writes(DART1);
	check_dart_writes(DART2);
	check_enqueue_order();
	/* release: NID1 bit0 cleared, then STATUS=0 */
	long push = wr_next(ANE_TM, TM_PUSH, 0);
	long nid = wr_next(ANE_TQ, TQ_NID1(QID), push);
	ok(nid >= 0 && (wlog[nid].v & 1) == 0, "release clears nid bit0");
	long st = wr_next(ANE_TQ, TQ_STATUS(QID), nid);
	ok(st >= 0 && wlog[st].v == 0, "release drops q4 status");
}

static void case_badlane(void)
{
	reset_state();
	engine_bad_lane = 7;
	int rc = payload_main();
	ok(rc == 1, "badlane: rc 1");
	ok(out_has("mismatched lanes: 1/64"), "badlane: one bad lane");
	ok(out_has("ANE_ADD_RESULT FAIL"), "badlane: FAIL marker");
}

static void case_pmgr_timeout(void)
{
	reset_state();
	pmgr_never = 1;
	int rc = payload_main();
	ok(rc == -1, "pmgr_timeout: rc -1");
	ok(out_has("pmgr 0x00470"), "pmgr_timeout: first chain word");
	ok(out_has("rc=1"), "pmgr_timeout: timeout rc");
	ok(out_has("power-up failed; abort"), "pmgr_timeout: abort");
}

static void case_pmgr_busy(void)
{
	reset_state();
	pmgr_busy = 1;
	int rc = payload_main();
	ok(rc == -1, "pmgr_busy: rc -1");
	ok(out_has("rc=2"), "pmgr_busy: busy-latch rc");
	ok(out_has("power-up failed; abort"), "pmgr_busy: abort");
}

static void case_dart_hang(void)
{
	reset_state();
	dart_hang = 1;
	int rc = payload_main();
	ok(rc == -1, "dart_hang: rc -1");
	ok(out_has("dart invalidate timed out on dart1"),
	   "dart_hang: named dart");
}

static void case_dart_fault(void)
{
	reset_state();
	dart_fault_armed = 1; dart_fault_idx = 2;
	int rc = payload_main();
	ok(rc == -1, "dart_fault: rc -1");
	ok(out_has("dart fault on dart2"), "dart_fault: named dart");
	ok(out_has("status 0x80000000"), "dart_fault: error word");
}

static void case_overflow(void)
{
	reset_state();
	evt_overflow = 1;
	int rc = payload_main();
	ok(rc == -1, "overflow: rc -1");
	ok(out_has("event overflow pre-push; abort"), "overflow: abort");
}

static void case_evt_late(void)
{
	reset_state();
	engine_fires = 0;
	int rc = payload_main();
	ok(rc == -1, "evt_late: rc -1");
	ok(out_has("finished=0"), "evt_late: nothing finished");
	ok(out_has("poll timed out; abort"), "evt_late: timeout abort");
}

static void case_nid_mismatch(void)
{
	reset_state();
	force_nid = (0x41 << 8) | 1;
	int rc = payload_main();
	ok(rc == -1, "nid_mismatch: rc -1");
	ok(out_has("nid mismatch on release, want 0x00000040 got 0x00000041"),
	   "nid_mismatch: named values");
	long push = wr_next(ANE_TM, TM_PUSH, 0);
	long st = wr_next(ANE_TQ, TQ_STATUS(QID), push);
	long nid = wr_next(ANE_TQ, TQ_NID1(QID), push);
	ok(st >= 0 && nid >= 0 && st < nid,
	   "nid_mismatch: wedge order (status before nid)");
}

static void case_geometry(void)
{
	reset_state();
	int rc = payload_main();
	ok(rc == -1, "geometry: rc -1");
	ok(out_has("fixture geometry mismatch; abort"),
	   "geometry: abort");
}

struct { const char *name; void (*fn)(void); } cases[] = {
	{ "happy", case_happy },
	{ "badlane", case_badlane },
	{ "pmgr_timeout", case_pmgr_timeout },
	{ "pmgr_busy", case_pmgr_busy },
	{ "dart_hang", case_dart_hang },
	{ "dart_fault", case_dart_fault },
	{ "overflow", case_overflow },
	{ "evt_late", case_evt_late },
	{ "nid_mismatch", case_nid_mismatch },
	{ "geometry", case_geometry },
};

int main(int argc, char **argv)
{
	for (unsigned i = 0; i < sizeof(cases)/sizeof(cases[0]); i++) {
#ifdef GEOFAIL
		if (strcmp(cases[i].name, "geometry"))
			continue;
#else
		if (!strcmp(cases[i].name, "geometry") && argc < 2)
			continue;	/* needs the truncated-blob binary */
#endif
		if (argc > 1 && strcmp(argv[1], cases[i].name))
			continue;
		cases[i].fn();
	}
	printf("%s: %d checks, %d failed\n",
	       fails ? "FAIL" : "PASS", checks, fails);
	return fails ? 1 : 0;
}
