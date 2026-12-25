"""h18-dart-check: malformed ADT/DTB properties refuse by name, never traceback.

The cross-check guards absent NODES (no /arm-io/dart-ane -> named exit) but used to
crash raw on absent or truncated PROPERTIES: a garbage dump hit parse() unguarded,
missing dart reg/interrupts or a truncated dart-tunables record hit KeyError/struct.error
inside adt_view(), a dart child without a 4-byte AAPL,phandle hit KeyError, an
iommu-parent phandle outside the children hit KeyError, and DTB nodes without an
interrupts or phandle property hit TypeError in the check loop. All now refuse or say
FAIL with the property named. The ADT side is driven through a minimal builder that
emits the parse() layout; the DTB side through a dtc shim on PATH, so no hardware and
no real device-tree compiler is involved.
"""
import os
import struct
import subprocess
import sys
from pathlib import Path

TOOL = str(Path(__file__).resolve().parents[1] / "ane" / "h18" / "h18-dart-check.py")

ADT_ADDR = 0x23B700000
ADT_SIZE = 0x1000
IRQ = 7
TUN = (0x10, 0xDEADBEEF, 0xFEEDFACE)          # (offset, mask, value) of one record
PHANDLE_MAPPER0 = 0x0
PHANDLE_MAPPER11 = 0xB
PHANDLE_INST = (0x100, 0x101, 0x102, 0x103)   # DTB-side instance phandles


def prop(name, data):
    return name.encode().ljust(32, b"\0")[:32] + struct.pack("<I", len(data)) + data + \
        b"\0" * ((4 - len(data) % 4) % 4)


def node(name, props, kids=()):
    body = prop("name", name.encode() + b"\0")
    for key, val in props.items():
        body += prop(key, val)
    # the header's second word is the child COUNT parse() reads — packing a
    # blob with 1 drops every child past the first
    return struct.pack("<II", len(props) + 1, len(kids)) + body + b"".join(kids)


def tunables(records=1, truncate=False):
    b = b"".join(struct.pack("<IIQQ", TUN[0], 8, TUN[1], TUN[2]) for _ in range(records))
    return b[:-3] if truncate else b


def adt(*, interrupts=True, tun_truncate=False, child_phandle=True, ip_halves=(PHANDLE_MAPPER0, PHANDLE_MAPPER11),
        reg_empty=False, tun_empty=False, child_reg_short=False, reg_records=4):
    reg = b"" if reg_empty else \
        b"".join(struct.pack("<QQ", ADT_ADDR + i * ADT_SIZE, ADT_SIZE) for i in range(reg_records))
    dart_props = {"reg": reg}
    if interrupts:
        dart_props["interrupts"] = struct.pack("<I", IRQ)
    for i in range(4):
        dart_props[f"dart-tunables-instance-{i}"] = (
            b"" if tun_empty and i == 1 else tunables(truncate=tun_truncate and i == 2))
    kids = []
    if child_phandle:
        kids.append(node("mapper-ane", {"reg": b"\x01\x02" if child_reg_short else struct.pack("<I", PHANDLE_MAPPER0),
                                        "AAPL,phandle": struct.pack("<I", PHANDLE_MAPPER0)}))
    else:
        kids.append(node("mapper-ane", {"reg": struct.pack("<I", PHANDLE_MAPPER0)}))
    kids.append(node("mapper-ane-mpm", {"reg": struct.pack("<I", PHANDLE_MAPPER11),
                                        "AAPL,phandle": struct.pack("<I", PHANDLE_MAPPER11)}))
    dart = node("dart-ane", dart_props, kids)
    ane = node("ane", {"iommu-parent": struct.pack("<Q", ip_halves[0] | ip_halves[1] << 32)})
    arm_io = node("arm-io", {}, [dart, ane])
    return node("device-tree", {}, [arm_io])


def iommu_body(i, *, with_phandle=True, with_interrupts=True):
    addr = ADT_ADDR + i * ADT_SIZE + 0x200000000
    lines = [f"\t\t\treg = <{addr >> 32:#x} {addr & 0xFFFFFFFF:#x} 0x0 {ADT_SIZE:#x}>;"]
    if with_interrupts:
        lines.append(f"\t\t\tinterrupts = <0x0 {IRQ:#x}>;")
    lines.append(f"\t\t\tapple,tunable = <{TUN[0]:#x} {TUN[1]:#x} {TUN[2]:#x}>;")
    if with_phandle:
        lines.append(f"\t\t\tphandle = <{PHANDLE_INST[i]:#x}>;")
    return "\n".join(lines)


def dts(*, drop_phandle_on=None, drop_interrupts_on=None):
    parts = ["/dts-v1/;\n/ {\n"]
    for i in range(4):
        addr = ADT_ADDR + i * ADT_SIZE + 0x200000000
        body = iommu_body(i, with_phandle=drop_phandle_on != i,
                          with_interrupts=drop_interrupts_on != i)
        parts.append("\t\tiommu@" + f"{addr:x}" + " {\n" + body + "\n\t\t};\n")
    iom = " ".join(f"{ph:#x} 0x0" for ph in PHANDLE_INST)
    parts.append("\t\tane@419600000 {\n\t\t\tiommus = <" + iom + ">;\n\t\t};\n")
    parts.append("};\n")
    return "".join(parts)


def run(adt_bytes, dts_text):
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        adt = Path(td) / "adt.bin"
        dtb = Path(td) / "x.dtb"
        shim = Path(td) / "shim"
        shim.mkdir()
        dtb.write_text(dts_text)  # the shim ignores the argument and prints the DTS
        (shim / "dtc").write_text(f"#!/bin/sh\ncat '{dtb}'\n")
        (shim / "dtc").chmod(0o755)
        adt.write_bytes(adt_bytes)
        env = dict(os.environ, PATH=f"{shim}:{os.environ['PATH']}")
        return subprocess.run([sys.executable, TOOL, str(adt), str(dtb)], check=False,
                              capture_output=True, text=True, env=env, timeout=60)


def test_a_garbage_dump_refuses_by_name():
    r = run(b"GARBAGE NOT AN ADT", dts())
    assert r.returncode != 0 and "not an ADT dump" in r.stderr and "Traceback" not in r.stderr


def test_dart_without_interrupts_refuses_by_name():
    r = run(adt(interrupts=False), dts())
    assert r.returncode != 0 and "interrupts" in r.stderr and "Traceback" not in r.stderr


def test_a_truncated_tunable_record_refuses_by_name():
    r = run(adt(tun_truncate=True), dts())
    assert r.returncode != 0 and "not 24-byte records" in r.stderr and "Traceback" not in r.stderr


def test_a_child_without_phandle_refuses_by_name():
    r = run(adt(child_phandle=False), dts())
    assert r.returncode != 0 and "AAPL,phandle" in r.stderr and "Traceback" not in r.stderr


def test_a_foreign_iommu_parent_phandle_refuses_by_name():
    r = run(adt(ip_halves=(0x999, 0x998)), dts())
    assert r.returncode != 0 and "not a dart-ane child" in r.stderr and "Traceback" not in r.stderr


def test_a_dtb_node_without_phandle_fails_the_line_not_the_run():
    r = run(adt(), dts(drop_phandle_on=1))
    assert r.returncode == 1 and "no phandle" in r.stdout and "Traceback" not in r.stdout
    assert r.stdout.count("FAIL") >= 1 and "interrupt 7" in r.stdout  # the other checks still ran


def test_a_dtb_node_without_interrupts_fails_the_line_not_the_run():
    r = run(adt(), dts(drop_interrupts_on=2))
    assert r.returncode == 1 and "no interrupts property" in r.stdout and "Traceback" not in r.stdout


def test_an_empty_dart_reg_refuses_by_name():
    # 0 % 16 == 0 passed the records check: reg = [] and main() died IndexError
    r = run(adt(reg_empty=True), dts())
    assert r.returncode != 0 and "16-byte records" in r.stderr and "Traceback" not in r.stderr


def test_a_short_dart_reg_refuses_by_name():
    # Two records (32 bytes) is a nonzero multiple of 16 but instances 2-3
    # index past it -> the run needs all four dart-ane reg windows.
    r = run(adt(reg_records=2), dts())
    assert r.returncode != 0 and "reg" in (r.stderr + r.stdout)


def test_an_empty_tunables_blob_refuses_by_name():
    # 0 % 24 == 0 passed the records check and an empty tunable list could
    # compare ok against an empty apple,tunable
    r = run(adt(tun_empty=True), dts())
    assert r.returncode != 0 and "24-byte records" in r.stderr and "Traceback" not in r.stderr


def test_a_child_reg_shorter_than_a_cell_refuses_by_name():
    # a 2-byte reg plus a valid phandle passed the phandle guard, then
    # struct.unpack_from raised struct.error — the class this PR removes
    r = run(adt(child_reg_short=True), dts())
    assert r.returncode != 0 and "shorter than one address cell" in r.stderr and "Traceback" not in r.stderr


def test_a_wellformed_pair_passes():
    r = run(adt(), dts())
    assert r.returncode == 0 and r.stdout.count("ok   ") == 17, r.stdout
    assert "ane iommus: instance 0 has streams [0]" in r.stdout
    assert "the same streams on every instance" in r.stdout
