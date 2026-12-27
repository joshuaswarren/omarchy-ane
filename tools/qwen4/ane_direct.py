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
import sys
import threading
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
_init_on = getattr(_lib, "__ane_init_on")
_init_on.restype = ctypes.c_void_p
_init_on.argtypes = [ctypes.c_char_p, ctypes.c_int]
_init_shift = getattr(_lib, "__ane_init_shift", None)
if _init_shift is not None:
    _init_shift.restype = ctypes.c_void_p
    _init_shift.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_uint32]
# An older libane.so has no ane_resident_group: then nothing is shared or
# linked and every program keeps its own fd.
_resident_group = getattr(_lib, "ane_resident_group", None)
if _resident_group is not None:
    _resident_group.restype = ctypes.c_int
    _resident_group.argtypes = [ctypes.POINTER(ctypes.c_void_p),
                                ctypes.c_uint32]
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

# struct ane_nn field offsets, pinned by libane/ane.h on the h18 line.
# struct anec starts after int fd, int fd_shared and the data pointer;
# every backend (ABI 1's file header, ABI 2/3 and H18's backend IO tables)
# projects its source/destination counts into those anec fields. chans[]
# are the driver-mapped tile channels; bind.src/dst[pos] pick the channel
# a dir-position rides. A view over chan.map lets the host write inputs /
# read outputs in place, skipping __ane_send/__ane_read.
_NN_SRC_COUNT = 16 + 32
_NN_DST_COUNT = 16 + 36
_NN_CHANS = 1720
_BO_SIZE = 32
_NN_BIND_SRC = 2776
_NN_BIND_DST = 2776 + 32


def _chan_map(nn, direction, pos):
    bind_off = _NN_BIND_SRC if direction == 0 else _NN_BIND_DST
    bdx = ctypes.c_uint8.from_address(nn + bind_off + pos).value
    if bdx >= 32:
        raise ValueError(f"bind {direction}:{pos} -> bad channel {bdx}")
    return ctypes.c_void_p.from_address(
        nn + _NN_CHANS + bdx * _BO_SIZE).value


def resident_enabled():
    """Programs that alternate on the ABI-1 (M1) driver can keep each
    other's buffers in the DART (libane ane_resident_link): the driver
    takes every buffer a job does not name out of the DART, so each switch
    remaps. Bit-exact. QWEN4_ANE_RESIDENT=0 keeps one fd per program and
    the per-job remap (the ABBA arm)."""
    return (_resident_group is not None
            and os.environ.get("QWEN4_ANE_RESIDENT", "1") != "0")


def link_resident(progs):
    """Link every pair of progs (all loaded on one fd, see Prog(share=)).
    Returns 0, or -ENOSPC when some pair did not fit the free tile slots
    (that pair keeps the remap). A no-op when resident_enabled() is false."""
    progs = list(progs)
    if not resident_enabled() or len(progs) < 2:
        return 0
    arr = (ctypes.c_void_p * len(progs))(*[p.nn for p in progs])
    return _resident_group(arr, len(progs))


# Default on; ANE_PIN_FAST=0 is the kill switch. Pin each submitting thread, once, to the CPUs of the cpufreq policies that share
# the highest cpuinfo_max_freq (the fast cluster; every tied policy). On the base M1 an unpinned submitter wakes on an efficiency
# core after an idle gap and a 190 ms burst finishes 6 to 11 percent later than a pinned one, output bit-identical
# (receipts/2026-12-17-ane-pin-burst-ab and 2026-12-17-ane-direct-pin-fast). The mask is the whole fast cluster and not one CPU:
# a single-CPU pin made session_prefill 13 percent slower on the M1 Max, where its main thread and the pool threads it starts
# afterwards (they inherit the mask) all shared one core (receipts/2026-12-17-ane-prefill-pin-ab). A no-op where every cpufreq
# policy has the same maximum or there is no cpufreq tree, and where the thread's affinity is already narrower than every CPU the
# cpufreq policies list (taskset, a cpuset, a caller's own pin). sched_setaffinity(0, ...) applies to the calling thread, and
# threads it starts afterwards inherit the mask.
def _pin_enabled(env):
    return env.get("ANE_PIN_FAST") != "0"


_PIN_FAST = _pin_enabled(os.environ)
_CPUFREQ = Path("/sys/devices/system/cpu/cpufreq")
_sched_setaffinity = getattr(os, "sched_setaffinity", None)
_sched_getaffinity = getattr(os, "sched_getaffinity", None)
_pin_state = threading.local()


def _fast_plan(root=None):
    """(every CPU of the cpufreq policies that share the highest cpuinfo_max_freq, every CPU the policies list), or None when the
    tree is missing or every policy has the same maximum (nothing to prefer)."""
    pols = []
    try:
        for p in sorted(Path(root or _CPUFREQ).glob("policy*")):
            pols.append((int((p / "cpuinfo_max_freq").read_text()),
                         [int(x) for x in (p / "related_cpus").read_text().split()]))
    except (OSError, ValueError):
        return None
    if len({f for f, _ in pols}) < 2:
        return None
    top = max(f for f, _ in pols)
    return {c for f, cpus in pols if f == top for c in cpus}, {c for _, cpus in pols for c in cpus}


def fast_cluster_cpus(root=None):
    """The CPUs _pin_fast_once pins to, or None when there is nothing to prefer."""
    plan = _fast_plan(root)
    return None if plan is None else plan[0]


def _pin_fast_once():
    if getattr(_pin_state, "done", False):
        return
    _pin_state.done = True
    plan = _fast_plan()
    if plan is None or _sched_setaffinity is None or _sched_getaffinity is None:
        return
    cpus, universe = plan
    if not universe <= set(_sched_getaffinity(0)):
        return
    try:
        _sched_setaffinity(0, cpus)
    except OSError as exc:
        print(f"ANE_PIN_FAST: could not pin to CPUs {sorted(cpus)}: {exc}", file=sys.stderr)


def colocate_fast_cpu():
    """Narrow the calling thread's mask to ONE CPU of the fast cluster (the lowest-numbered) and return it, or return None when
    nothing was done. For a consumer whose own threads hand work to each other: call it before starting them, they inherit the
    mask, and _pin_fast_once then leaves a narrowed mask alone. The S=128 block (session_wide_block.py) is +7.58 % on the base M1
    and +2.21 % on the M1 Max against the whole-cluster mask, all of it host gap, output bit-identical
    (receipts/2026-12-17-ane-pin-distinct-cpu). Not a process-wide default: the one-CPU pin made session_prefill 13 % slower on
    the M1 Max (receipts/2026-12-17-ane-prefill-pin-ab). ANE_BLOCK_COLOCATE=0 and ANE_PIN_FAST=0 turn it off; it does nothing
    where there is one CPU class or no cpufreq tree, or where the caller's mask is already narrower than every CPU the cpufreq
    policies list (taskset, a cpuset, a caller's own pin)."""
    if not _PIN_FAST or os.environ.get("ANE_BLOCK_COLOCATE") == "0":
        return None
    plan = _fast_plan()
    if plan is None or _sched_setaffinity is None or _sched_getaffinity is None:
        return None
    cpus, universe = plan
    if not universe <= set(_sched_getaffinity(0)):
        return None
    cpu = min(cpus)
    try:
        _sched_setaffinity(0, {cpu})
    except OSError as exc:
        print(f"ANE_PIN_FAST: could not pin to CPU {cpu}: {exc}", file=sys.stderr)
        return None
    return cpu


class Prog:
    """A loaded .anec: __ane_init once, __ane_send/exec/__ane_read per call.

    share: a Prog whose fd this one rides on (__ane_init_on), so the two can
    name each other's buffers; the shared Prog must be freed last."""

    def __init__(self, anec, dev=0, share=None, tile_shift=None):
        if tile_shift is not None:
            if share is not None:
                raise ValueError("tile_shift and share are not composable")
            if _init_shift is None:
                raise RuntimeError("libane.so has no __ane_init_shift")
            self.nn = _init_shift(str(anec).encode(), dev, tile_shift)
        elif share is not None and resident_enabled():
            # struct ane_nn begins with `int fd`
            fd = ctypes.c_int.from_address(share.nn).value
            self.nn = _init_on(str(anec).encode(), fd)
        else:
            self.nn = _init(str(anec).encode(), dev)
        if not self.nn:
            raise RuntimeError(f"ane_init failed on {anec}")

    def io_counts(self):
        """(source count, destination count) projected into nn->anec."""
        return (ctypes.c_uint32.from_address(self.nn + _NN_SRC_COUNT).value,
                ctypes.c_uint32.from_address(self.nn + _NN_DST_COUNT).value)

    def surface_sizes(self):
        """([source bytes], [destination bytes]) in libane position order."""
        src_count, dst_count = self.io_counts()
        if src_count > 32 or dst_count > 32:
            raise RuntimeError(
                f"implausible surface counts: {src_count} src, {dst_count} dst")
        return ([int(_src_size(self.nn, i)) for i in range(src_count)],
                [int(_dst_size(self.nn, i)) for i in range(dst_count)])

    def send(self, ins):
        for i, b in enumerate(ins):
            if b is not None:
                need = _src_size(self.nn, i)
                if b.nbytes < need:
                    raise ValueError(
                        f"input {i}: {b.nbytes} bytes, surface needs {need}")
                _send(self.nn, b.ctypes.data, i)

    def exec_blocking(self):
        """One blocking ane_exec, with no nested timing instrumentation."""
        if _PIN_FAST:
            _pin_fast_once()
        if _lib.ane_exec(self.nn) < 0:
            raise RuntimeError("ane_exec failed")

    def exec_only(self):
        """The ane_exec span alone, matching ane-session's exec_us."""
        if _PIN_FAST:
            _pin_fast_once()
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

    def src_view(self, pos, shape):
        """numpy fp16 view over this program's input surface at dir-0
        position pos. Raises ValueError when the surface's declared
        byte size differs from the logical tensor -- callers must fall
        back to send() staging in that case."""
        import numpy as np
        nbytes = _src_size(self.nn, pos)
        if int(np.prod(shape)) * 2 != nbytes:
            raise ValueError(
                f"src {pos}: surface {nbytes}B != shape {shape}")
        ptr = _chan_map(self.nn, 0, pos)
        if not ptr:
            raise ValueError(f"src {pos}: channel has no host map")
        return np.ndarray(
            shape, "<f2",
            buffer=(ctypes.c_char * nbytes).from_address(ptr))

    def dst_view(self, pos, shape):
        """numpy fp16 view over this program's output surface; same
        contract as src_view."""
        import numpy as np
        nbytes = _dst_size(self.nn, pos)
        if int(np.prod(shape)) * 2 != nbytes:
            raise ValueError(
                f"dst {pos}: surface {nbytes}B != shape {shape}")
        ptr = _chan_map(self.nn, 1, pos)
        if not ptr:
            raise ValueError(f"dst {pos}: channel has no host map")
        return np.ndarray(
            shape, "<f2",
            buffer=(ctypes.c_char * nbytes).from_address(ptr))

    def free(self):
        _free(self.nn)
        self.nn = None


class SubmitWorker:
    """One Prog + one worker thread: submit() issues the blocking
    ane_exec ioctl off the caller's thread, done.set() fires when the
    kernel returns. On the ABI-1 surface concurrent exec ioctls queue
    in the driver and serialize on the engine, so a worker submitted
    ahead of host-side work keeps the device fed while the host works
    (SUBMIT_SYNC's out-fence is already-signaled on return here, so
    threads are the only async submit mechanism ABI 1 has). Two
    workers on double-buffered instances of the same .anec let a loop
    pipeline blocks: submit gu_{i+1} while bridging block i."""

    def __init__(self, anec, share=None):
        self.prog = Prog(anec, share=share)
        self.done = threading.Event()
        self.done.set()  # never-submitted: wait() returns a 0.0 span
        self._go = threading.Event()
        self.dev = 0.0
        self.err = None
        self._run = True
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def _loop(self):
        while self._run:
            self._go.wait()
            self._go.clear()
            if not self._run:
                return
            try:
                self.dev = self.prog.exec_only()
            except Exception as e:
                self.err = e
            self.done.set()

    def submit(self):
        self.done.clear()
        self._go.set()

    def wait(self):
        self.done.wait()
        if self.err is not None:
            raise self.err
        return self.dev

    def free(self):
        self._run = False
        self._go.set()
        self._th.join()  # let an in-flight exec return before _free
        self.prog.free()
