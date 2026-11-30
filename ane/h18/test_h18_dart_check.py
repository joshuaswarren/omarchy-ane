#!/usr/bin/env python3
"""Self-test for ane/h18/h18-dart-check.py — synthetic ADT + DTB.

Builds a private ADT blob (arm-io -> dart-ane + ane, with reg records,
four dart-tunables-instance-N record sets, mapper phandles and an
iommu-parent) and a matching device tree compiled by the local dtc.
The checker must pass the good pair and refuse three mutants.
Host-run; needs dtc on PATH.
"""
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / "ane/h18/h18-dart-check.py"

TRANSLATION = 0x200000000
BASES = [0x236000000 + i * 0x4000 for i in range(4)]
SIZES = [0x4000 + i * 0x10 for i in range(4)]
IRQ = 42
TUN = [[(i * 0x100 + j, 4, 0x1000 + i * 0x10 + j, 0x900 + j) for j in range(2)]
       for i in range(4)]
STREAMS = (0, 1)
PH_MAPPER = (100, 101)


def prop(name, data):
    return (name.encode().ljust(32, b"\0")[:32]
            + struct.pack("<I", len(data))
            + data + b"\0" * (-len(data) % 4))


def node(name, props, kids=()):
    props = [("name", name.encode() + b"\0")] + list(props)
    out = struct.pack("<II", len(props), len(kids))
    for n, d in props:
        out += prop(n, d)
    for k in kids:
        out += k
    return out


def adt_blob(drop_tun=None, drop_dart=False):
    reg = b"".join(struct.pack("<QQ", b, s) for b, s in zip(BASES, SIZES))
    props = [("reg", reg), ("interrupts", struct.pack("<I", IRQ))]
    for i in range(4):
        if i == drop_tun:
            continue
        props.append(("dart-tunables-instance-%d" % i,
                      b"".join(struct.pack("<IIQQ", *r) for r in TUN[i])))
    mappers = [node("mapper%d" % i, [
        ("AAPL,phandle", struct.pack("<I", PH_MAPPER[i])),
        ("reg", struct.pack("<I", STREAMS[i]))]) for i in range(2)]
    kids = [] if drop_dart else [node("dart-ane", props, mappers)]
    kids.append(node("ane", [
        ("iommu-parent", struct.pack("<Q", PH_MAPPER[0] | PH_MAPPER[1] << 32))]))
    return node("arm-io", [], [node("arm-io", [], kids)])


def dts(tweak=None):
    nodes = []
    for i in range(4):
        addr = BASES[i] + TRANSLATION
        want = [x for r in TUN[i] for x in (r[0], r[2], r[3])]
        tun_cells = " ".join("0x%x" % x for x in want)
        if tweak == "tunables" and i == 0:
            tun_cells = "0xdead"
        irq = IRQ + 1 if tweak == "irq" and i == 1 else IRQ
        nodes.append(
            "\t\tiommu@%x {\n"
            "\t\t\treg = <0x%x 0x%x 0x0 0x%x>;\n"
            "\t\t\tinterrupts = <0x0 0x%x>;\n"
            "\t\t\tapple,tunable = <%s>;\n"
            "\t\t\tphandle = <0x%x>;\n"
            "\t\t};"
            % (addr, addr >> 32, addr & 0xffffffff, SIZES[i],
               irq, tun_cells, 0x64 + i))
    iommus = " ".join("0x%x 0x%x 0x%x 0x%x" % (0x64 + i, STREAMS[0],
                                              0x64 + i, STREAMS[1])
                      for i in range(4))
    nodes.append("\t\tane@419600000 {\n\t\t\tiommus = <%s>;\n\t\t};" % iommus)
    return "/dts-v1/;\n/ {\n\tsoc {\n%s\n\t};\n};\n" % "\n".join(nodes)


def build(tmp, tweak=None, drop_tun=None, drop_dart=False):
    root = Path(tmp)
    (root / "ADT.bin").write_bytes(adt_blob(drop_tun, drop_dart))
    (root / "test.dts").write_text(dts(tweak))
    subprocess.run(["dtc", "-I", "dts", "-O", "dtb",
                    "-o", str(root / "test.dtb"), str(root / "test.dts")],
                   check=True, capture_output=True)
    return root / "ADT.bin", root / "test.dtb"


def run(adt, dtb):
    return subprocess.run([sys.executable, str(CHECK), str(adt), str(dtb)],
                          capture_output=True, text=True)


def main():
    if not shutil.which("dtc"):
        print("skip: no dtc on PATH")
        return 0
    fails = []

    with tempfile.TemporaryDirectory() as tmp:
        adt, dtb = build(tmp)
        r = run(adt, dtb)
        if r.returncode != 0 or "FAIL" in r.stdout:
            fails.append("good pair refused: %s%s" % (r.stdout, r.stderr))

    for name, kw in [
        ("tunables-mutated", {"tweak": "tunables"}),
        ("irq-mutated", {"tweak": "irq"}),
        ("missing-tunables-record", {"drop_tun": 2}),
        ("missing-dart-node", {"drop_dart": True}),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            adt, dtb = build(tmp, **kw)
            r = run(adt, dtb)
            if r.returncode == 0:
                fails.append("%s accepted: %s" % (name, r.stdout))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
