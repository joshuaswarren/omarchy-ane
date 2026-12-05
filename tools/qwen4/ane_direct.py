#!/usr/bin/env python3
"""Direct ctypes binding to libane: ane-session without the stdio pipe.

One Prog per compiled .anec; a Prog stays loaded across exec() calls,
so a prefill block is two calls on the device with surface bytes moved
straight between numpy buffers and the driver -- no subprocess, no
pipe serialization of the ~5.5 MB/block surface traffic.

Build the shared object once:

    make -C libane libane.so

and point ANE_LIBANE at it when it lives elsewhere. The caller still
serializes device access with the flock on /var/tmp/ane-run.lock --
see block_direct.py for the pattern.
"""
import ctypes
import os
import time
from pathlib import Path

_LIB_PATH = os.environ.get(
    "ANE_LIBANE",
    str(Path(__file__).resolve().parents[2] / "libane" / "libane.so"))

_lib = ctypes.CDLL(_LIB_PATH)
_init = getattr(_lib, "__ane_init")
_free = getattr(_lib, "__ane_free")
_send = getattr(_lib, "__ane_send")
_read = getattr(_lib, "__ane_read")
_init.restype = ctypes.c_void_p
_init.argtypes = [ctypes.c_char_p, ctypes.c_int]
_free.argtypes = [ctypes.c_void_p]
_lib.ane_exec.argtypes = [ctypes.c_void_p]
_send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
_src_size = getattr(_lib, "__ane_src_size")
_dst_size = getattr(_lib, "__ane_dst_size")
_src_size.restype = ctypes.c_uint64
_src_size.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_dst_size.restype = ctypes.c_uint64
_dst_size.argtypes = [ctypes.c_void_p, ctypes.c_uint32]


class Prog:
    """A loaded .anec: __ane_init once, __ane_send/exec/__ane_read per call."""

    def __init__(self, anec, dev=0):
        self.nn = _init(str(anec).encode(), dev)
        if not self.nn:
            raise RuntimeError(f"ane_init failed on {anec}")

    def send(self, ins):
        for i, b in enumerate(ins):
            if b is not None:
                need = _src_size(self.nn, i)
                if b.nbytes < need:
                    raise ValueError(
                        f"input {i}: {b.nbytes} bytes, surface needs {need}")
                _send(self.nn, b.ctypes.data, i)

    def exec_only(self):
        """The ane_exec span alone, matching ane-session's exec_us."""
        t0 = time.perf_counter()
        if _lib.ane_exec(self.nn) < 0:
            raise RuntimeError("ane_exec failed")
        return time.perf_counter() - t0

    def read(self, outs):
        for i, b in enumerate(outs):
            if b is not None:
                need = _dst_size(self.nn, i)
                if b.nbytes < need:
                    raise ValueError(
                        f"output {i}: {b.nbytes} bytes, surface needs {need}")
                _read(self.nn, b.ctypes.data, i)

    def exec(self, ins, outs):
        """Run one eval; ins/outs are numpy arrays (or None) per dir
        position. Returns the device span in seconds -- the wall time
        around ane_exec alone, matching ane-session's exec_us stamp --
        so callers can keep surface staging out of device timing."""
        self.send(ins)
        dev = self.exec_only()
        self.read(outs)
        return dev

    def free(self):
        _free(self.nn)
        self.nn = None
