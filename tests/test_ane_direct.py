#!/usr/bin/env python3
"""Host checks for tools/qwen4/ane_direct.py. No device, no libane.

Prog.exec must refuse a buffer smaller than the driver-reported surface
(__ane_src_size / __ane_dst_size) before any bytes move: the C layer
copies the full surface span, so an undersized numpy array would be
read or written past its end. The guard turns that into a ValueError.
"""

import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

with mock.patch("ctypes.CDLL"):
    import ane_direct  # noqa: E402


class _Buf:
    """Stand-in for a numpy array: a byte count and a data address."""

    def __init__(self, nbytes, data=0x1000):
        self.nbytes = nbytes
        self.ctypes = types.SimpleNamespace(data=data)


def _prog(sent, read):
    ane_direct._src_size = lambda nn, i: 4096
    ane_direct._dst_size = lambda nn, i: 4096
    ane_direct._send = lambda nn, data, i: sent.append((data, i))
    ane_direct._read = lambda nn, data, i: read.append((data, i))
    ane_direct._lib.ane_exec = lambda nn: 0
    prog = ane_direct.Prog.__new__(ane_direct.Prog)
    prog.nn = object()
    return prog


def _raises_value_error(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_undersized_input_rejected():
    sent, read = [], []
    prog = _prog(sent, read)
    _raises_value_error(lambda: prog.exec([_Buf(2048)], [_Buf(4096)]))
    assert sent == [] and read == []


def test_undersized_output_rejected():
    sent, read = [], []
    prog = _prog(sent, read)
    _raises_value_error(lambda: prog.exec([_Buf(4096)], [_Buf(2048)]))
    assert sent == [(0x1000, 0)] and read == []


def test_exact_and_oversized_buffers_pass():
    sent, read = [], []
    prog = _prog(sent, read)
    prog.exec([_Buf(4096, 0x11), _Buf(8192, 0x22)],
            [_Buf(4096, 0x33), _Buf(8192, 0x44)])
    assert sent == [(0x11, 0), (0x22, 1)]
    assert read == [(0x33, 0), (0x44, 1)]


def test_none_positions_skipped():
    sent, read = [], []
    prog = _prog(sent, read)
    prog.exec([None, _Buf(4096, 0x55)], [None])
    assert sent == [(0x55, 1)] and read == []


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("ANE_DIRECT_OK")
