#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ANE memory budget probe: what the workspace on this Mac can hold.

R100: the max model size that fits the ANE workspace per Mac. Run on the Mac
itself (as any user with access to /dev/accel; no root):

    python3 tools/ane_memory_budget.py --label m1max-16inch \
        --bo-probe tools/ane-bo-probe --sizes 4000,4095,4096

The label names the receipt (ane-budget-<label>.json). Use the machine
model, never a hostname: the receipt goes into a public repo.

It reads, in order of authority:

1. The live device tree: the ``ane`` node (compatible, reg, iommus) and the
   DART it points at (its page size and the count of its MMIO reg windows),
   plus any ``reserved-memory`` children the firmware carved for the ANE.
   The carve sizes are the hardware workspace declaration.
2. The driver: which accel device bound, the bound driver module and its
   version, so the generation (h13/h14/h18) that produced the numbers is on
   the record.
3. The empirical ladder: ``--bo-probe`` runs ``tools/ane-bo-probe`` with
   ``--sizes`` (BO_INIT/BO_FREE only, no firmware command) and keeps its
   command, exit code and every output line, so each size's ok or fail is
   in the receipt. ``ane-selfcheck`` also runs when it is built next to the
   checkout.

The JSON keeps every byte value it read, never a derived guess, so the
receipt can be re-summed when a later generation's DART proves wider.
"""

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

DT = Path("/proc/device-tree")
SYS = Path("/sys")


def read_bytes(path: Path, limit: int = 4096) -> bytes | None:
    try:
        return path.read_bytes()[:limit]
    except OSError:
        return None


def u32s(raw: bytes | None) -> list[int]:
    return [int.from_bytes(raw[i:i + 4], "big") for i in range(0, len(raw) - 3, 4)] if raw else []


def prop(node: Path, name: str) -> bytes | None:
    return read_bytes(node / name)


def phandles(node: Path, name: str) -> list[int]:
    return u32s(prop(node, name))


def node_by_phandle(value: int) -> Path | None:
    if not DT.exists():
        return None
    want = value.to_bytes(4, "big")
    for candidate in sorted(DT.rglob("phandle")):
        raw = read_bytes(candidate)
        if raw == want:
            return candidate.parent
    return None


def reg_cells(node: Path, address_cells: int, size_cells: int) -> list[dict]:
    raw = prop(node, "reg")
    if not raw:
        return []
    step = (address_cells + size_cells) * 4
    out = []
    for i in range(0, len(raw), step):
        chunk = raw[i:i + step]
        if len(chunk) < step:
            break
        base = int.from_bytes(chunk[:address_cells * 4], "big")
        size = int.from_bytes(chunk[address_cells * 4:], "big")
        out.append({"base": base, "size": size})
    return out


def cells_of(parent: Path) -> tuple[int, int]:
    ac = u32s(prop(parent, "#address-cells")) or [2]
    sc = u32s(prop(parent, "#size-cells")) or [1]
    return ac[0], sc[0]


def find_ane_node() -> tuple[Path | None, dict]:
    if not DT.exists():
        return None, {}
    soc = DT / "soc"
    nodes = sorted(soc.glob("ane*")) if soc.exists() else []
    if not nodes:
        return None, {}
    node = nodes[0]
    info = {
        "node": str(node.relative_to(DT)),
        "compatible": (prop(node, "compatible") or b"").decode("utf-8", "replace").split("\x00")[0],
        "status": (prop(node, "status") or b"").decode().strip("\x00"),
    }
    return node, info


def dart_facts(ane_node: Path) -> dict:
    facts = {}
    for ph in phandles(ane_node, "iommus"):
        dart = node_by_phandle(ph)
        if not dart:
            continue
        ac, sc = cells_of(dart.parent)
        regs = reg_cells(dart, ac, sc)
        compatible = (prop(dart, "compatible") or b"").decode("utf-8", "replace").split("\x00")[0]
        entry = {"node": str(dart.relative_to(DT)), "compatible": compatible, "reg_windows": len(regs)}
        # The reg windows are MMIO register blocks, not the address space; the
        # page size and the driver's iova bits are what bound a model's buffers.
        page = u32s(prop(dart, "page-size"))
        if page:
            entry["page_size"] = page[0]
        facts[entry["node"]] = entry
    return facts


def reserved_carves(ane_node: Path) -> list[dict]:
    out = []
    for ph in phandles(ane_node, "memory-region"):
        carve = node_by_phandle(ph)
        if not carve:
            continue
        ac, sc = cells_of(carve.parent)
        for r in reg_cells(carve, ac, sc):
            out.append({"node": str(carve.relative_to(DT)), "base": r["base"], "size": r["size"]})
    return out


def driver_facts() -> dict:
    facts = {"machine": platform.machine(), "kernel": platform.release()}
    accel = sorted(SYS.glob("class/accel/accel*"))
    facts["accel_devices"] = [a.name for a in accel]
    for a in accel:
        dev = a / "device"
        if (dev / "uevent").exists():
            uevent = (dev / "uevent").read_text(errors="replace")
            facts["driver"] = next((l.split("=", 1)[1] for l in uevent.splitlines() if l.startswith("DRIVER=")), "")
        mod = Path("/sys/module") / (facts.get("driver") or "none")
        if (mod / "version").exists():
            facts["module_version"] = (mod / "version").read_text().strip()
    return facts


def mem_available_kb() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return -1


def _lines(x) -> list[str]:
    # TimeoutExpired hands back whatever was captured before the kill: str under
    # text=True, bytes on older Pythons, None when nothing was captured
    if isinstance(x, bytes):
        x = x.decode("utf-8", "replace")
    return (x or "").splitlines()


def bo_ladder(probe: str, sizes: str, driver: str | None, timeout: int = 600) -> dict:
    cmd = [probe, "--sizes", sizes]
    env = dict(os.environ, ANE_BO_PROBE_SYSFS=f"/sys/module/{driver or 'none'}/parameters")
    before = mem_available_kb()
    recorded_cmd = [Path(probe).name, "--sizes", sizes]
    entry = {"command": recorded_cmd, "sysfs": env["ANE_BO_PROBE_SYSFS"], "mem_available_kb_before": before}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as e:
        # a hung probe is a probe result, not a reason to throw away the receipt:
        # the device-tree and driver facts gathered before the ladder stay on the record
        entry.update({"timeout": True, "timed_out_after_s": timeout,
                      "stdout": _lines(e.stdout), "stderr": _lines(e.stderr)})
        return entry
    entry.update({"returncode": r.returncode, "stdout": r.stdout.splitlines(), "stderr": r.stderr.splitlines()})
    return entry


def selfcheck(timeout: int = 120) -> dict:
    here = Path(__file__).resolve().parent.parent
    for tool in (here / "tools/ane-selfcheck", here / "ane/tools/ane-selfcheck"):
        if tool.exists():
            try:
                r = subprocess.run([str(tool)], capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as e:
                return {"tool": str(tool.relative_to(here)), "timeout": True,
                        "timed_out_after_s": timeout,
                        "tail": "\n".join(_lines(e.stdout) + _lines(e.stderr))[-400:]}
            return {"tool": str(tool.relative_to(here)), "returncode": r.returncode,
                    "tail": (r.stdout + r.stderr)[-400:]}
    return {"ran": False, "reason": "ane-selfcheck not built on this host"}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--label", required=True, help="machine model label for the receipt, never a hostname")
    p.add_argument("--out", help="receipt path (default ane-budget-<label>.json)")
    p.add_argument("--bo-probe", help="path to a built tools/ane-bo-probe; runs the BO ladder")
    p.add_argument("--sizes", default="4096,4095,4000,3600,3500,2048,1024",
                   help="BO ladder sizes in MiB for --bo-probe")
    a = p.parse_args()
    if a.bo_probe and not all(part.isdigit() for part in a.sizes.split(",")):
        # sizes goes verbatim into the probe argv and the recorded command:
        # "--sizes 4096" would hand the probe a second flag token as the value.
        p.error("--sizes must be a comma list of MiB integers, e.g. 4096,3500")
    ane, info = find_ane_node()
    driver = driver_facts()
    budget = {
        "label": a.label,
        "model": (read_bytes(DT / "model") or b"").decode("utf-8", "replace").split("\x00")[0],
        "ane": dict(info, dart=dart_facts(ane) if ane else {},
                    reserved_carves=reserved_carves(ane) if ane else []),
        "driver": driver,
        "selfcheck": selfcheck(),
    }
    if a.bo_probe:
        budget["bo_ladder"] = bo_ladder(a.bo_probe, a.sizes, driver.get("driver"))
    text = json.dumps(budget, indent=1)
    Path(a.out or f"ane-budget-{a.label}.json").write_text(text)
    print(text[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
