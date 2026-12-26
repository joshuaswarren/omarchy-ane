#!/usr/bin/env python3
"""Regression test for SparseChannelModel's persistent pack ring: a
predict call with too few (or too many) input arrays must raise before
any driver send, as the old fixed-arity ctypes call did. Without the
guard the ring reuses the previous call's stale input pointers.

Run: python3 tools/qwen4/test_binding_patched_ring.py
"""
import ctypes
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import binding_patched as bp


class _Lib:
    def __init__(self):
        self.sends = 0
        self.execs = 0

    def pyane_send(self, *a):
        self.sends += 1

    def pyane_exec(self, *a):
        self.execs += 1

    def pyane_read(self, *a):
        pass


class _Driver:
    def __init__(self):
        self.lib = _Lib()


def make_model(n_in=2, n_out=1, logical=4):
    m = bp.SparseChannelModel.__new__(bp.SparseChannelModel)
    m._in_meta = [(logical, logical * 64)] * n_in
    m._out_meta = [(logical, logical * 64)] * n_out
    m.outputs = [ctypes.create_string_buffer(n) for _l, n in m._out_meta]
    m._in_bufs = [np.zeros(n // 2, dtype="<f2") for _l, n in m._in_meta]
    m._in_ptrs = [b.ctypes.data for b in m._in_bufs]
    m.driver = _Driver()
    m.handle = 1
    m.inputs_pad = []
    m.outputs_pad = []
    return m


FAILS = []


def check(name, cond):
    print(("ok  " if cond else "FAIL") + " " + name)
    if not cond:
        FAILS.append(name)


m = make_model()
# A good two-input predict dispatches once.
m.predict([np.zeros(4, "<f2"), np.zeros(4, "<f2")])
check("two-input predict sends once", m.driver.lib.sends == 1)

# A short list must not dispatch with the stale second slot.
try:
    m.predict([np.zeros(4, "<f2")])
except ValueError:
    check("short input list raises ValueError", True)
else:
    check("short input list raises ValueError", False)
check("short input list sends nothing", m.driver.lib.sends == 1)

# A long list is the same fixed-arity violation.
try:
    m.predict([np.zeros(4, "<f2")] * 3)
except ValueError:
    check("long input list raises ValueError", True)
else:
    check("long input list raises ValueError", False)
check("long input list sends nothing", m.driver.lib.sends == 1)

# The ring still works after the refused calls.
m.predict([np.zeros(4, "<f2"), np.zeros(4, "<f2")])
check("predict recovers after refused calls", m.driver.lib.sends == 2)

print("%d failures" % len(FAILS))
sys.exit(bool(FAILS))
