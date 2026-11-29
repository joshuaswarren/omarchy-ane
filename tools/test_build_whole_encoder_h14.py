#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren / mlx-omarchy contributors.

"""Host tests for the H14 whole-encoder bundle builder.

Runs without ANE hardware or an HWX file: feeds the manifest builder the
channel-plan shape the converter actually returns (channel -> detail dict with
role/name/shape/element_code) and asserts the emitted manifest carries non-empty
inputs and outputs with the h13 field names. This pins the regression fixed in
12c3553, where detail dicts were compared to role strings and both lists came
out empty.
"""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import build_whole_encoder_h14 as builder


def fake_info():
    return {
        "task_count": 1,
        "stream_bytes": 260,
        "constant_bytes": 16384,
        "channels": {
            4: {"role": "output", "name": "a", "shape": [1, 64, 1, 1],
                "element_code": 5},
            5: {"role": "input", "name": "b", "shape": [1, 64, 1, 1],
                "element_code": 5},
            6: {"role": "input", "name": "y", "shape": [1, 64, 1, 1],
                "element_code": 5},
        },
        "ambiguities": [],
    }


def fake_container(info):
    container = bytearray(0x1000 + 16 + 260)
    container[0:0x28] = struct.pack(
        "<QIIQQII",
        0x1000 + 16 + 260, 16, info["task_count"], 0,
        info["stream_bytes"], info["constant_bytes"], 2,
    )
    struct.pack_into("<I", container, builder.VERSION_OFFSET, 1)
    tiles = [0] * 32
    tiles[4] = tiles[5] = tiles[6] = 1
    struct.pack_into("<32I", container, 40, *tiles)
    return bytes(container)


class ManifestTest(unittest.TestCase):
    def test_manifest_inputs_outputs_nonempty(self):
        info = fake_info()
        manifest = builder._manifest(fake_container(info), info,
                                     "graphsha", "srccommit", None)
        self.assertEqual(len(manifest["inputs"]), 2)
        self.assertEqual(len(manifest["outputs"]), 1)
        for entry in manifest["inputs"] + manifest["outputs"]:
            for field in ("name", "channel", "dtype", "shape",
                          "byte_size", "stride"):
                self.assertIn(field, entry)
            self.assertEqual(entry["dtype"], "float16")
            self.assertEqual(entry["byte_size"], 128)

    def test_unknown_element_code_refused(self):
        info = fake_info()
        info["channels"][5]["element_code"] = 99
        with self.assertRaises(builder.BuildError):
            builder._manifest(fake_container(info), info,
                              "graphsha", "srccommit", None)

    def test_census_refuses_bad_version(self):
        info = fake_info()
        container = bytearray(fake_container(info))
        struct.pack_into("<I", container, builder.VERSION_OFFSET, 2)
        with self.assertRaises(builder.BuildError):
            builder._census(bytes(container), info)

    def test_census_refuses_nonzero_leading_frame(self):
        info = fake_info()
        container = bytearray(fake_container(info))
        container[builder.HEADER_BYTES] = 1
        with self.assertRaises(builder.BuildError):
            builder._census(bytes(container), info)


if __name__ == "__main__":
    unittest.main()
