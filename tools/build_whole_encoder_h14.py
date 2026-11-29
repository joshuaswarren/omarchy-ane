#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren / mlx-omarchy contributors.

"""Build the whole-program Parakeet encoder bundle for the H14 (M2 Max, T6021).

The H13 builder (mlx-omarchy overlay tools/coreml/build_whole_encoder_bundle.py)
emits the H13-layout container via the pinned hwxv2 converter and verifies it
byte-for-byte against the hardware-proven sha. The M2 refuses that container:
libane-strict demands header version word 1 at 0x24 and a zeroed leading task
frame, and the h13 emitter carries version 2 with non-zero frames ("task frame
not zero" refusal, census 2026-11-29).

This builder emits the H14 layout instead, with the converter this repo already
ships and which is device-proven on the whole Parakeet encoder
(tools/hwx_h14_staged_to_anec.py, H14Program.cpp::encodeANEC contract, fixtures
under fixtures/h14-anec/):

  - the HWX must be an H14 export (Mach-O subtype 5); an H13 hwx (subtype 4) is
    refused by name because the H14 task-stream facts cannot be derived from it;
  - the emitted container is census-checked: version word at 0x24 == 1, header
    size 0x6a8, leading 16-byte task frame zeroed, stream and constants sizes
    consistent with the parsed HWX;
  - there is no byte-for-byte golden for the whole encoder on H14 yet, so the
    builder prints the container facts (task count, stream bytes, channel plan)
    and names the on-device run as the falsifier instead of pretending a pin;

The manifest carries target h14 and the ports table the H14 loader binds
(tools/hwx_ports.py plan, first output channel 4, then inputs, then remaining
outputs, in descriptor order).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

_TOOLS = Path(__file__).resolve().parent.parent
for entry in (str(_TOOLS),):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from hwx_h14_staged_to_anec import Refuse, convert

HEADER_BYTES = 0x1000
HEADER_SIZE = 0x6A8
TILE_BYTES = 0x4000
VERSION_OFFSET = 0x24
HWX_SUBTYPE_H14 = 5
MANIFEST_VERSION = 4
BUNDLE_NAME = "parakeet-encoder-whole-h14"
# ANEC element codes seen in converter output (hwx_h14_staged_to_anec).
ELEMENT_BYTES = {5: 2}
ELEMENT_NAMES = {5: "float16"}


class BuildError(RuntimeError):
    """The bundle build refused; the reason is named."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hwx_subtype(data: bytes) -> int:
    magic, _, subtype = struct.unpack_from("<3I", data)
    if magic != 0xBEEFFACE:
        raise BuildError(f"not an HWX container (magic {magic:#x})")
    return subtype


def _census(container: bytes, info: dict) -> list[str]:
    """Facts every emitted H14 container must satisfy; refuse when any fails."""
    facts = []
    if len(container) < HEADER_SIZE:
        raise BuildError(f"container shorter than the {HEADER_SIZE:#x} header")
    version = struct.unpack_from("<I", container, VERSION_OFFSET)[0]
    if version != 1:
        raise BuildError(
            f"emitted header version word at {VERSION_OFFSET:#x} is {version}, "
            "want 1 (libane-strict refuses any other value)"
        )
    facts.append(f"version[{VERSION_OFFSET:#x}]=1")
    first_task = container[HEADER_BYTES:HEADER_BYTES + 16]
    if any(first_task):
        raise BuildError(
            "leading 16-byte task frame at the stream start is not zero; "
            "libane-strict refuses it ('task frame not zero')"
        )
    facts.append("leading task frame zeroed")
    task_count = struct.unpack_from("<I", container, 12)[0]
    if task_count != info["task_count"]:
        raise BuildError(
            f"header task count {task_count} != converter count {info['task_count']}"
        )
    facts.append(f"tasks={task_count}")
    stream_size, const_size = struct.unpack_from("<QQ", container, 16)
    if stream_size != info["stream_bytes"] or const_size != info["constant_bytes"]:
        raise BuildError(
            f"header stream/const sizes {stream_size}/{const_size} disagree with "
            f"the converter {info['stream_bytes']}/{info['constant_bytes']}"
        )
    facts.append(f"stream={stream_size}B const={const_size}B")
    return facts


def _channel_plan(info: dict, container: bytes) -> dict[int, int]:
    """Allocation per bound channel from the emitted header tiles."""
    tiles = struct.unpack_from("<32I", container, 40)
    return {ch: tiles[ch] * TILE_BYTES for ch in info["channels"]}


def _manifest(container: bytes, info: dict, hwx_sha: str, source_commit: str,
              ports_doc: dict | None) -> dict:
    alloc = _channel_plan(info, container)
    # info["channels"] maps channel -> detail dict with role/name/shape.
    out_channels = [ch for ch, role in info["channels"].items()
                    if role["role"] == "output"]
    in_channels = [ch for ch, role in info["channels"].items()
                   if role["role"] == "input"]

    def entry(ch: int) -> dict:
        role = info["channels"][ch]
        shape = role.get("shape") or []
        elements = 1
        for dim in shape:
            elements *= dim
        code = role.get("element_code")
        element_bytes = ELEMENT_BYTES.get(code)
        if element_bytes is None:
            raise BuildError(
                f"channel {ch} carries unknown element_code {code!r}; "
                f"known codes: {sorted(ELEMENT_BYTES)}"
            )
        return {
            "name": role.get("name") or f"ch{ch}",
            "channel": ch,
            "dtype": ELEMENT_NAMES[code],
            "shape": shape,
            "byte_size": elements * element_bytes,
            "stride": alloc[ch],
            "allocation_bytes": alloc[ch],
        }

    facts = {
        "manifest_version": MANIFEST_VERSION,
        "name": BUNDLE_NAME,
        "graph_hash": hwx_sha,
        "task_descriptors": info["task_count"],
        "tile_shift": 14,
        "inputs": [entry(ch) for ch in in_channels],
        "outputs": [entry(ch) for ch in out_channels],
        "programs": [{
            "payload": "program-0.anec",
            "operation": "whole-encoder",
            "encoder": "apple-whole-encoder-h14-staged",
            "task_count": info["task_count"],
            "stream_bytes": info["stream_bytes"],
            "constant_bytes": info["constant_bytes"],
            "channels": sorted(info["channels"]),
        }],
        "payloads": [{
            "role": "anec",
            "path": "program-0.anec",
            "sha256": _sha256_bytes(container),
            "byte_size": len(container),
        }],
        "compiler": {
            "toolchain": "hwx_h14_staged_to_anec (omarchy-ane tools/)",
            "target": "h14",
        },
        "ports": ports_doc,
        "provenance": {
            "source_repo": "joshuaswarren/omarchy-mlx",
            "source_commit": source_commit,
            "emitted_at": time.strftime("%Y-%m-%d"),
        },
    }
    return facts


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__ or "H14 whole-encoder bundle builder")
    parser.add_argument("--hwx", required=True, type=Path,
                        help="H14 encoder hwx (Mach-O subtype 5, from an M2 export)")
    parser.add_argument("--ports", type=Path, default=None,
                        help="ports.json for the loader (optional; facts printed)")
    parser.add_argument("--out", required=True, type=Path,
                        help="directory to write program-0.anec and the manifest")
    parser.add_argument("--source-commit", default="unknown",
                        help="mlx-omarchy commit the hwx graph came from")
    args = parser.parse_args(argv[1:])

    hwx = args.hwx.read_bytes()
    subtype = _hwx_subtype(hwx)
    if subtype != HWX_SUBTYPE_H14:
        raise BuildError(
            f"{args.hwx} is HWX subtype {subtype} (H13 export); an H14 emit needs "
            "an H14 hwx captured on the M2 toolchain - the H14 task-stream facts "
            "cannot be derived from an H13 container"
        )
    hwx_sha = _sha256_bytes(hwx)

    container, info = convert(hwx)
    facts = _census(container, info)
    print("container census:", "; ".join(facts))
    print("channels:", json.dumps(info["channels"], sort_keys=True))
    if info["ambiguities"]:
        print("ambiguities:", json.dumps(info["ambiguities"], indent=1))

    ports_doc = json.loads(args.ports.read_text()) if args.ports else None
    manifest = _manifest(container, info, hwx_sha, args.source_commit, ports_doc)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "program-0.anec").write_bytes(container)
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"wrote {args.out/'program-0.anec'} ({len(container)} bytes) "
          f"sha256 {_sha256_bytes(container)}")
    print(f"wrote {args.out/'manifest.json'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except (BuildError, Refuse) as error:
        print(f"BUILD REFUSED: {error}", file=sys.stderr)
        sys.exit(1)
