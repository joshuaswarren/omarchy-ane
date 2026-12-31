#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""The release manifest: which chip families the release turns on by default.

  release_manifest.py write [PATH]   regenerate the manifest (default release-manifest.json)
  release_manifest.py check [PATH]   fail when the committed manifest is absent or stale
  release_manifest.py gate [PATH]    the four-family gate: fail unless every family is default_on

The manifest is a pure function of packaging/dt/overlays — the same table
promote_chip.py flips and promotion_check.py judges — so it carries no
timestamps: regenerating an unchanged tree reproduces the committed file byte
for byte, and `check` is a byte comparison, never a wall-clock one.

A chip is default-on when its die-0 overlay row (PREFIX-ane.dts) is `enabled`,
the same rule promote_from_verdict.py applies ("a chip is enabled through its
die-0 row"). Opt-in keys, die-1 rows and unrelated overlays of the same SoC
(t6021-uboot-serial-stdin.dts) never count.

The four families are the four SoC series the package qualifies, in README
"Chip coverage" terms: t8103 (M1), t600x (M1 Pro/Max/Ultra), t8112 (M2) and
t602x (M2 Pro/Max/Ultra). A family's `default_on` is true only when every chip
of the series is enabled — a series half-covered by default is not a
default-on family. The CI four-family gate
(.github/workflows/release-manifest.yml) reads the committed manifest and
fails when any of the four families is missing or false, so a release cannot
silently drop a family's default-on coverage; a deliberate change to what the
release covers is a deliberate edit of FAMILIES here, in the same pull
request.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OVERLAYS = "packaging/dt/overlays"
MANIFEST = "release-manifest.json"
SCHEMA = "omarchy-ane/release-manifest/v1"

# The four chip families the release covers, keyed by SoC series in the
# repo's own vocabulary (docs write "T600x"/"T602x"). chips lists every SoC
# of the series the package ships an overlay for; generation and driver are
# the README "Chip coverage" values and travel with the manifest so a release
# consumer does not have to re-derive them.
FAMILIES = {
    "t8103": {
        "marketing": "M1",
        "generation": "H13",
        "driver": "ane",
        "chips": ("t8103",),
    },
    "t600x": {
        "marketing": "M1 Pro/Max/Ultra",
        "generation": "H13",
        "driver": "ane",
        "chips": ("t6000", "t6001", "t6002"),
    },
    "t8112": {
        "marketing": "M2",
        "generation": "H14",
        "driver": "ane_t6021",
        "chips": ("t8112",),
    },
    "t602x": {
        "marketing": "M2 Pro/Max/Ultra",
        "generation": "H14",
        "driver": "ane_t6021",
        "chips": ("t6020", "t6021", "t6022"),
    },
}


def die0_enabled(root):
    """SoCs whose die-0 ANE overlay is enabled in packaging/dt/overlays.

    Same rule as promotion_check.default_on(): a row is PREFIX SOURCE STATE,
    and only the PREFIX-ane.dts row in state `enabled` counts. A malformed
    row raises: the table is a source of truth, never something to guess at.
    """
    lines = (root / OVERLAYS).read_text().splitlines()
    out = set()
    for line in lines:
        if not line or line[0] == "#":
            continue
        prefix, src, state = line.split()
        if state == "enabled" and src == f"{prefix}-ane.dts":
            out.add(prefix)
    return out


def generate(root):
    """The manifest dict for the tree at root, deterministic byte for byte."""
    overlays = root / OVERLAYS
    enabled = die0_enabled(root)
    families = {}
    for name, fam in FAMILIES.items():
        chips = {soc: soc in enabled for soc in fam["chips"]}
        families[name] = {
            "marketing": fam["marketing"],
            "generation": fam["generation"],
            "driver": fam["driver"],
            "default_on": all(chips.values()),
            "chips": chips,
        }
    return {
        "schema": SCHEMA,
        "source": {
            "overlays": OVERLAYS,
            "overlays_sha256": hashlib.sha256(overlays.read_bytes()).hexdigest(),
        },
        "families": families,
    }


def render(root):
    return json.dumps(generate(root), indent=2) + "\n"


def write(root, path):
    path.write_text(render(root))
    print(f"release_manifest: wrote {path}")
    return []


def load_manifest(path):
    """(manifest, failure): parse the committed manifest or say why not."""
    try:
        text = path.read_text()
    except OSError:
        return None, f"{path}: absent — regenerate with `python3 tools/release_manifest.py write`"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"{path}: not valid JSON ({e})"
    if not isinstance(data, dict):
        return None, f"{path}: the manifest root must be a JSON object"
    if data.get("schema") != SCHEMA:
        return None, f"{path}: schema {data.get('schema')!r} is not {SCHEMA!r}"
    if not isinstance(data.get("families"), dict):
        return None, f"{path}: families must be a JSON object"
    return data, None


def check(root, path):
    """Failures for a committed manifest that is absent or older than the tree."""
    try:
        committed = path.read_text()
    except OSError:
        return [f"{path}: absent — regenerate with `python3 tools/release_manifest.py write`"]
    fresh = render(root)
    if committed != fresh:
        return [(f"{path}: stale — the manifest is not what packaging/dt/overlays generates; "
                 "regenerate with `python3 tools/release_manifest.py write` and commit both in the "
                 "same pull request")]
    return []


def gate(path):
    """The four-family gate: every family of FAMILIES present and default_on true.

    `default_on` must be the JSON boolean true; a missing key, false, or any
    other type fails closed. Families beyond the four are not this gate's
    business — the staleness check already pins the file to what the
    generator emits, so a new family arrives only with a deliberate edit of
    FAMILIES here.
    """
    data, failure = load_manifest(path)
    if failure:
        return [failure]
    families = data["families"]
    failures = []
    for name in FAMILIES:
        fam = families.get(name)
        if fam is None:
            failures.append(f"{path}: family {name} missing — the release manifest must carry all "
                            f"four chip families ({', '.join(FAMILIES)})")
        elif not isinstance(fam, dict) or fam.get("default_on") is not True:
            failures.append(f"{path}: family {name} is not default_on — a release does not ship "
                            "with a family's default-on coverage dropped")
    return failures


def report(failures):
    if failures:
        for f in failures:
            print(f"release_manifest: {f}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=REPO, help=argparse.SUPPRESS)  # tests use synthetic trees
    sub = ap.add_subparsers(dest="command", required=True)
    for cmd in ("write", "check", "gate"):
        p = sub.add_parser(cmd)
        p.add_argument("path", type=Path, nargs="?", default=None)
    args = ap.parse_args(argv)
    path = args.path or (args.root / MANIFEST)
    if args.command == "write":
        failures = write(args.root, path)
    elif args.command == "check":
        failures = check(args.root, path)
    else:
        failures = gate(path)
        if not failures:
            print(f"release_manifest: gate pass — all four chip families "
                  f"({', '.join(FAMILIES)}) are default_on")
    return report(failures)


if __name__ == "__main__":
    sys.exit(main())
