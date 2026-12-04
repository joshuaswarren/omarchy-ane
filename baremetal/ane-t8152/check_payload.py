#!/usr/bin/env python3
"""Host checks for the ane-t8152 payload image, no Mac needed.

1. The register constants in regs.h match the checked-in T8152 row
   (ane/h18/ane_h18_soc.c) and the constants table
   (docs/ane-constants-t6021-t8152.md).
2. The payload writes ONLY the windows its rungs own: PSD slot REQUEST
   words, the uart TX register, the rung-3 DART register program
   (TCR/TTBR/ENABLE_STREAMS/ERROR/PROTECT/UNPROTECT/TLB_CMD and the ADT
   tunables) plus the DAPF aperture probe's UNPROTECT/PROTECT lock words
   on dart0, and — since rung 4 — the ASC CPU_CONTROL word and the
   Postoffice TX slot (the RTKit replies). The write-site audit greps
   payload.c for mmio_w32 and po_store16 uses and asserts each first
   argument names a PSD, UART, DART, ASC or POFFICE target.
3. dart_program's register-write order matches apple_dart_hw_reset +
   apple_dart_setup_translation (UNPROTECT -> sid clear -> ENABLE_STREAMS
   -> ERROR -> flush -> attach -> flush -> PROTECT), and rung3 applies
   the ADT tunables before each instance's program call.
4. rung4's RTKit replies (HELLO/EPMAP/STARTEP/AP_PWR words), the
   system-endpoint set, EPMAP last-flag bit 51 and boot_wait=300ms all
   match ane_h18_main.c ane_h18_rtkit_step.
5. rung5's SCRATCH handshake order matches ane_h18_handshake +
   ane_h18_chan_step (ready/limit gate -> publish -> wake -> table wait
   -> validate -> own H2T -> READY-in-3 -> clear wait).
6. The image links and is nonempty.
"""
import re, sys, pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]

def check(name, ok, detail=""):
    print(("PASS" if ok else "FAIL"), name, detail)
    return ok

ok = True
src = (pathlib.Path(__file__).parent / "payload.c").read_text()
regs = (pathlib.Path(__file__).parent / "regs.h").read_text()

soc = (ROOT / "ane/h18/ane_h18_soc.c").read_text()
m = re.search(r"ane_t8152_soc\s*=\s*\{(.*?)\};", soc, re.S)
row = m.group(1)

def grab(pat, text):
    mm = re.search(pat, text)
    return mm.group(1) if mm else None

# 1. window bases match the checked-in row
for name, rxp, want in [
    ("asc", r"\.asc_pa\s*=\s*(0x[0-9a-f]+)", "0x419600000"),
    ("rvbar", r"\.rvbar_pa\s*=\s*(0x[0-9a-f]+)", "0x419050000"),
    ("mbox", r"\.mbox_pa\s*=\s*(0x[0-9a-f]+)", "0x316000000"),
    ("engine", r"\.engine_pa\s*=\s*(0x[0-9a-f]+)", "0x418000000"),
    ("scratch", r"\.scratch_pa\s*=\s*(0x[0-9a-f]+)", "0x4198a0000"),
]:
    val = grab(rxp, row)
    ok &= check(f"soc row {name}", val == want, f"{val} vs {want}")

# regs.h uses engine-relative offsets consistent with the row
ok &= check("regs ENGINE_PA", "0x418000000" in regs)
ok &= check("regs CPU_STATUS off 0x1600048", "0x1600048" in regs)
ok &= check("regs SCRATCH0 off 0x18a0024", "0x18a0024" in regs)
ok &= check("regs doorbell 0x18a4000", "0x18a4000" in regs)
ok &= check("regs pending 0x18ac000", "0x18ac000" in regs)
ok &= check("regs ack 0x18b0000", "0x18b0000" in regs)
ok &= check("regs PSD base", "0x303a10000" in regs)
ok &= check("regs postoffice", "0x316010c00" in regs)

# rung 4: the RTKit dialect is wired (HELLO + EPMAP + power answers)
ok &= check("rung4 HELLO handled", "RTK_HELLO" in src)
ok &= check("rung4 EPMAP handled", "RTK_EPMAP" in src)
ok &= check("rung4 version 12", "RTK_VERSION" in regs and "12U" in regs)
ok &= check("rung4 CPU_CONTROL write", "ASC_CPU_CONTROL" in src)
ok &= check("rung4 paired TX store", "po_store16(POFFICE_TX" in src)
ok &= check("rung4 fw segment map", "FW_TEXT_IOVA" in regs and "FW_DATA_PA" in regs)

# rung 5: the shipped-system SCRATCH handshake is wired
ok &= check("rung5 wake + ready", "HS_WAKE" in regs and "HS_READY" in regs)
ok &= check("rung5 init block", "HS_BLOCK_SIZE" in regs and "0x174" in regs)
ok &= check("rung5 SCRATCH writes", "MBI_SCRATCH" in src)
ok &= check("rung5 sharemalloc answered", "mal_poll" in src and "SHAREDMALLOC" in src)
ok &= check("rung5 channel table checked", "HS_CH_ENTRY" in regs and "surf_of" in src)

# hs_put stores little-endian like the reference ane_h18_hs_put and the
# le64 read its fields pair with; a descending-offset store ships the
# init block and every command record byte-reversed.
mm = re.search(r"hs_put\(uint8_t \*b[^)]*\)\s*\{(.*?)\n\}", src, re.S)
put_body = mm.group(1) if mm else ""
ok &= check("hs_put little-endian",
            re.search(r"b\[off \+ i\]\s*=\s*\(uint8_t\)\(v >> \(8 \* i\)\)", put_body) is not None,
            put_body.strip()[:60])

# rung 3's scratch page is a probe, not a held window: it shares the
# leaf span the handshake surfaces take, so it must be unmapped before
# rung 5 maps the pool or the first dart_map_range returns -1.
ok &= check("rung3 scratch leaf unmapped",
            "dart_unmap_one" in src and "dart_unmap_one(iova, ntab)" in src)

# 2. every write site touches a PSD, UART, DART, ASC, POFFICE or MBI word only
writes = [w for w in re.findall(r"mmio_w32\(([^,]+),", src) if w.strip() != "uint64_t pa"]
writes += [w for w in re.findall(r"po_store16\(([^,]+),", src) if w.strip() != "uint64_t pa"]
ok &= check("mmio writes exist", len(writes) > 0, str(len(writes)))
for w in writes:
    lw = w.lower()
    ok &= check("write site is PSD/UART/DART/ASC/PO/MBI",
                any(t in lw for t in ("psd", "uart", "dart", "asc", "poffice", "mbi")), w)

# 4. line-for-line against ane_h18: every regs.h constant that names an
#    ane_h18.h define carries that define's value; every derived address
#    recomputes from the header's building blocks and the soc row. A
#    drifted literal fails here instead of at run time.
hdr = (ROOT / "ane/h18/ane_h18.h").read_text()

def define_table(text):
    out = {}
    for mm in re.finditer(r"#define\s+([A-Z0-9_]+)\s+([^\n]+)$", text, re.M):
        name = mm.group(1)
        expr = re.sub(r"/\*.*?\*/", "", mm.group(2))
        expr = re.sub(r"/\*.*$", "", expr)
        expr = re.sub(r"//.*", "", expr).strip()
        if not expr or "(" in name:
            continue
        out[name] = expr
    return out

h18d, regsd = define_table(hdr), define_table(regs)

def ev(expr, env):
    e = re.sub(r"(0x[0-9a-fA-F]+|\d+)[uUlL]*\b", r"\1", expr)
    e = re.sub(r"\bSZ_1M\b", str(1 << 20), e)
    for _ in range(8):
        e2 = re.sub(r"\b[A-Z][A-Z0-9_]+\b",
                    lambda mo: str(env[mo.group(0)]) if mo.group(0) in env
                    else mo.group(0), e)
        if e2 == e:
            break
        e = e2
    if not re.fullmatch(r"[0-9a-fA-FxX()<>|&+~*\- \t]+", e):
        raise ValueError(f"unhandled define expr {expr!r} -> {e!r}")
    return eval(e, {"__builtins__": {}}, {})

h18v, regv = {}, {}
for _ in range(4):
    for n, x in h18d.items():
        if n not in h18v:
            try:
                h18v[n] = ev(x, h18v)
            except Exception:
                pass
    for n, x in regsd.items():
        if n not in regv:
            try:
                regv[n] = ev(x, {**h18v, **regv})
            except Exception:
                pass

# scalar constants: regs.h name -> ane_h18.h define it must equal
for rn, an in [
    ("PSD_BASE", "ANE_H18_PSD_BASE"), ("PSD_WIN_SIZE", "ANE_H18_PSD_WIN_SIZE"),
    ("PSD_STATUS", "ANE_H18_PSD_STATUS"), ("PSD_REQUEST", "ANE_H18_PSD_REQUEST"),
    ("PSD_DIAG", "ANE_H18_PSD_DIAG"), ("PSD_VALID", "ANE_H18_PSD_VALID"),
    ("PSD_STATE_MASK", "ANE_H18_PSD_STATE_MASK"),
    ("PSD_P0_RUN", "ANE_H18_PSD_P0_RUN"), ("PSD_P6_RAIL", "ANE_H18_PSD_P6_RAIL"),
    ("CPU_RUN", "ANE_H18_CPU_RUN"), ("CPU_ST_RUNNING", "ANE_H18_ST_RUNNING"),
    ("CPU_ST_STOPPED", "ANE_H18_ST_STOPPED"),
    ("DART_INSTANCES", "ANE_H18_DART_INSTANCES"),
    ("DART_INST_STRIDE", "ANE_H18_DART_INST_STRIDE"),
    ("POFFICE_MAXMSG", "ANE_H18_PO_MAXMSG"),
    ("POFFICE_MAXSEND", "ANE_H18_PO_MAXSEND"),
    ("HS_WAKE", "ANE_H18_HS_WAKE"), ("HS_READY", "ANE_H18_HS_READY"),
    ("HS_REQ_LIMIT", "ANE_H18_HS_REQ_LIMIT"),
    ("HS_BLOCK_SIZE", "ANE_H18_HS_BLOCK_SIZE"),
    ("HS_POOL_SIZE", "ANE_H18_HS_POOL_SIZE"),
    ("HS_IPC_MAX", "ANE_H18_HS_IPC_MAX"),
    ("HS_CH_COUNT", "ANE_H18_CH_COUNT"), ("HS_CH_ENTRY", "ANE_H18_CH_ENTRY"),
    ("HS_CH_NAME_LEN", "ANE_H18_CH_NAME_LEN"), ("HS_CH_SLOT", "ANE_H18_CH_SLOT"),
    ("HS_CH_MAX_SLOTS", "ANE_H18_CH_MAX_SLOTS"),
    ("HS_MAL_MAX_BUFS", "ANE_H18_MAL_MAX_BUFS"),
    ("HS_MAL_MAX_SIZE", "ANE_H18_MAL_MAX_SIZE"),
    ("RTK_TYPE_SHIFT", "ANE_H18_RTK_TYPE_SHIFT"),
    ("RTK_HELLO", "ANE_H18_RTK_HELLO"), ("RTK_HELLO_REPLY", "ANE_H18_RTK_HELLO_REPLY"),
    ("RTK_STARTEP", "ANE_H18_RTK_STARTEP"),
    ("RTK_SET_IOP_PWR", "ANE_H18_RTK_SET_IOP_PWR"),
    ("RTK_IOP_PWR_ACK", "ANE_H18_RTK_IOP_PWR_ACK"),
    ("RTK_EPMAP", "ANE_H18_RTK_EPMAP"), ("RTK_AP_PWR", "ANE_H18_RTK_AP_PWR"),
    ("RTK_PWR_ON", "ANE_H18_RTK_PWR_ON"), ("RTK_IOP_IDLE", "ANE_H18_RTK_IOP_IDLE"),
    ("RTK_VERSION", "ANE_H18_RTK_VERSION"), ("RTK_APP_EP", "ANE_H18_RTK_APP_EP"),
    ("CSNE_START", "ANE_H18_CSNE_START"),
    ("CSNE_CONFIG_GET", "ANE_H18_CSNE_CONFIG_GET"),
    ("CSNE_RESOURCE_INFO_GET", "ANE_H18_CSNE_RESOURCE_INFO_GET"),
    ("CSNE_LOAD_PROGRAM", "ANE_H18_CSNE_LOAD_PROGRAM"),
    ("CSNE_DESTROY_PROGRAM", "ANE_H18_CSNE_DESTROY_PROGRAM"),
    ("CSNE_CREATE_PROCESS", "ANE_H18_CSNE_CREATE_PROCESS"),
    ("CSNE_TERMINATE_PROCESS", "ANE_H18_CSNE_TERMINATE_PROCESS"),
    ("CSNE_PROCEDURE_CALL", "ANE_H18_CSNE_PROCEDURE_CALL"),
    ("CSNE_PRINT_ENABLE", "ANE_H18_CSNE_PRINT_ENABLE"),
]:
    got, want = regv.get(rn), h18v.get(an)
    ok &= check(f"h18 {rn} == {an}",
                got is not None and want is not None and got == want,
                f"{got} vs {want}")

# derived addresses: regs.h value recomputed from h18 building blocks
# and the soc row literals
def hv(n):
    return h18v.get(n)

eng = regv.get("ENGINE_PA") or 0x418000000
for rn, want in [
    ("ASC_CPU_CONTROL", None if hv("ANE_H18_ASC_CPU_CONTROL") is None else
     eng + 0x1600000 + hv("ANE_H18_ASC_CPU_CONTROL")),
    ("ASC_CPU_STATUS", None if hv("ANE_H18_ASC_CPU_STATUS") is None else
     eng + 0x1600000 + hv("ANE_H18_ASC_CPU_STATUS")),
    ("ASC_RVBAR", 0x419050000),
    ("MBI_DOORBELL", None if hv("ANE_H18_DOORBELL_OFF") is None else
     eng + hv("ANE_H18_DOORBELL_OFF")),
    ("MBI_IPI_PENDING", None if hv("ANE_H18_IPI_PENDING_OFF") is None else
     eng + hv("ANE_H18_IPI_PENDING_OFF")),
    ("MBI_IPI_ACK", None if hv("ANE_H18_IPI_ACK_OFF") is None else
     eng + hv("ANE_H18_IPI_ACK_OFF")),
    ("DART0_PA", 0x419800000),
    ("DART_DAPF_PA", 0x419810000),
    ("DART_WIN_SIZE", 0xC000),
    ("RVBAR_EXPECT", 0x10000000001),
    ("POFFICE_APERTURE",
     None if hv("ANE_H18_PO_ALIAS_OFF") is None or hv("ANE_H18_PO_STRIDE") is None
     else 0x316000000 + hv("ANE_H18_PO_ALIAS_OFF") + 2 * 12 * hv("ANE_H18_PO_STRIDE")),
    ("DART_VM_BASE", 0x10000000000),
]:
    got = regv.get(rn)
    ok &= check(f"h18 derived {rn}", got is not None and want is not None and got == want,
                f"{got!r} vs {want!r}")

# function-like macros evaluated at their base arguments
mm = re.search(r"#define\s+MBI_SCRATCH\(i\)\s*(\([^\n]+)", regs)
if mm:
    body = re.sub(r"/\*.*?\*/", "", mm.group(1)).strip()
    got = ev(body.replace("(i)", "0"), {**h18v, **regv})
    ok &= check("h18 MBI_SCRATCH(0)", got == eng + 0x18A0000 + h18v["ANE_H18_SCRATCH_OFF"],
                f"{got:#x}")
else:
    ok &= check("h18 MBI_SCRATCH(0)", False, "macro not found")
for rn, off in [("POFFICE_RX", "ANE_H18_PO_RX"), ("POFFICE_TX", "ANE_H18_PO_TX"),
                ("POFFICE_STATUS", "ANE_H18_PO_STATUS")]:
    mm = re.search(rf"#define\s+{rn}\s*\(\s*POFFICE_APERTURE\s*\+\s*(0x[0-9a-f]+)\s*\)", regs)
    got = int(mm.group(1), 16) if mm else None
    ok &= check(f"h18 {rn} offset", got == h18v[off], f"{got} vs {h18v[off]}")

# soc-row firmware segments and rvbar vs the payload's staged map
segs = re.findall(r"\.pa\s*=\s*(0x[0-9a-f]+)[uUlL]*,\s*\.size\s*=\s*(0x[0-9a-f]+),\s*\.iova\s*=\s*(0x[0-9a-f]+)", row)
ok &= check("h18 fw_seg rows found", len(segs) >= 2, str(len(segs)))
for tag, pa_n, iova_n, sz_n in [
    ("TEXT", "FW_TEXT_PA", "FW_TEXT_IOVA", "FW_TEXT_SIZE"),
    ("DATA", "FW_DATA_PA", "FW_DATA_IOVA", "FW_DATA_SIZE"),
]:
    seg = segs[0] if tag == "TEXT" else segs[1]
    ok &= check(f"h18 fw_seg {tag} pa", regv.get(pa_n) == int(seg[0], 16),
                f"{regv.get(pa_n):#x} vs {seg[0]}")
    ok &= check(f"h18 fw_seg {tag} iova", regv.get(iova_n) == int(seg[2], 16),
                f"{regv.get(iova_n):#x} vs {seg[2]}")
    ok &= check(f"h18 fw_seg {tag} size", regv.get(sz_n) == int(seg[1], 16),
                f"{regv.get(sz_n):#x} vs {seg[1]}")

# payload.c's candidate-channel log probe mirrors the kernel's: same
# base bank, same stride, same three channels
ok &= check("h18 po cand channels",
            "po_cand[3] = { 12, 24, 25 }" in src)
mm = re.search(r"#define\s+PO_STRIDE\s+(0x[0-9a-f]+)\b", src)
ok &= check("h18 po cand stride",
            mm is not None and int(mm.group(1), 16) == h18v["ANE_H18_PO_STRIDE"])
mm = re.search(r"#define\s+POFFICE_BASE\s+(0x[0-9a-f]+)", src)
ok &= check("h18 po cand base", mm is not None and int(mm.group(1), 16) == 0x316000000)

# 5. the T8110 DART register model vs drivers/iommu/apple-dart.c
#    (apple_dart_hw_t8110) and io-pgtable-dart.c (APPLE_DART2), values
#    transcribed from the kernel: aurora-linux HEAD 2026-12-04.
#    DART_LOCK_DAPF is intentionally absent — the kernel models only
#    PROTECT bit0; the aperture lock bit is ADT-evidence sourced.
for rn, want in [
    ("DART_PARAMS3", 0x08), ("DART_PARAMS4", 0x0C),
    ("DART_TLB_CMD", 0x80), ("DART_TLB_CMD_BUSY", 1 << 31),
    ("DART_TLB_CMD_OP_ALL", 0), ("DART_TLB_CMD_OP_SID", 1),
    ("DART_TLB_CMD_V2", 1 << 15), ("DART_TLB_TIMEOUT_MS", 2000 // 1000),
    ("DART_ERROR", 0x100), ("DART_ERROR_FLAG", 1 << 31),
    ("DART_ERROR_MASK", 0x104),
    ("DART_ERROR_ADDR_LO", 0x170), ("DART_ERROR_ADDR_HI", 0x174),
    ("DART_PROTECT", 0x200), ("DART_UNPROTECT", 0x204),
    ("DART_PROTECT_LOCK", 0x208), ("DART_LOCK_TTBR_TCR", 1),
    ("DART_ENABLE_STREAMS", 0xC00),
    ("DART_TCR", 0x1000), ("DART_TCR_TRANSLATE", 1),
    ("DART_TCR_FOUR_LEVEL", 1 << 3),
    ("DART_TTBR", 0x1400), ("DART_TTBR_VALID", 1),
    ("DART_PGSZ", 0x4000), ("DART_PTES", 2048),
    ("DART_PTE_VALID", 1),
    ("DART_PTE_SUBPAGE_END", 0xFFF << 40),
]:
    got = regv.get(rn)
    ok &= check(f"t8110 {rn}", got is not None and got == want,
                f"{got!r} vs {want:#x}")

# functional macros vs the kernel's field layout (GENMASK/paddr_to_iopte)
def macro_body(name):
    mm = re.search(rf"#define\s+{name}\(\w+\)\s*(\([^\n]+|\w[^\n]*)", regs)
    if not mm:
        return None
    b = re.sub(r"/\*.*?\*/", "", mm.group(1))
    b = re.sub(r"/\*.*$", "", b).strip()
    return b

def eval_macro(name, argname, argval):
    b = macro_body(name)
    if b is None:
        return None
    env = {**h18v, **regv, argname: argval}
    e = re.sub(r"(0x[0-9a-fA-F]+|\d+)[uUlL]*\b", r"\1", b)
    e = re.sub(rf"\b{argname}\b", str(argval), e)
    for _ in range(6):
        e2 = re.sub(r"\b[A-Z][A-Z0-9_]+\b",
                    lambda mo: str(env[mo.group(0)]) if mo.group(0) in env
                    else mo.group(0), e)
        if e2 == e:
            break
        e = e2
    if not re.fullmatch(r"[0-9a-fA-FxX()<>|&+~*\- \t]+", e):
        return None
    return eval(e, {"__builtins__": {}}, {})

test_pa = 0x100014E8000
for name, argname, argval, want in [
    # GENMASK(21,16) va width, GENMASK(29,24) pa width, GENMASK(8,0) sids
    ("DART_PARAMS3_VA", "v", 0x00250000, 0x25),
    ("DART_PARAMS3_PA", "v", 0x24000000, 0x24),
    ("DART_PARAMS4_SIDS", "v", 0x123401FF, 0x1FF),
    # ttbr: kernel writes (pa >> 14) << 2
    ("DART_TTBR_ADDR", "pa", test_pa, (test_pa >> 14) << 2),
    # pte paddr: kernel (pa >> 4) & GENMASK_ULL(37,10)
    ("DART_PTE_PADDR", "pa", test_pa, (test_pa >> 4) & 0x3FFFFFFC00),
    # level shift: bits_per_level 11 (16 KiB granule, 8-byte ptes)
    ("DART_LEVEL_SHIFT", "lvl", 0, 3),
    ("DART_LEVEL_SHIFT", "lvl", 1, 14),
    ("DART_LEVEL_SHIFT", "lvl", 2, 25),
]:
    got = eval_macro(name, argname, argval)
    ok &= check(f"t8110 macro {name}({argval:#x})",
                got is not None and got == want, f"{got!r} vs {want:#x}")

# 6. dart_program write order: UNPROTECT (when locked) -> per-sid
#    TCR/TTBR clear -> ENABLE_STREAMS -> ERROR clear -> flush ->
#    domain attach (TTBR/TCR) -> flush -> PROTECT restore. This is
#    apple_dart_hw_reset + apple_dart_setup_translation order; a
#    reorder can pass every constant check and still hang the device.
fm = re.search(r"static int dart_program.*?(?=\nstatic|\Z)", src, re.S)
ok &= check("dart_program found", fm is not None)
if fm:
    prog = fm.group(0)
    def posn(needle, n=1):
        i = -1
        for _ in range(n):
            i = prog.find(needle, i + 1)
            if i < 0:
                return len(prog) + 1
        return i
    order = [
        ("unprotect", posn("mmio_w32(base + DART_UNPROTECT")),
        ("sid_clear", posn("mmio_w32(base + DART_TCR + sid * 4, 0)")),
        ("en_streams", posn("mmio_w32(base + DART_ENABLE_STREAMS")),
        ("err_clear", posn("mmio_w32(base + DART_ERROR, v)", 2)),
        ("flush1", posn("dart_flush_sids(base, sids)")),
        ("ttbr_attach", posn("mmio_w32(base + DART_TTBR, ttbr_w)")),
        ("tcr_attach", posn("mmio_w32(base + DART_TCR, tcr_w)")),
        ("flush2", posn("dart_flush_sids(base, sids)", 2)),
        ("protect", posn("mmio_w32(base + DART_PROTECT, lock)")),
    ]
    idxs = [i for (_, i) in order]
    ok &= check("dart_program write order",
                all(a < b for a, b in zip(idxs, idxs[1:])),
                " ".join(f"{n}@{i}" for n, i in order))
    ok &= check("dart_program flushes twice",
                prog.count("dart_flush_sids(base, sids)") >= 2,
                f"count={prog.count('dart_flush_sids(base, sids)')}")

# 7. rung3 applies tunables before programming each instance
#    (apple_dart_hw_reset: apply_own_tunables precedes the disable/clear).
rm = re.search(r"static int rung3.*?(?=\nstatic|\Z)", src, re.S)
ok &= check("rung3 found", rm is not None)
if rm:
    r3 = rm.group(0)
    ti, pi = r3.find("dart_apply_tunables(inst)"), r3.find("dart_program(inst")
    ok &= check("rung3 tunables before program",
                0 <= ti < pi, f"tunables@{ti} program@{pi}")

# 8. rung4's RTKit reply words and the system-endpoint set, evaluated
#    against ane_h18_main.c ane_h18_rtkit_step. The formulas are
#    transcribed from the kernel source; regv/h18v carry the defines.
main_c = (ROOT / "ane/h18/ane_h18_main.c").read_text()
kr = {
    "HELLO_REPLY": (regv["RTK_HELLO_REPLY"] << regv["RTK_TYPE_SHIFT"]) |
                   (regv["RTK_VERSION"] << 16) | regv["RTK_VERSION"],
    "STARTEP5": (regv["RTK_STARTEP"] << regv["RTK_TYPE_SHIFT"]) |
                (5 << 32) | 2,
    "AP_PWR": (regv["RTK_AP_PWR"] << regv["RTK_TYPE_SHIFT"]) | regv["RTK_PWR_ON"],
    "EPMAP_LAST": 1 << 51,
}
ok &= check("rtk EPMAP_LAST == 1<<51", regv.get("RTK_EPMAP_LAST") == kr["EPMAP_LAST"],
            f"{regv.get('RTK_EPMAP_LAST')} vs {kr['EPMAP_LAST']}")
ok &= check("rtk boot_wait 300 == kernel",
            regv.get("RTK_BOOT_WAIT_MS") ==
            int(re.search(r"boot_wait_ms = (\d+)", main_c).group(1)),
            f"{regv.get('RTK_BOOT_WAIT_MS')}")

# system-endpoint set: payload's rtk_system_ep (in regs.h) vs kernel's
kp = re.search(r"ane_h18_rtk_system_ep\(.*?\{(.*?)\}", main_c, re.S)
keps = set(int(x, 0) for x in re.findall(r"ep == (0x[0-9a-f]+|\d+)", kp.group(1))) if kp else set()
ps = re.search(r"rtk_system_ep\(.*?\{(.*?)\}", regs, re.S)
peps = set(int(x, 0) for x in re.findall(r"ep == (0x[0-9a-f]+|\d+)", ps.group(1))) if ps else set()
ok &= check("rtk system_ep set == kernel", keps and keps == peps,
            f"{sorted(peps)} vs {sorted(keps)}")

# the reply words the rung-4 step sends, evaluated to the kernel's
# bit layout: (type<<52) | fields. Structural source presence plus an
# evaluated value.
regs_joined = regs.replace("\\\n", " ")
mm = re.search(r"#define\s+RTK_STARTEP_MSG\(ep\)\s*(\(.*?\))\s*\n", regs_joined)
got = None
if mm:
    body = re.sub(r"/\*.*?\*/", "", mm.group(1)).strip().rstrip(";")
    body = body.replace("(uint64_t)", "")
    got = ev(body.replace("(ep)", "5"), {**h18v, **regv})
ok &= check("rtk STARTEP_MSG(5)", got is not None and got == kr["STARTEP5"],
            f"{got!r} vs {kr['STARTEP5']:#x}")
ok &= check("rtk HELLO reply word",
            "(RTK_HELLO_REPLY << RTK_TYPE_SHIFT)" in src.replace("(uint64_t)", "")
            and "(RTK_VERSION << 16)" in src.replace("(uint64_t)", "")
            and "| RTK_VERSION" in src,
            f"want {kr['HELLO_REPLY']:#x}")
ok &= check("rtk AP_PWR reply word",
            "(RTK_AP_PWR << RTK_TYPE_SHIFT)" in src.replace("(uint64_t)", "")
            and "| RTK_PWR_ON" in src,
            f"want {kr['AP_PWR']:#x}")
ok &= check("rtk EPMAP reply word",
            "(RTK_EPMAP << RTK_TYPE_SHIFT)" in src.replace("(uint64_t)", "")
            and "(msg0 & (7ULL << 32))" in src
            and "last ? RTK_EPMAP_LAST : 1ULL" in src,
            "EPMAP|base|last-or-more")

# 9. rung5 handshake order: READY/limits gate -> publish block in
#    SCRATCH0:1 -> wake in SCRATCH7 -> table wait -> table validation ->
#    H2T ownership -> SCRATCH3 READY -> clear wait. ane_h18_handshake +
#    ane_h18_chan_step order; a reorder desyncs the firmware.
fm = re.search(r"static int rung5.*?(?=\nstatic|\Z)", src, re.S)
if fm is None:
    fm = re.search(r"rung5[^\n]*\(.*?\Z", src, re.S)
ok &= check("rung5 found", fm is not None)
if fm:
    r5 = fm.group(0)
    def p5(needle):
        i = r5.find(needle)
        return i if i >= 0 else len(r5) + 1
    order = [
        ("ready_gate", p5("w[7] != HS_READY")),
        ("req_limit", p5("w[0]")),
        ("publish_lo", p5("mmio_w32(MBI_SCRATCH(0)")),
        ("publish_hi", p5("mmio_w32(MBI_SCRATCH(1)")),
        ("wake", p5("mmio_w32(MBI_SCRATCH(7), HS_WAKE)")),
        ("table_read", p5("table = ((uint64_t)s1 << 32)")),
        ("h2t_own", p5("slot")),
        ("s3_ready", p5("mmio_w32(MBI_SCRATCH(3), HS_READY)")),
        ("s3_read", p5("mmio_r32(MBI_SCRATCH(3))")),
    ]
    idxs = [i for (_, i) in order]
    ok &= check("rung5 scratch order",
                all(a < b for a, b in zip(idxs, idxs[1:])),
                " ".join(f"{n}@{i}" for n, i in order))

# 10. rung6 wire field offsets vs the ane_h18.h command docs:
#     LOAD_PROGRAM records at +8, flags@0/id@+4/iova@+0x18/size@+0x20,
#     program id reply at +0x1b8, command 0x1c0 bytes; CREATE_PROCESS
#     prog@+8 id back at +0xc (0x10 bytes); PROCEDURE_CALL prog@+8,
#     proc@+0xc, priority@+0x18, cookie@+0x20, count@+0x28, elements at
#     +0x60 with flags/id/type/iova/size at the same record offsets.
for lit, what in [
    ("hs_put(r, 0x00, 4, 1)", "record flags@0x00=1"),
    ("hs_put(r, 0x04, 4, pd.sec[i].id)", "section id@+0x04"),
    ("hs_put(r, 0x18, 8, iova)", "section iova@+0x18"),
    ("hs_put(r, 0x20, 8, size)", "section size@+0x20"),
    ("hs_put(cmd, 0x1b8, 4, ~0u)", "program id slot +0x1b8"),
    ("CSNE_LOAD_PROGRAM, 0x1c0", "LOAD_PROGRAM 0x1c0 bytes"),
    ("hs_put(cmd, 8, 4, prog)", "CREATE_PROCESS prog@+8"),
    ("hs_put(cmd, 0xc, 4, ~0u)", "process id slot +0x0c"),
    ("CSNE_CREATE_PROCESS, 0x10", "CREATE_PROCESS 0x10 bytes"),
    ("hs_put(cmd, 0xc, 4, proc)", "PROCEDURE_CALL proc@+0x0c"),
    ("hs_put(cmd, 0x18, 4, PROG_PRIORITY)", "priority@+0x18"),
    ("hs_put(cmd, 0x20, 8, PROG_COOKIE)", "cookie@+0x20"),
    ("hs_put(cmd, 0x28, 4, pd.nio)", "count@+0x28"),
    ("cmd + 0x60", "io elements at +0x60"),
    ("hs_put(r, 0x04, 4, pd.io[i].id)", "io id@+0x04"),
    ("hs_put(r, 0x18, 8, io_iova[i])", "io iova@+0x18"),
    ("hs_put(r, 0x20, 8, pd.io[i].size)", "io size@+0x20"),
]:
    ok &= check(f"rung6 {what}", lit in src, lit)

# 11. policy bounds vs kernel module-param defaults (ane_h18_main.c
#     `static unsigned int X = N`) and Postoffice status-mask usage.
#     The carve values are the payload's static-RAM budgets — they may
#     be tighter than the kernel's refuse limits but never looser.
for rn, kparam in [
    ("RTK_BOOT_WAIT_MS", "boot_wait_ms"),
    ("HS_WAIT_MS", "hs_wait_ms"),
    ("HS_CFG_SIZE", "hs_cfg_size"),
]:
    m = re.search(rf"static unsigned int {kparam} = (0x[0-9a-fA-F]+|\d+)", main_c)
    want = int(m.group(1), 0) if m else None
    ok &= check(f"param {rn} == {kparam} default",
                regv.get(rn) is not None and want is not None and regv[rn] == want,
                f"{regv.get(rn)} vs {want}")

ok &= check("POFFICE_ST_RX_MASK is 0xf", regv.get("POFFICE_ST_RX_MASK") == 0xf)
ok &= check("POFFICE_ST_TX is bits 11:8",
            regv.get("POFFICE_ST_TX_SHIFT") == 8 and regv.get("POFFICE_ST_TX_MASK") == 0xf00)
# the kernel's own reads use these masks on the PO_STATUS word
ok &= check("kernel reads RX occupancy with & 0xf",
            re.search(r"\b(?:st|status) & 0xf\b", main_c) is not None)
ok &= check("kernel reads TX free slots with & 0xf00",
            "& 0xf00" in main_c)

for rn, an in [("HS_HEAP_CARVE", "ANE_H18_HS_HEAP_MAX"),
               ("HS_MAL_CARVE", "ANE_H18_MAL_MAX_BYTES")]:
    got, lim = regv.get(rn), h18v.get(an)
    ok &= check(f"budget {rn} <= {an}",
                got is not None and lim is not None and 0 < got <= lim,
                f"{got} vs limit {lim}")

# the payload's post-READY servicing window must cover the kernel's
# between-pass settle granularity (ane_h18_prog_settle is called at 20ms)
ok &= check("HS_SETTLE_MS >= kernel prog_settle 20",
            regv.get("HS_SETTLE_MS") is not None and regv["HS_SETTLE_MS"] >= 20)

# 12. image built
elf = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("ane-t8152-payload.elf")
ok &= check("elf exists", elf.exists() and elf.stat().st_size > 0)

sys.exit(0 if ok else 1)
