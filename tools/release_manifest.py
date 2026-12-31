#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Write the release manifest as JSON, with a default_on flag per chip family.

The flags are derived, never declared: packaging/dt/overlays decides which SoC
overlays a release applies by default, and check_release_families.default_on()
reads it. A family is default_on when at least one of its SoCs is. Every known
family gets an entry, so a family that is off says false instead of vanishing.

Usage:
  release_manifest.py                 print the manifest
  release_manifest.py --output FILE   write it to FILE
  release_manifest.py --check FILE    judge a written manifest: exit 0 only when
                                      M1, M2, M3 and M6 all have default_on true
"""
import argparse
import json
import sys
from pathlib import Path

import check_release_families as C


def generate(manifest=C.MANIFEST, data_dir=C.DATA):
    on = C.default_on(manifest, data_dir)
    return {
        "schema": 1,
        "families": {
            family: {
                "default_on": family in on,
                "default_on_socs": sorted(on.get(family, ())),
            }
            for family in sorted(set(C.FAMILY.values()))
        },
    }


def not_on(manifest):
    """{family: its default_on, or "missing"} for every required family that is
    not exactly true in MANIFEST, a parsed release manifest."""
    families = manifest.get("families") if isinstance(manifest, dict) else None
    out = {}
    for family in C.REQUIRED:
        entry = families.get(family) if isinstance(families, dict) else None
        flag = entry.get("default_on", "missing") if isinstance(entry, dict) else "missing"
        if flag is not True:
            out[family] = flag
    return out


def check(path):
    try:
        bad = not_on(json.loads(path.read_text()))
    except (OSError, ValueError) as e:
        print(f"release_manifest: FAIL: cannot read {path}: {e}", file=sys.stderr)
        return 1
    if bad:
        print(f"release_manifest: FAIL: {path} needs default_on true for {', '.join(C.REQUIRED)}; got "
              + ", ".join(f"{f}={json.dumps(v)}" for f, v in bad.items())
              + ". A promotion turns a family on (docs/promotion.md).", file=sys.stderr)
        return 1
    print(f"release_manifest: ok: default_on is true for {', '.join(C.REQUIRED)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", type=Path, default=C.MANIFEST,
                    help="the overlay table (default: packaging/dt/overlays)")
    ap.add_argument("--data-dir", type=Path, default=C.DATA,
                    help="the data-only records (default: data/ane-soc)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write here instead of stdout")
    mode.add_argument("--check", type=Path, metavar="FILE", help="judge this manifest instead of writing one")
    args = ap.parse_args(argv)
    if args.check:
        return check(args.check)
    try:
        text = json.dumps(generate(args.manifest, args.data_dir), indent=2) + "\n"
    except C.Refuse as e:
        print(f"release_manifest: refused: {e}", file=sys.stderr)
        return 1
    if args.output:
        args.output.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
