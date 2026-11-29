#!/usr/bin/env python3
"""Self-test for ane/h17/table_discovery_verdict.py.

judge() on a golden discovery log whose TABLE_PREPARE digest is
computed with the same chanreg_model the judge uses -> PASS, then
every refusal: verdict FAIL, wrong reservation, prep alias/sha
drift, backing geometry/overlap/alias-space rules, copy extent,
channel count/format, missing stop, marker order. Host-run.
"""
import hashlib
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cm = load("chanreg_model", REPO / "ane/h17/chanreg_model.py")
tv = load("table_discovery_verdict",
          REPO / "ane/h17/table_discovery_verdict.py")

DM, IPC, HEAP = cm.DM_IOVA, cm.IPC_IOVA, cm.HEAP_IOVA
PAGE = cm.PAGE
# backing DMA sources: page-aligned, inside the VM window, clear of
# the four reserved alias ranges and of each other
SRC = {"dm": cm.VM_BASE + 0x2000000,
       "ipc": cm.VM_BASE + 0x2040000,
       "heap": cm.VM_BASE + 0x2100000}


def descriptor_sha():
    blob, _ = cm.build_descriptor(
        cm.BootInputs(8, 0xC440, 0xF00000),
        cm.Region("firmware", cm.VM_BASE, cm.FW_BYTES, cm.FW_BYTES,
                  True, True),
        cm.Region("ipc", IPC, 0xC441, cm.round_page(0xC441),
                  True, True),
        cm.Region("dm", DM, cm.DM_BYTES, cm.DM_BYTES, True, True),
        cm.Region("heap", HEAP, 0xF00000, 0xF00000, True, True))
    return hashlib.sha256(blob).hexdigest()


COPY_SHA = "ab" * 32
COPY_ADDR = IPC + 0x2000


def golden():
    lines = [
        f"H17 ALIAS_RESERVATION start={DM:#x} bytes=0xf50000 "
        "type=IOMMU_RESV_RESERVED",
        f"H17 TABLE_BACKING index=0 dma={SRC['dm']:#x} alias={DM:#x} "
        f"mapped={cm.DM_BYTES:#x}",
        f"H17 TABLE_BACKING index=1 dma={SRC['ipc']:#x} "
        f"alias={IPC:#x} mapped={cm.IPC_MAPPED:#x}",
        f"H17 TABLE_BACKING index=2 dma={SRC['heap']:#x} "
        f"alias={HEAP:#x} mapped=0xf00000",
        f"H17 TABLE_PREPARE dm={DM:#x} ipc={IPC:#x} "
        f"ipc_bytes=0xc441 heap={HEAP:#x} descriptor_bytes=0x180 "
        f"sha256={descriptor_sha()}",
        f"H17 TABLE_COPY address={COPY_ADDR:#x} bytes=0x800 count=8 "
        f"sha256={COPY_SHA}",
    ]
    for i in range(8):
        lines.append(f"H17 CHANNEL index={i} name_hex={'aa' * 32} "
                     "type=0x00000001 source=0x00000000 "
                     "slots=0x00000010 buffer=0x000100003cc00000")
    lines += [
        "H17 TABLE_STOP before SCRATCH3 registration; buffers "
        "retained; no doorbell, IRQ ack or task",
        "ane_h16 RESULT stage=3 soc=t8140 verdict=PASS "
        "reason=boot-table-discovery",
    ]
    return "\n".join(lines)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    r = tv.judge(golden())
    check("pass", r["rung"] == "PASS")
    check("reason", r["reason"] ==
          "owned-ipc-table-copied-registration-skipped")
    check("table addr", r["table_address"] == hex(COPY_ADDR))
    check("sha", r["table_sha256"] == COPY_SHA)
    check("desc sha", r["descriptor_sha256"] == descriptor_sha())

    def fails_with(name, text, needle):
        r = tv.judge(text)
        if r["rung"] == "FAIL" and needle in r["reason"]:
            return
        print(f"{name}: {r}", file=sys.stderr)
        fails.append(name)

    g = golden()
    fails_with("verdict fail", g.replace("verdict=PASS",
                                         "verdict=FAIL"),
               "failure/refusal")
    fails_with("no markers", "x", "expected exactly one line")
    fails_with("bad reservation", g.replace(
        f"start={DM:#x}", "start=0x10000400000"), "reservation")
    fails_with("prep alias", g.replace(
        f"ipc={IPC:#x}", "ipc=0x10000400000"), "reserved firmware")
    fails_with("prep sha", g.replace(descriptor_sha(), "cd" * 32),
               "descriptor digest")
    fails_with("backing order", g.replace(
        f"H17 TABLE_BACKING index=1 dma={SRC['ipc']:#x}",
        "H17 TABLE_BACKING index=1 dma=0x111"), "geometry")
    fails_with("backing overlap", g.replace(
        f"dma={SRC['ipc']:#x}", f"dma={SRC['dm'] + 0x20000:#x}"),
        "overlap")
    fails_with("backing in alias", g.replace(
        f"dma={SRC['dm']:#x}", f"dma={cm.VM_BASE + 0x40000:#x}"),
        "alias space")
    fails_with("backing unaligned", g.replace(
        f"dma={SRC['dm']:#x}", f"dma={SRC['dm'] + 0x800:#x}"),
        "geometry")
    fails_with("copy extent", g.replace(
        f"address={COPY_ADDR:#x}", f"address={IPC + 0xC000:#x}"),
        "IPC extent")
    fails_with("channel count", "\n".join(
        l for l in g.splitlines()
        if "H17 CHANNEL index=7 " not in l), "eight channel")
    fails_with("channel fmt", g.replace(
        "slots=0x00000010", "slots=0x10"), "channel observation")
    fails_with("no stop", g.replace(
        "H17 TABLE_STOP before SCRATCH3 registration; buffers "
        "retained; no doorbell, IRQ ack or task",
        "H17 TABLE_STOP x"), "malformed line")
    # out of order: move RESULT before the channels
    lines = g.splitlines()
    result = lines.pop()
    lines.insert(6, result)
    fails_with("order", "\n".join(lines), "protocol order")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
