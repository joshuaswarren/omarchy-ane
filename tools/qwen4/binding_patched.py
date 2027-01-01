"""The H13 64-byte-channel surface patch for the omarchy-ane Python binding.

The H13 anec header declares tensor surfaces as 6-tuple nchw (n, c, h, w, 64, 64):
each logical value's channel is 64 bytes (STRIDE fp16 words). The upstream
binding allocates the DENSE n*c*h*w byte count, under-allocating each surface
16x. This subclass allocates logical * 64 bytes per surface.

Value placement is DENSE (proven 2026-12-04 on device, boot receipts w7d +
persistent2): the values occupy the first `logical` halves of the surface and
the device reads/writes them densely - the 64-byte channel is the surface
STRIDE, not a per-value stride. Unpacking the output at stride 32 (an earlier
assumption) returns mostly padding zeros; the runner path only appeared to
verify stride-32 packing because ane-run-new normalizes input files before
DMA. Dense-in, dense-out verifies at the fp16 floor (maxdiff 3.9e-4 on
[512,512] fp16 matvec vs an f64 reference).
"""
import numpy as np
import ctypes
from ane import model as _AneModel

STRIDE = 32  # fp16 words per 64-byte channel

def _sparse_pack(values):
    # dense values in the first `logical` halves of a full-size surface
    values = np.asarray(values, dtype="<f2").reshape(-1)
    out = np.zeros(values.shape[0] * STRIDE, dtype="<f2")
    out[:values.shape[0]] = values
    return out.tobytes()

def _dense_unpack(buf, n):
    return np.frombuffer(bytes(buf), dtype="<f2")[:n].copy()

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
        # Persistent pack ring: one packed surface per src slot. Each
        # predict rewrites only the dense value region -- the channel
        # pad stays at the zero fill from allocation, so the bytes on
        # the wire are identical to a fresh _sparse_pack. pyane_send's
        # c_void_p slots take the buffers' addresses instead of a
        # 32x-inflated pack + tobytes() per call.
        self._in_bufs = [np.zeros(nbytes // 2, dtype="<f2")
                         for _logical, nbytes in self._in_meta]
        self._in_ptrs = [buf.ctypes.data for buf in self._in_bufs]

    def predict(self, inarrs):
        # The ring keeps every slot's pointer: a short (or long) input list
        # must raise before dispatch, as the old fixed-arity call did.
        if len(inarrs) != len(self._in_meta):
            raise ValueError(f"predict needs {len(self._in_meta)} inputs, "
                             f"got {len(inarrs)}")
        for arr, buf, (logical, _nbytes) in zip(
                inarrs, self._in_bufs, self._in_meta):
            vals = np.asarray(arr, dtype="<f2").reshape(-1)
            assert vals.shape[0] == logical
            buf[:logical] = vals
        self.driver.lib.pyane_send(self.handle, *self._in_ptrs, *self.inputs_pad)
        self.driver.lib.pyane_exec(self.handle)
        self.driver.lib.pyane_read(self.handle, *self.outputs, *self.outputs_pad)
        # frombuffer views the surface and [:logical] materializes the
        # dense region -- one copy, not bytes(buf)'s whole-surface copy
        # plus the dense copy.
        return [np.frombuffer(buf, dtype="<f2")[:logical].copy()
                for (logical, _b), buf in zip(self._out_meta, self.outputs)]
