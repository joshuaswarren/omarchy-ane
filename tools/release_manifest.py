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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", type=Path, default=C.MANIFEST,
                    help="the overlay table (default: packaging/dt/overlays)")
    ap.add_argument("--data-dir", type=Path, default=C.DATA,
                    help="the data-only records (default: data/ane-soc)")
    ap.add_argument("--output", type=Path, help="write here instead of stdout")
    args = ap.parse_args(argv)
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
