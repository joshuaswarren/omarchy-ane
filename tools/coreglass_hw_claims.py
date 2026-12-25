#!/usr/bin/env python3
"""Extract the repo's machine-readable ANE hardware facts as spec evidence.

The output is a coreglass/spec-evidence/v1 file whose observations are
judged by `coreglass check-specs evidence.json --specs <coreglass>/specs`
against the `ane-hardware` pack in joshuaswarren/coreglass, which CI runs in
.github/workflows/coreglass-hw-spec.yml. An observation that contradicts a
pinned address fails CI, so an address edit here without a spec revision is
caught, and vice versa.

Scope: address facts only, from the two machine-readable surfaces —

- packaging/dt/*.dts,*.dtsi  `ane@<addr>` node unit addresses this repo
  overlays (labelled die-1 nodes in *-die1.dts map to the DIE1 invariants).
- data/ane-soc/<soc>.json    ADT register windows: the "engine" window base,
  the "ane" window base, and the engine base a data-only overlay carries.

Driver C headers carry prose hardware facts but are not parsed here; DT and
the SoC JSON files are the surfaces the spec pack pins. `target-path=`
references (e.g. t6001-ane-level.dts targeting the aurora kernel's own
ane@285c04000 node) are assertions about the kernel tree, not this repo's
overlay nodes, and are intentionally not evidence.

Standard library only. Fails closed: an unrecognised packaging/dt filename
or an unreadable SoC JSON is an error, not a silent skip.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent

FIELDS = ("dt_unit_address", "dt_unit_address_die1", "dt_unit_reg_base", "dt_unit_reg_base_die1",
          "adt_engine_base", "adt_ane_base", "dataonly_engine_base")
# field -> (invariant prefix in specs/ane-hardware.json, metric name)
SPEC_MAP = {
    "dt_unit_address": ("ANE-DT-ENGINE", "engine_base"),
    "dt_unit_address_die1": ("ANE-DT-ENGINE-DIE1", "engine_base"),
    "dt_unit_reg_base": ("ANE-DT-REG", "reg_base"),
    "dt_unit_reg_base_die1": ("ANE-DT-REG-DIE1", "reg_base"),
    "adt_engine_base": ("ANE-ADT-ENGINE", "engine_base"),
    "adt_ane_base": ("ANE-ADT-ANE", "ane_base"),
    "dataonly_engine_base": ("ANE-DATAONLY-ENGINE", "engine_base"),
}
HEX = re.compile(r"^0x[0-9a-f]+$")
# (?<![\w-]) excludes companion nodes such as the ANE DARTs (dart-ane@...):
# only the ANE engine node ane@<addr> is an engine-address claim. A node
# label is captured separately: only the exact label `ane1` (Ultra die 1)
# maps to the die-1 field; ane/ane0 or no label is die 0.
NODE_RE = re.compile(
    r"(?<![\w-])(ane\d*):\s*(?<![\w-])ane@(?:0x)?([0-9a-f]+)"
    r"|(?<![\w-])ane@(?:0x)?([0-9a-f]+)")
TARGET_PATH = re.compile(r"^\s*target-path\s*=.*$", re.MULTILINE)
# data-only overlays carry the engine window in an ane-reg property
# (<hi lo size_hi size_lo>, 2 address cells) instead of an ane@ node.
ANE_REG_RE = re.compile(r"ane-reg\s*=\s*<\s*(0x[0-9a-f]+)\s+(0x[0-9a-f]+)")
# the first `reg = <hi lo ...>` tuple of an ane@ node (same 2-cell shape)
REG_BASE_RE = re.compile(r"\breg\s*=\s*<\s*(0x[0-9a-f]+)\s+(0x[0-9a-f]+)")

# packaging/dt stem -> chips whose overlay the file carries. Family dtsi
# files expand explicitly; a new file must be added here (fail closed).
DT_CHIP_MAP: dict[str, tuple[str, ...]] = {
    "t6000-ane": ("t6000",),
    "t6001-ane": ("t6001",),
    "t6001-ane-level": (),  # augments the aurora kernel node; no new ane@ node
    "t6001-pmp-enable": (),
    "t6002-ane": ("t6002",),
    "t6002-ane-die1": ("t6002",),
    "t600x-ane": ("t6000", "t6001", "t6002"),
    "t6020-ane": ("t6020",),
    "t6021-ane": ("t6021",),
    "t6021-uboot-serial-stdin": (),
    "t6022-ane": ("t6022",),
    "t6022-ane-die1": ("t6022",),
    "t602x-ane": ("t6020", "t6021", "t6022"),
    "t6030-ane-dataonly": ("t6030",),
    "t6031-ane-dataonly": ("t6031",),
    "t6031-ane-experimental": ("t6031",),
    "t6040-ane-dataonly": ("t6040",),
    "t6041-ane-dataonly": ("t6041",),
    "t8103-ane": ("t8103",),
    "t8112-ane": ("t8112",),
    "t8122-ane-dataonly": ("t8122",),
    "t8122-ane-experimental": ("t8122",),
    "t8132-ane-dataonly": ("t8132",),
    "t8140-ane-dataonly": ("t8140",),
    "t8152-ane-dataonly": ("t8152",),
}

STRIP_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
STRIP_LINE = re.compile(r"//[^\n]*")

# The gate must not stay green when a fact disappears: a renamed node, a
# dropped `reg` tuple or a removed ane-reg line emits fewer observations
# and a pure contradiction check never notices (review finding on PR
# #1011). Pin the expected fact count — a legitimate new overlay bumps
# this constant in the same change, like DT_CHIP_MAP.
EXPECTED_FACTS = 40


class ExtractError(Exception):
    """A named refusal: the repo state is not extractable, so no claims."""


def _strip_comments(text: str) -> str:
    # target-path= references point at the kernel tree's own nodes (e.g.
    # t6001-ane-level.dts targeting aurora's /soc/ane@285c04000); they are
    # assertions about the kernel, not nodes this repo overlays, so drop
    # them before matching.
    text = TARGET_PATH.sub("", STRIP_LINE.sub("", STRIP_BLOCK.sub("", text)))
    return text


def _die1_field(chip_node: str) -> str:
    return "dt_unit_address_die1" if chip_node == "ane1" else "dt_unit_address"


def _die1_reg_field(chip_node: str) -> str:
    return "dt_unit_reg_base_die1" if chip_node == "ane1" else "dt_unit_reg_base"


def dt_claims() -> list[dict[str, Any]]:
    dt_dir = REPO / "packaging" / "dt"
    files = sorted(p for p in dt_dir.iterdir() if p.suffix in (".dts", ".dtsi"))
    claims: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], tuple[str, str]] = {}
    for path in files:
        chips = DT_CHIP_MAP.get(path.stem)
        if chips is None:
            raise ExtractError(
                f"{path.relative_to(REPO)}: stem is not in DT_CHIP_MAP; "
                "add it (with the chips it overlays) before CI can trust the extraction")
        text = _strip_comments(path.read_text(encoding="utf-8"))
        # also read each node's first reg tuple: the unit address names the
        # node, but `reg` is what the kernel consumes; mutating only reg is
        # drift too (review finding on PR #1011). The node name and the reg
        # base are separate facts — they legitimately differ on the M1/M2
        # overlays (t6001: node ane@284000000, first reg 0x285c04000).
        node_matches = list(NODE_RE.finditer(text))
        nodes = []
        for i, match in enumerate(node_matches):
            label, hex_body, plain_body = match.groups()
            addr = "0x" + (hex_body or plain_body)
            chip_node = "ane1" if label == "ane1" else "ane"
            # the reg tuple sits inside this node's own body: stop the search
            # at the node's closing brace so a following node's reg is never
            # mistaken for this one's
            brace = text.find("};", match.end())
            cap = min(brace + 2, len(text)) if brace != -1 else len(text)
            window_end = min(node_matches[i + 1].start() if i + 1 < len(node_matches) else cap, cap)
            reg = REG_BASE_RE.search(text, match.end(), window_end)
            reg_base = (f"0x{int(reg.group(1), 16):x}{int(reg.group(2), 16):08x}"
                        if reg else None)
            nodes.append((chip_node, addr, reg_base))
        if not nodes and not chips:
            continue
        if nodes and not chips:
            raise ExtractError(
                f"{path.relative_to(REPO)}: overlays ane node(s) {nodes} but maps to no chips")
        # chips with no own ane@ node are include/augment-only overlays; the
        # node (and the claim) comes from the family dtsi, which is mapped
        # and extracted separately.
        for chip in chips:
            for chip_node, addr, reg_base in nodes:
                field = _die1_field(chip_node)
                key = (chip, field)
                rel = str(path.relative_to(REPO))
                if key in seen and seen[key][0] != addr:
                    raise ExtractError(
                        f"{rel}: {chip} {field} is {addr} but {seen[key][1]} already "
                        f"claims {seen[key][0]}; the overlays disagree")
                node_name = f"{chip_node}@{addr.removeprefix('0x')}"
                seen[key] = (addr, rel)
                claims.append({
                    "chip": chip, "field": field, "value": addr,
                    "evidence": f"{rel}: {node_name}",
                })
                if reg_base is not None:
                    reg_field = _die1_reg_field(chip_node)
                    reg_key = (chip, reg_field)
                    if reg_key in seen and seen[reg_key][0] != reg_base:
                        raise ExtractError(
                            f"{rel}: {chip} {reg_field} is {reg_base} but {seen[reg_key][1]} "
                            f"already claims {seen[reg_key][0]}; the overlays disagree")
                    seen[reg_key] = (reg_base, rel)
                    claims.append({
                        "chip": chip, "field": reg_field, "value": reg_base,
                        "evidence": f"{rel}: {node_name} reg base",
                    })
        ane_reg = ANE_REG_RE.search(text)
        if ane_reg is not None:
            if not chips:
                raise ExtractError(
                    f"{path.relative_to(REPO)}: carries ane-reg but maps to no chips")
            if len(ane_reg.groups()) != 2:
                raise ExtractError(
                    f"{path.relative_to(REPO)}: ane-reg is not a 2-cell address")
            hi = int(ane_reg.group(1), 16)
            lo = int(ane_reg.group(2), 16)
            if lo > 0xFFFFFFFF or hi > 0xFFFFFFFF:
                raise ExtractError(f"{path.relative_to(REPO)}: ane-reg cells exceed 32 bits")
            addr = f"0x{hi:x}{lo:08x}"
            for chip in chips:
                key = (chip, "dataonly_engine_base")
                rel = str(path.relative_to(REPO))
                if key in seen and seen[key][0] != addr:
                    raise ExtractError(
                        f"{rel}: {chip} dataonly_engine_base is {addr} but {seen[key][1]} "
                        f"already claims {seen[key][0]}; the overlays disagree")
                seen[key] = (addr, rel)
                claims.append({
                    "chip": chip, "field": "dataonly_engine_base", "value": addr,
                    "evidence": f"{rel}: ane-reg engine window base",
                })
    return claims


def soc_claims() -> list[dict[str, Any]]:
    soc_dir = REPO / "data" / "ane-soc"
    claims: list[dict[str, Any]] = []
    for path in sorted(soc_dir.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise ExtractError(f"{path.relative_to(REPO)}: invalid JSON: {e}") from None
        chip = doc.get("soc")
        if not isinstance(chip, str) or not re.fullmatch(r"t[0-9]+", chip):
            raise ExtractError(f"{path.relative_to(REPO)}: missing a lowercase t-number soc")
        if path.stem != chip:
            raise ExtractError(f"{path.relative_to(REPO)}: filename does not match soc {chip}")
        rel = str(path.relative_to(REPO))
        regs = doc.get("ane", {}).get("reg", [])
        for reg in regs:
            value = reg.get("v") if isinstance(reg, dict) else None
            if not isinstance(value, dict):
                continue
            name, base = value.get("name"), value.get("base")
            if name == "engine":
                field = "adt_engine_base"
            elif name == "ane":
                field = "adt_ane_base"
            else:
                continue
            if not isinstance(base, str) or not HEX.fullmatch(base):
                raise ExtractError(
                    f"{rel}: ane.reg {name} base {base!r} is not a lowercase hex address")
            claims.append({
                "chip": chip, "field": field, "value": base,
                "evidence": f"{rel}: ane.reg[{name}].base",
            })
    return claims


def build_claims() -> dict[str, Any]:
    claims = dt_claims() + soc_claims()
    # the same overlay file can assert one address twice (fragment + family
    # dtsi include); keep one claim per (chip, field, value)
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for claim in claims:
        unique.setdefault((claim["chip"], claim["field"], claim["value"]), claim)
    # sort claims by chip/field, then emit observations ordered by invariant
    # name so the evidence file diffs stably against the pack
    claims = sorted(unique.values(), key=lambda c: (c["chip"], c["field"], c["value"]))
    observations = []
    for claim in claims:
        if claim["field"] not in FIELDS:
            raise ExtractError(f"internal: unknown claim field {claim['field']}")
        if not HEX.fullmatch(claim["value"]):
            raise ExtractError(f"internal: claim value {claim['value']!r} is not lowercase hex")
        prefix, metric = SPEC_MAP[claim["field"]]
        observations.append({
            "invariant": f"{prefix}-{claim['chip'].upper()}",
            "values": {metric: int(claim["value"], 16)},
            "note": claim["evidence"],
        })
    observations.sort(key=lambda o: o["invariant"])
    if len(observations) != EXPECTED_FACTS:
        raise ExtractError(
            f"extracted {len(observations)} hardware facts, expected {EXPECTED_FACTS}; "
            "a node, reg tuple or ane-reg line went missing (or a legitimate new "
            "overlay needs EXPECTED_FACTS bumped)")
    return {"schema": "coreglass/spec-evidence/v1", "observations": observations}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write the evidence JSON here (default stdout)")
    args = parser.parse_args(argv)
    try:
        claims = build_claims()
    except ExtractError as e:
        print(f"coreglass_hw_claims: {e}", file=sys.stderr)
        return 2
    text = json.dumps(claims, indent=1, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
        print(f"coreglass_hw_claims: {len(claims['observations'])} observations -> {args.out}",
              file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
