#!/usr/bin/env python3
"""Compile and validate the boot-capable transient ANE0 overlay, then render ane_h18_dt_boot_data.h.

Validation mirrors gen-diagnostic-overlay.py but for the boot profile: exactly one /soc-targeted
fragment carrying the PSD slot group, the ANE DART (with its seven tunables and the verified
AIC phandle 1) and the ANE0 node with both provider links; root opt-in ane-t8152-boot; no
external fixups (the retained Linux FDT has no __symbols__, so every reference must resolve
inside the overlay or to the verified raw AIC phandle).
"""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import subprocess
import tempfile
import sys

HERE = Path(__file__).resolve().parent
loader = SourceFileLoader("ane_dt", str(HERE.parent.parent / "packaging" / "omarchy-ane-dt"))
spec = spec_from_loader(loader.name, loader)
module = module_from_spec(spec)
loader.exec_module(module)

DTS = sys.argv[1] if len(sys.argv) > 1 else "t8152-j873-ane-boot.dts"
OUT = sys.argv[2] if len(sys.argv) > 2 else "ane_h18_dt_boot_data.h"

SOC = "/fragment@0/__overlay__"
NODE = SOC + "/ane@419600000"
DART = SOC + "/iommu@419800000"
PSD = SOC + "/power-controller@303a11e00"


def u32(tree, path, prop):
    import struct
    data = tree.nodes.get(path, {}).get(prop, b"")
    return struct.unpack(">I", data[:4])[0]


def cells(tree, path, prop):
    import struct
    data = tree.nodes.get(path, {}).get(prop, b"")
    return list(struct.unpack(f">{len(data) // 4}I", data))


def validate(blob):
    tree = module.Tree(blob)
    darts = [DART] + [SOC + "/iommu@4198%d0000" % i for i in (2, 4, 6)]
    expected = {"/", "/fragment@0", SOC, NODE, PSD,
                "/__local_fixups__",
                "/__local_fixups__/fragment@0",
                "/__local_fixups__/fragment@0/__overlay__",
                "/__local_fixups__/fragment@0/__overlay__/ane@419600000",
                "/__local_fixups__/fragment@0/__overlay__/iommu@419800000"}
    present = {d for d in darts if d in tree.nodes}
    if DART not in present:
        raise ValueError("instance 0 (iommu@419800000) is required; instances 1-3 are the optional dart variant")
    expected |= present | {"/__local_fixups__/fragment@0/__overlay__" + d[len(SOC):] for d in present}
    if set(tree.nodes) != expected:
        raise ValueError("boot overlay must add exactly PSD group, ANE DART and ANE0 under /soc (plus the overlay-local fixup records)")
    if "/__symbols__" in tree.nodes or b"__symbols__\x00" in blob:
        raise ValueError("the boot overlay must not export __symbols__: the live tree has none, so symbol export fails overlay admission")
    if tree.strings("/", "omarchy,opt-in") != ["ane-t8152-boot"]:
        raise ValueError("wrong boot opt-in")
    if tree.strings("/fragment@0", "target-path") != ["/soc"]:
        raise ValueError("boot overlay must target only /soc")
    psd_ph = u32(tree, PSD, "phandle")
    dart_ph = u32(tree, DART, "phandle")
    if not psd_ph or not dart_ph or psd_ph == dart_ph:
        raise ValueError("overlay-local provider phandles missing or colliding")
    if tree.strings(PSD, "compatible") != ["apple,t8152-psd-group"]:
        raise ValueError("wrong PSD group identity")
    if cells(tree, PSD, "apple,psd-states") != [1, 1]:
        raise ValueError("the PSD group must request state 1 on both slots")
    if u32(tree, PSD, "#power-domain-cells") != 0:
        raise ValueError("PSD group must be a zero-cell power domain")
    if tree.strings(DART, "compatible") != ["apple,t8152-dart"]:
        raise ValueError("wrong DART identity")
    if cells(tree, DART, "apple,tunable")[:3] != [0x20C, 0x80000121, 0x80000121] or len(cells(tree, DART, "apple,tunable")) != 21:
        raise ValueError("the DART must carry the seven reviewed instance-0 tunables")
    if u32(tree, DART, "apple,num-streams") != 16 or u32(tree, DART, "#iommu-cells") != 1:
        raise ValueError("wrong DART stream geometry")
    if "apple,static-topology" not in tree.nodes[DART]:
        raise ValueError("the DART must use the static topology")
    if cells(tree, DART, "interrupt-parent") != [1]:
        raise ValueError("the DART interrupt-parent must be the verified AIC phandle 1")
    if cells(tree, DART, "interrupts") != [0, 789, 4]:
        raise ValueError("the DART interrupt must be ADT 789, LEVEL_HIGH, three-cell encoded")
    if cells(tree, NODE, "interrupt-parent") != [1] or cells(tree, NODE, "interrupts") != [0, 789, 4]:
        raise ValueError("the ANE node must carry the shared ANE-block interrupt 789 LEVEL_HIGH for the finish-path IRQ")
    if cells(tree, DART, "power-domains") != [psd_ph]:
        raise ValueError("the DART must hang off the overlay PSD group")
    if tree.strings(NODE, "compatible") != ["apple,t8152-ane"] or tree.strings(NODE, "status") != ["okay"]:
        raise ValueError("unexpected ANE identity/status")
    if u32(tree, NODE, "apple,ane-type") != 784 or u32(tree, NODE, "msgbox-mailbox-num") != 12:
        raise ValueError("wrong ANE type or mailbox number")
    if cells(tree, NODE, "power-domains") != [psd_ph]:
        raise ValueError("the ane0 node must name the overlay PSD group")
    extra_phs = {u32(tree, d, "phandle") for d in present - {DART}}
    if None in extra_phs or len(extra_phs) != len(present) - 1 or extra_phs & {psd_ph, dart_ph}:
        raise ValueError("extra DART instance phandles missing or colliding")
    for d in present - {DART}:
        if tree.strings(d, "compatible") != ["apple,t8152-dart"]:
            raise ValueError("wrong extra DART identity at %s" % d)
        if "apple,tunable" not in tree.nodes[d]:
            raise ValueError("extra DART at %s carries no tunables" % d)
        if u32(tree, d, "apple,num-streams") != 16 or u32(tree, d, "#iommu-cells") != 1:
            raise ValueError("wrong extra DART stream geometry at %s" % d)
        if "apple,static-topology" not in tree.nodes[d]:
            raise ValueError("extra DART at %s must use the static topology" % d)
        if cells(tree, d, "interrupt-parent") != [1] or cells(tree, d, "interrupts") != [0, 789, 4]:
            raise ValueError("extra DART at %s must share ADT interrupt 789 LEVEL_HIGH" % d)
        if cells(tree, d, "power-domains") != [psd_ph]:
            raise ValueError("extra DART at %s must hang off the overlay PSD group" % d)
    iommus = cells(tree, NODE, "iommus")
    streams = {d: set() for d in present}
    ph_map = {dart_ph: DART, **{u32(tree, d, "phandle"): d for d in present - {DART}}}
    if len(iommus) % 2:
        raise ValueError("the iommus cells are not (phandle, stream) pairs")
    for ph, sid in zip(iommus[::2], iommus[1::2]):
        if ph not in ph_map:
            raise ValueError("iommus names a provider outside the overlay darts")
        if sid not in (0, 11):
            raise ValueError("iommus stream must be 0 (mapper-ane) or 11 (mapper-ane-mpm)")
        streams[ph_map[ph]].add(sid)
    for d in present:
        if 0 not in streams[d]:
            raise ValueError("every overlay DART instance must be armed at stream 0")
    for marker in (b"__fixups__",):
        if marker in blob:
            raise ValueError("external fixups present: every reference must resolve inside the overlay")
    return tree


def compile_blob():
    with tempfile.TemporaryDirectory(prefix="h18-boot-") as tmp:
        # Plain dtc (no -@) emits fragment@0 plus the __local_fixups__ records and no __symbols__:
        # exactly what the symbol-less live tree accepts. Byte-identical to the earlier
        # compile/decompile/strip/recompile result (2d88fbf2...), so the extra passes are gone.
        output = Path(tmp) / "boot.dtbo"
        subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(output), str(HERE / DTS)], check=True)
        blob = output.read_bytes()
    validate(blob)
    return blob


def render():
    blob = compile_blob()
    lines = ["/* SPDX-License-Identifier: GPL-2.0-only OR MIT */",
             "/* Generated from the reviewed boot-capable DTS by gen-boot-overlay.py (sibling of gen-diagnostic-overlay.py). */",
             "static const u8 ane_h18_dt_boot_blob[] __attribute__((aligned(8))) = {"]
    lines.extend("\t" + ", ".join(f"0x{x:02x}" for x in blob[i:i + 12]) + "," for i in range(0, len(blob), 12))
    return "\n".join(lines + ["};", ""])


if __name__ == "__main__":
    (HERE / OUT).write_text(render())
    print("boot overlay blob written")
