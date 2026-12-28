#!/usr/bin/env python3
"""SparseChannelModel's persistent pack ring must put the same bytes on
the wire as the retired _sparse_pack + tobytes() loop, and hand back
the same dense outputs as _dense_unpack -- without the per-call
32x-inflated allocation."""

import ctypes
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))
# The vendored binding pulls in `construct` for the anec header struct;
# the ring lives in SparseChannelModel alone, so a stub base is enough.
sys.modules.setdefault("ane", types.SimpleNamespace(model=object))
import binding_patched as bp

STRIDE = 32


class FakeLib:
    """pyane_* stand-in: records send args, fills read surfaces."""

    def __init__(self, out_patterns=()):
        self.sent = []
        self.out_patterns = list(out_patterns)

    def pyane_send(self, handle, *ptrs):
        self.sent.append(tuple(ptrs))

    def pyane_exec(self, handle):
        return 0

    def pyane_read(self, handle, *outs):
        for i, buf in enumerate(outs):
            if i < len(self.out_patterns):
                ctypes.memmove(buf, self.out_patterns[i],
                               len(self.out_patterns[i]))


def make_model(n_src=1, in_logicals=(512,), out_logicals=(512, 128)):
    m = object.__new__(bp.SparseChannelModel)
    m.driver = types.SimpleNamespace(lib=FakeLib())
    m.handle = 0
    m.src_nchw = ([(1, lo, 1, 1, 64, 64) for lo in in_logicals]
                  if len(in_logicals) == n_src else
                  [(1, in_logicals[0], 1, 1, 64, 64)] * n_src)
    m.dst_nchw = [(1, lo, 1, 1, 64, 64) for lo in out_logicals]
    m._in_meta = [(int(t[1]), int(t[1]) * 64) for t in m.src_nchw]
    m._out_meta = [(int(t[1]), int(t[1]) * 64) for t in m.dst_nchw]
    m.outputs = [ctypes.create_string_buffer(nb)
                 for _l, nb in m._out_meta]
    m._in_bufs = [np.zeros(nb // 2, dtype="<f2") for _l, nb in m._in_meta]
    m._in_ptrs = [b.ctypes.data for b in m._in_bufs]
    m.inputs_pad = [b""] * (0x20 - len(m.src_nchw))
    m.outputs_pad = [b""] * (0x20 - len(m.dst_nchw))
    return m


def wire_bytes(ptr, nbytes):
    return ctypes.string_at(ptr, nbytes) if isinstance(ptr, int) \
        else bytes(ptr)


def test_send_payload_matches_sparse_pack_byte_for_byte():
    rng = np.random.default_rng(1)
    m = make_model(in_logicals=(512,))
    vals = rng.uniform(-2, 2, 512).astype(np.float16)
    m.predict([vals])
    (ptr,) = [a for a in m.driver.lib.sent[-1] if a != b""]
    got = wire_bytes(ptr, 512 * 64)
    assert got == bp._sparse_pack(vals)


def test_ring_rewrites_values_and_keeps_zero_pad():
    rng = np.random.default_rng(2)
    m = make_model(in_logicals=(512,))
    for _ in range(3):
        vals = rng.uniform(-1, 1, 512).astype(np.float16)
        m.predict([vals])
        (ptr,) = [a for a in m.driver.lib.sent[-1] if a != b""]
        got = wire_bytes(ptr, 512 * 64)
        # dense region carries this predict's values ...
        assert got[:1024] == vals.tobytes()
        # ... and the channel pad is still the allocation's zero fill
        assert got[1024:] == b"\0" * (512 * 64 - 1024)
        assert got == bp._sparse_pack(vals)


def test_multiple_src_slots_pack_in_order():
    rng = np.random.default_rng(3)
    m = make_model(n_src=3, in_logicals=(512, 256, 128))
    xs = [rng.uniform(-1, 1, lo).astype(np.float16)
          for lo in (512, 256, 128)]
    m.predict(xs)
    sent = [a for a in m.driver.lib.sent[-1] if a != b""]
    assert len(sent) == 3
    for ptr, x in zip(sent, xs):
        assert wire_bytes(ptr, len(x) * 64) == bp._sparse_pack(x)


def test_dense_outputs_match_dense_unpack():
    rng = np.random.default_rng(4)
    pats = []
    for lo in (512, 128):
        pats.append(rng.uniform(-1, 1, lo * STRIDE).astype("<f2").tobytes())
    m = make_model()
    m.driver.lib = FakeLib(pats)
    outs = m.predict([np.zeros(512, np.float16)])
    assert len(outs) == 2
    for i, (lo, _b) in enumerate(m._out_meta):
        want = bp._dense_unpack(pats[i], lo)
        np.testing.assert_array_equal(outs[i], want)


def test_returned_outputs_are_owned_copies():
    m = make_model()
    pats = [np.full(lo * STRIDE, 1.5, "<f2").tobytes()
            for lo, _b in m._out_meta]
    m.driver.lib = FakeLib(pats)
    first = m.predict([np.zeros(512, np.float16)])
    first[0][:] = 9.0  # must not scribble on the surface
    second = m.predict([np.zeros(512, np.float16)])
    assert second[0][0] == np.float16(1.5)


def test_wrong_input_size_still_raises():
    m = make_model(in_logicals=(512,))
    with pytest.raises(AssertionError):
        m.predict([np.zeros(256, np.float16)])
    with pytest.raises(AssertionError):
        m.predict([np.zeros(512 * 2, np.float16)])
