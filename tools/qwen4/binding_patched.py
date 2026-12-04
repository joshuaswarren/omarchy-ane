"""The H13 64-byte-channel sparse layout patch for the omarchy-ane Python binding.

The H13 anec header declares tensor surfaces as 6-tuple nchw (n, c, h, w, 64, 64):
each logical value sits in its own 64-byte channel (32 fp16 words, one at the
channel start, the rest padding). The upstream binding allocates and packs the
DENSE (n, c, h, w) layout, which under-allocates the surfaces 16x and misses
15 of every 16 values. This subclass implements the sparse channel packing.
"""
import numpy as np
import ctypes
from ane import model as _AneModel

STRIDE = 32  # fp16 words per 64-byte channel

def _sparse_pack(values):
    values = np.asarray(values, dtype="<f2").reshape(-1)
    out = np.zeros(values.shape[0] * STRIDE, dtype="<f2")
    out[:values.shape[0] * STRIDE:STRIDE] = values
    return out.tobytes()

def _sparse_unpack(buf, n):
    surface = np.frombuffer(bytes(buf), dtype="<f2")
    return surface[:n * STRIDE:STRIDE].copy()

class SparseChannelModel(_AneModel):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # per-tensor: (logical_n, sparse_bytes)
        self._in_meta = []
        for t in self.src_nchw:
            logical = int(t[1])
            self._in_meta.append((logical, logical * 64))
        self._out_meta = []
        for t in self.dst_nchw:
            logical = int(t[1])
            self._out_meta.append((logical, logical * 64))
        self.outputs = [ctypes.create_string_buffer(nbytes) for _n, nbytes in self._out_meta]

    def predict(self, inarrs):
        packed = []
        for arr, (logical, nbytes) in zip(inarrs, self._in_meta):
            vals = np.asarray(arr, dtype="<f2").reshape(-1)
            assert vals.shape[0] == logical
            packed.append(_sparse_pack(vals))
        self.driver.lib.pyane_send(self.handle, *packed, *self.inputs_pad)
        self.driver.lib.pyane_exec(self.handle)
        self.driver.lib.pyane_read(self.handle, *self.outputs, *self.outputs_pad)
        return [_sparse_unpack(bytes(buf), logical) for (logical, _b), buf in zip(self._out_meta, self.outputs)]
