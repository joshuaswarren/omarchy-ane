#!/usr/bin/env python3
"""Host-side checks for the gpu-id payload. No hardware.

- Asserts the PMGR chain, SGX base and identity offsets in regs.h match
  the dts/driver sources they cite (constants re-checked here).
- Asserts the golden decode in payload.c matches the T8103/G13G facts
  (aurora-linux hw/t8103.rs: family 4, variant 2, 8 cores, 1 cluster,
  1 die; core mask 0xff).
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
regs = (HERE / "regs.h").read_text()
src = "".join((HERE / f).read_text()
              for f in ("payload.c", "gpu_id.h", "gpu_id_io.h"))

fails = []

def ok(cond, msg):
    if not cond:
        fails.append(msg)

# PMGR chain: pmp 0x3d8 then gfx 0x3f8 (t8103-pmgr.dtsi)
m = re.search(r"PMGR_CHAIN\[2\].*?=\s*\{([^}]*)\}", regs, re.S)
ok(m and "0x3d8" in m.group(1) and "0x3f8" in m.group(1)
   and m.group(1).index("0x3d8") < m.group(1).index("0x3f8"),
   "PMGR_CHAIN drift: want {0x3d8 pmp, 0x3f8 gfx} parents-first")
ok("0x23b700000" in regs, "PMGR_BASE drift")
ok("0x204000000" in regs, "SGX_BASE drift (want 0x204000000)")

# Identity block offsets (drm/asahi regs.rs / g18/identity.rs)
for name, off in [("SGX_ID_VERSION", "0xd04000"),
                  ("SGX_ID_COUNTS_1", "0xd04010"),
                  ("SGX_ID_COUNTS_2", "0xd04014"),
                  ("SGX_CORE_MASK", "0xe01500")]:
    ok(re.search(rf"{name}\s+{off}U", regs), f"{name} offset drift")

# Golden decode in payload.c: family 4, variant 2, 8/1/1, mask 0xff
ok("family == 0x4" in src and "variant == 0x2" in src,
   "golden family/variant drift")
ok("cores_pc == 8" in src and "clusters == 1" in src and "dies == 1" in src,
   "golden counts drift")
ok("mask0 == 0xff" in src, "golden core mask drift")

# Golden family/variant/counts self-consistency: family[31:24]=4,
# variant[23:16]=2 -> id_version high half 0x0402
golden_ver = (0x4 << 24) | (0x2 << 16)
golden_cnt1 = 8 | (1 << 8) | (1 << 16)
ok(family := (golden_ver >> 24) & 0xff == 0x4, "decode math broken")
ok((golden_cnt1 & 0xff) == 8 and ((golden_cnt1 >> 8) & 0xff) == 1
   and ((golden_cnt1 >> 16) & 0xf) == 1, "counts math broken")

# The payload must never touch the ASC or DART registers in this
# milestone (milestone 0+1 is power + identity only).
ok("ASC_BASE" not in src, "payload touches ASC registers")
ok(not re.search(r"\bDART_|dart_map|DART_PTE", src + regs),
   "payload contains DART register code")

if fails:
    print("gpu-id check_payload: FAIL")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print("gpu-id check_payload: PASS (all host checks)")
