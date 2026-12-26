#!/usr/bin/env python3
"""Host checks for tools/surface_pack.py against the numpy as_strided
reference the docstring pins. Needs cc (present on every lab host); the .so
builds into XDG_CACHE_HOME on first use."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import surface_pack as sp  # noqa: E402


def ref_pack(shape, strides, dense):
    """The reference: dense -> strided fp16 surface via as_strided."""
    n, c, h, w = shape
    size = (n - 1) * np.prod(shape[1:]) * 2 + (c - 1) * strides[1] + \
        (h - 1) * strides[2] + (w - 1) * 2 + 2
    buf = np.zeros(size, np.uint8)
    view = np.lib.stride_tricks.as_strided(
        buf.view(np.float16), shape,
        (np.prod(shape[1:]) * 2, strides[1], strides[2], 2))
    view[...] = np.asarray(dense, np.float16)
    return buf


def port(shape, c_stride, h_stride):
    return {"shape": list(shape), "strides": [0, c_stride, h_stride, 2]}


class TestDims:
    def test_bad_shape(self):
        with pytest.raises(ValueError, match="non-positive"):
            sp.pack_into(bytearray(64), np.zeros((0, 1, 1, 1), np.float16),
                         port((0, 1, 1, 1), 8, 8))

    def test_bad_stride(self):
        with pytest.raises(ValueError, match="non-positive"):
            sp.pack_into(bytearray(64), np.ones((1, 1, 1, 1), np.float16),
                         port((1, 1, 1, 1), -1, 8))


class TestPackUnpack:
    def test_packed_placement_matches_reference(self):
        shape = (1, 2, 3, 4)
        p = port(shape, 3 * 4 * 4, 4 * 4)  # padded strides
        dense = np.arange(24, dtype=np.float16).reshape(shape)
        buf = bytearray(1024)
        sp.pack_into(buf, dense, p)
        ref = ref_pack(shape, p["strides"], dense)
        assert bytes(buf[:len(ref)]) == ref.tobytes()

    def test_padding_untouched(self):
        shape = (1, 1, 1, 2)
        p = port(shape, 64, 32)
        buf = bytearray(b"\xAA" * 256)
        sp.pack_into(buf, np.ones(shape, np.float16), p)
        out = np.frombuffer(bytes(buf), np.uint8)
        # positions outside the two fp16 elements keep 0xAA
        assert (out[4:] == 0xAA).all()

    def test_round_trip(self):
        shape = (2, 3, 4, 5)
        p = port(shape, 4 * 5 * 4, 5 * 4)
        dense = np.random.RandomState(0).rand(*shape).astype(np.float16)
        buf = bytearray(8192)
        sp.pack_into(buf, dense, p)
        np.testing.assert_array_equal(sp.unpack(bytes(buf), p), dense)

    def test_unpack_accepts_bytearray(self):
        shape = (1, 1, 2, 2)
        p = port(shape, 16, 8)
        buf = bytearray(128)
        sp.pack_into(buf, np.arange(4, dtype=np.float16).reshape(shape), p)
        np.testing.assert_array_equal(sp.unpack(buf, p), [[[[0, 1], [2, 3]]]])

    def test_fp32_rounds_to_fp16(self):
        shape = (1, 1, 1, 2)
        p = port(shape, 8, 8)
        buf = bytearray(64)
        # 0.1 has no exact fp16; nearest-even result must match numpy's cast
        sp.pack_into(buf, np.array([[[[0.1, 1e-5]]]], np.float32), p)
        np.testing.assert_array_equal(
            sp.unpack(bytes(buf), p),
            np.array([[[[0.1, 1e-5]]]], np.float32).astype(np.float16))

    def test_size_mismatch_refused(self):
        with pytest.raises(ValueError, match="takes"):
            sp.pack_into(bytearray(64), np.ones(3, np.float16),
                         port((1, 1, 1, 2), 8, 8))

    def test_buffer_too_small_refused(self):
        shape = (1, 2, 2, 2)
        with pytest.raises(ValueError, match="do not fit"):
            sp.pack_into(bytearray(4), np.ones(shape, np.float16),
                         port(shape, 16, 8))


class TestMemoryviewSlices:
    def test_pack_into_a_memoryview_slice_writes_only_the_slice(self):
        shape = (1, 1, 2, 2)
        p = port(shape, 16, 8)
        buf = bytearray(b"\xAA" * 256)
        sp.pack_into(memoryview(buf)[64:192],
                     np.arange(4, dtype=np.float16).reshape(shape), p)
        assert bytes(buf[:64]) == b"\xAA" * 64
        assert bytes(buf[192:]) == b"\xAA" * 64
        # pack_into writes only the strided positions (surface_pack.c: a
        # prepared buffer's padding is never touched), so the slice keeps
        # its original aa in every pad gap while each dense value lands
        # exactly where a whole-buffer pack puts it.
        whole = bytearray(128)
        sp.pack_into(whole, np.arange(4, dtype=np.float16).reshape(shape), p)
        want = bytearray(b"\xAA" * 128)
        n, c, h, w = shape
        plane, row = p["strides"][1], p["strides"][2]
        for i in range(n * c * h):
            off = (i // h) * plane + (i % h) * row
            want[off:off + w * 2] = whole[off:off + w * 2]
        assert bytes(buf[64:192]) == bytes(want)


def test_unpack_accepts_a_memoryview_slice():
    shape = (1, 1, 2, 2)
    p = port(shape, 16, 8)
    buf = bytearray(256)
    sp.pack_into(buf, np.arange(4, dtype=np.float16).reshape(shape), p)
    np.testing.assert_array_equal(
        sp.unpack(memoryview(bytes(buf))[0:256], p), [[[[0, 1], [2, 3]]]])
