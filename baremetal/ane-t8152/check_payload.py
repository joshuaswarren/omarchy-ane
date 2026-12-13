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
   the payload sources (payload.c and its extracted headers)
   for mmio_w32 and po_store16 uses and asserts each first
   argument names a PSD, UART, DART, ASC or POFFICE target.
3. The image links and is nonempty.
"""
import re, sys, pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]

def check(name, ok, detail=""):
    print(("PASS" if ok else "FAIL"), name, detail)
    return ok

ok = True
here = pathlib.Path(__file__).parent
src = here.joinpath("payload.c").read_text()
# extracted headers hold write sites too (mal_step.h rings the MBI doorbell)
for hdr in sorted(here.glob("*.h")):
    if hdr.name != "regs.h":
        src += "\n" + hdr.read_text()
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
# rung 6: the pinned matvec on the IO ring is wired — the proven
# manifest's IOVAs, the shipped command ids, and the device-proven
# ANEP blob (sha256 must match the pack that ran on the M6).
ok &= check("rung6 csne ids", "CSNE_LOAD_PROGRAM" in regs and "CSNE_PROCEDURE_CALL" in regs and
            "CSNE_CREATE_PROCESS" in regs and "CSNE_TERMINATE_PROCESS" in regs and
            "CSNE_DESTROY_PROGRAM" in regs)
ok &= check("rung6 macOS cmd order", "CSNE_PRINT_ENABLE" in src and "CSNE_START" in src and
            "CSNE_CONFIG_GET" in src and "CSNE_RESOURCE_INFO_GET" in src)
ok &= check("rung6 prog iovas", "0x30000000" in regs and "0x30008000" in regs and "0x30010000" in regs)
ok &= check("rung6 pinned digest", "0xd3a0124512a70025" in regs)
ok &= check("rung6 cmd block in pool", "HS_CMD_OFF" in src and "hs_pool_mem + HS_CMD_OFF" in src)
ok &= check("rung6 t2h drain", "IO_T2H" in src and "t2h_drain" in src and "PROG_COOKIE" in src)
ok &= check("rung6 fnv digest", "0xcbf29ce484222325" in src and "0x100000001b3" in src)
ok &= check("rung6 deadline-bounded wait", "PG_CMD_WAIT_MS" in src and "cntpct() > deadline" in src)

# the embedded program is byte-identical to the device-proven pack
import hashlib
anep = pathlib.Path(__file__).parent / "matvec-h18g.anep"
ok &= check("rung6 anep blob present", anep.exists())
if anep.exists():
    sha = hashlib.sha256(anep.read_bytes()).hexdigest()
    ok &= check("rung6 anep is the proven pack",
                sha == "32e86745d8ab452939efa72f47aaaeeda18a158b4aa49bb9022c6c651c0971cb", sha[:16])
elf_m = pathlib.Path(__file__).parent / "ane-t8152-payload.map"
if elf_m.exists():
    maptxt = elf_m.read_text()
    ok &= check("rung6 anep linked", "prog_anep_start" in maptxt and "prog_anep_end" in maptxt)

# 2. every write site touches a PSD, UART, DART, ASC, POFFICE or MBI word only
writes = [w for w in re.findall(r"mmio_w32\(([^,]+),", src) if w.strip() != "uint64_t pa"]
writes += [w for w in re.findall(r"mmio_w128\(([^,]+),", src) if w.strip() != "uint64_t pa"]
writes += [w for w in re.findall(r"po_store16\(([^,]+),", src) if w.strip() != "uint64_t pa"]
ok &= check("mmio writes exist", len(writes) > 0, str(len(writes)))
for w in writes:
    lw = w.lower()
    ok &= check("write site is PSD/UART/DART/ASC/PO/MBI",
                any(t in lw for t in ("psd", "uart", "dart", "asc", "poffice", "mbi")), w)

# 3. image built
elf = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("ane-t8152-payload.elf")
ok &= check("elf exists", elf.exists() and elf.stat().st_size > 0)

sys.exit(0 if ok else 1)
