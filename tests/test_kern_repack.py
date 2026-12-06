#!/usr/bin/env python3
"""Host checks for tools/kern_repack.py: the read-map position table drives
fp32 writes into the kern blob, untouched bytes survive, and the engine-side
simulate_read returns exactly the weight column."""

import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import kern_repack  # noqa: E402


def blob(n_fp32=1024, seed=0):
    return bytearray(np.random.RandomState(seed)
                     .randn(n_fp32).astype('<f4').tobytes())


def test_repack_roundtrip():
    kern = blob()
    before = bytes(kern)
    w = np.arange(32 * 4, dtype=np.float32).reshape(32, 4)
    pos = kern_repack.stride2_map(lambda c: 200 * c, 4)
    kern, n = kern_repack.repack(kern, w, pos)
    assert n == 128
    for c in range(4):
        got = kern_repack.simulate_read(kern, pos, c)
        np.testing.assert_allclose(got, w[:, c])
    # bytes outside the map survive verbatim
    touched = {p // 2 for ps in pos.values() for p in ps}
    for i in range(1024):
        if i not in touched:
            assert kern[4 * i:4 * i + 4] == before[4 * i:4 * i + 4]


def test_load_map_validates(tmp_path):
    good = {"columns": {"0": [2 * i for i in range(32)]}}
    p = tmp_path / "m.json"
    p.write_text(json.dumps(good))
    assert kern_repack.load_map(str(p))[0][0] == 0

    for bad, frag in [
        ({"columns": {"0": [2 * i for i in range(16)]}}, "need 32"),
        ({"columns": {"0": [1] + [2 * i for i in range(31)]}}, "odd"),
        ({"columns": {"0": [-2] + [2 * i for i in range(31)]}}, "negative"),
    ]:
        p.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match=frag):
            kern_repack.load_map(str(p))


def test_repack_bounds():
    w = np.zeros((32, 2), dtype=np.float32)
    with pytest.raises(ValueError, match="width"):
        kern_repack.repack(blob(), w, {5: [0] * 32})
    with pytest.raises(ValueError, match="outside"):
        kern_repack.repack(blob(64), np.zeros((32, 1)),
                           {0: [0] * 31 + [2000]})
    with pytest.raises(ValueError, match="outside"):
        # negative offsets must not wrap to the blob tail
        kern_repack.repack(blob(64), np.zeros((32, 1)),
                           {0: [0] * 31 + [-2]})
    with pytest.raises(ValueError, match="rows"):
        kern_repack.repack(blob(), np.zeros((16, 1)), {0: [0] * 32})


def test_repack_duplicate_position():
    w = np.zeros((32, 2), dtype=np.float32)
    # same slot, different weight: conflicting writes must error, not
    # silently overwrite
    pos = {0: [100 + 2 * j for j in range(32)],
           1: [100 + 2 * j for j in range(32)]}
    w[0, 1] = 1.0
    with pytest.raises(ValueError, match="same fp16"):
        kern_repack.repack(blob(), w, pos)
    # same slot, same weight: shared read windows alias legitimately
    w2 = np.zeros((32, 2), dtype=np.float32)
    kern, n = kern_repack.repack(blob(), w2, pos)
    assert n == 32


def test_cli(tmp_path):
    import subprocess
    kern = blob()
    k = tmp_path / "b.kern"
    k.write_bytes(bytes(kern))
    w = np.arange(32 * 2, dtype=np.float32).reshape(32, 2)
    np.save(tmp_path / "w.npy", w)
    m = tmp_path / "m.json"
    m.write_text(json.dumps(
        {"columns": {str(c): [400 * c + 2 * j for j in range(32)]
                     for c in range(2)}}))
    out = tmp_path / "o.kern"
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools/kern_repack.py"),
         str(k), str(tmp_path / "w.npy"), str(m), "-o", str(out)],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = out.read_bytes()
    v = struct.unpack_from("<f", got, 400 * 2)[0]
    assert v == w[0, 1]
