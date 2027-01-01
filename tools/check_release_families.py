#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Release-family gate: the packaged release manifest keeps four chip families on by default.

The release manifest is packaging/dt/overlays: the table packaging/build-dtbo
reads row by row when it builds what the packages install. A row says enabled
when that SoC's ANE overlay applies by default, opt-in when the owner must list
it in /etc/omarchy-mac-boot/dtb-overlays.opt-in, disabled when it is not
installed. promotion_check.default_on() derives the same set; a chip family is
on by default when at least one of its SoCs has an enabled overlay. An enabled
row for a SoC that still has a data-only record (data/ane-soc/, the same rule
build-dtbo enforces when it refuses to install both) is refused: a SoC no
driver binds is not on by default, whatever the row says.

Goal G48 (2026-12-30): a release must not quietly carry fewer than four
default-on chip families. The required four are M1, M2, M3 and M6. Until the
M3 and M6 promotions land (docs/promotion.md, "Promotion readiness audit
(M3-M6)") this gate fails on purpose: the red job is the reminder, and the
error names the families and rows that are missing. --json prints the manifest
as JSON on stdout -- every family the gate knows, with default_on and the SoCs
whose row says enabled, the required four always present -- so the job emits
the release receipt even while it is red, and the gate exit never changes.

Usage:
  check_release_families.py               check the tree; exit 1 below four families
  check_release_families.py --json        emit the manifest JSON; same exit
  check_release_families.py --manifest P --data-dir D   read elsewhere (tests)
"""
import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "packaging/dt/overlays"
DATA = REPO / "data/ane-soc"

# The marketing family of every SoC prefix a manifest row may name (README.md,
# "Chip coverage"; docs/promotion.md, "Chip landscape"). T6032 has no row
# today: its ANE nodes carry the shared apple,t6031-ane compatible, but a
# t6032-prefixed overlay row would select its board device trees. T8150 is the
# iPhone SoC and stays out of the table: a row for it is a refusal, not a
# family (docs/promotion.md, out of Mac scope).
FAMILY = {
    "t8103": "M1", "t6000": "M1", "t6001": "M1", "t6002": "M1",
    "t8112": "M2", "t6020": "M2", "t6021": "M2", "t6022": "M2",
    "t8122": "M3", "t6030": "M3", "t6031": "M3", "t6032": "M3", "t6034": "M3",
    "t8132": "M4", "t6040": "M4", "t6041": "M4",
    "t8140": "M5", "t8142": "M5", "t6050": "M5",
    "t8152": "M6",
}
REQUIRED = ("M1", "M2", "M3", "M6")
STATES = ("enabled", "opt-in", "disabled")


class Refuse(Exception):
    pass


def rows(manifest):
    """Every PREFIX SOURCE STATE row of the release manifest, in file order."""
    try:
        lines = Path(manifest).read_text().splitlines()
    except OSError as e:
        raise Refuse(f"cannot read the release manifest {manifest}: {e.strerror}")
    out = []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 3:
            raise Refuse(f"{manifest}:{n}: expected 'PREFIX SOURCE STATE', got {line.strip()!r}")
        prefix, _source, state = fields
        if state not in STATES:
            raise Refuse(f"{manifest}:{n}: state {state!r} is not one of {', '.join(STATES)}")
        if prefix not in FAMILY:
            raise Refuse(f"{manifest}:{n}: {prefix} is not a Mac SoC this gate knows "
                         "(name it in FAMILY in tools/check_release_families.py, or fix the row)")
        out.append((prefix, state))
    if not out:
        raise Refuse(f"{manifest}: no PREFIX SOURCE STATE rows")
    return out


def data_only(data_dir):
    """SoCs with a data-only record in data-dir (docs/ane-soc-data.md): no
    driver binds them, so an enabled overlay for one is a lie, not a default."""
    try:
        return {p.stem for p in Path(data_dir).glob("*.json")}
    except OSError as e:
        raise Refuse(f"cannot read the data-only records in {data_dir}: {e.strerror}")


def default_on(manifest, data_dir):
    """{family: SoCs on by default}: one enabled overlay per family, and no
    enabled overlay for a SoC that still has a data-only record."""
    records = data_only(data_dir)
    on = {}
    for prefix, state in rows(manifest):
        if state != "enabled":
            continue
        if prefix in records:
            raise Refuse(f"{prefix} is enabled in the manifest but {Path(data_dir) / f'{prefix}.json'} "
                         "is a data-only record: no driver binds it, so it cannot be on by default "
                         "(docs/ane-soc-data.md). Retire the record with the driver that binds it.")
        on.setdefault(FAMILY[prefix], set()).add(prefix)
    return on


def manifest_doc(on):
    """The release manifest as a JSON-able dict: every family the gate knows
    with default_on and the SoCs whose overlay row says enabled, the four
    required families always present (default_on false, no SoCs, while the
    family has no enabled row)."""
    families = {}
    for fam in sorted(set(FAMILY.values()) | set(on)):
        socs = sorted(on.get(fam, ()))
        families[fam] = {"default_on": bool(socs), "socs": socs}
    return {"required": list(REQUIRED), "families": families}


def check(manifest, data_dir, json_out=False):
    on = default_on(manifest, data_dir)
    if json_out:
        # Pure JSON on stdout -- the release receipt a CI job writes to
        # release-manifest.json and ships as an artifact; the human
        # diagnostics below stay on stderr either way.
        print(json.dumps(manifest_doc(on), indent=2))
    missing = [f for f in REQUIRED if f not in on]
    if missing:
        names = {f: ", ".join(s for s, fam in sorted(FAMILY.items()) if fam == f) for f in missing}
        print(f"FAIL: the release manifest ({manifest}) lists {len(on)} chip "
              f"famil{'y' if len(on) == 1 else 'ies'} on by default "
              f"({', '.join(sorted(on)) or 'none'}); the release keeps four: {', '.join(REQUIRED)}.",
              file=sys.stderr)
        for f in missing:
            print(f"  {f} is not on by default: no enabled overlay row for {names[f]}.", file=sys.stderr)
        print("  A family is on by default when one of its SoC rows in packaging/dt/overlays says enabled",
              file=sys.stderr)
        print("  and the SoC has no data-only record. A promotion flips the row:", file=sys.stderr)
        print("  tools/promote_chip.py --chip SOC --to default-on (docs/promotion.md, the M3-M6 audit).",
              file=sys.stderr)
        return 1
    if not json_out:
        summary = ", ".join(f"{fam} ({', '.join(sorted(socs))})" for fam, socs in sorted(on.items()))
        print(f"ok: the release manifest keeps {len(on)} chip families on by default: {summary}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="fail when the release manifest keeps fewer "
                                             "than four chip families on by default")
    ap.add_argument("--manifest", type=Path, default=MANIFEST,
                    help="the release manifest (default: packaging/dt/overlays)")
    ap.add_argument("--data-dir", type=Path, default=DATA,
                    help="the data-only records (default: data/ane-soc)")
    ap.add_argument("--json", action="store_true",
                    help="print the manifest JSON on stdout (diagnostics stay on stderr)")
    args = ap.parse_args(argv)
    try:
        return check(args.manifest, args.data_dir, json_out=args.json)
    except Refuse as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
