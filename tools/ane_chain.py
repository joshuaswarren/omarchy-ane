#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Multi-program H18 chain runner over resident ANE sessions.

Runs a chain spec of ANEP programs on one or two resident engines:
every program is retained once and stays resident across its steps, and
the steps issue CALL_MULTI_IO in order, with each step's output surface
bytes handed to the next step's input surface (the resident ABI moves
payloads through userspace; there is no surface alias). Steps on
different engines overlap; a step waits for the steps that produced its
inputs.

Residency is bounded by hardware: an engine's IOVA window repeats every
16 retained programs, so each engine holds at most ANE_H18_RES_SLOTS
handles, and two programs that request the same (bufs, text, kern)
IOVAs - one "slot class" - can never co-reside: a colliding retain is
refused EINVAL and EINVAL'd stream binds wedge the domain. The runner
keeps per-engine LRU slot tables; a retain evicts any resident of the
incoming program's class first, then the least-recently-called program
when the table is full (always free, then retain - a freed slot must not
coexist with the incoming program's IOVA). "resident_slots" in the spec
overrides the cap for targets with a different bound.

The spec key "eviction" picks the overflow policy: "lru" (default) is
the pure oldest-first victim choice above; "opt" reads the spec's own
step order as a residency plan - at an overflow it frees the resident
whose next planned use is farthest out (a never-used-again resident
first), and on an engine naming more distinct programs than the slot
cap it submits each program's FREE on a worker right after its last
use, so the ~25 ms free ioctl overlaps the engine's later calls and
producer waits instead of sitting on a retain's path. On a strictly
serial chain the freed time is conserved either way; "opt" helps plans
with slack. "recurrent" uses farthest next use across the end of the
spec and back into its next lap, and never prefrees at lap boundaries.
Use it for repeated static schedules with --runs; it keeps imminent
programs resident under slot pressure. This retains program handles,
not a guarantee about physical weight placement in SRAM.

A step's "engine" field pins it; a step without one runs on its
program's shard slot: crc32(program_name) % len(engines), nudged to the
next free engine when another program of the same slot class already
lives there - each program gets a stable home engine and class siblings
spread across engines, so MoE-style expert sets shard by default. When
every engine already holds the class, the program falls back to its
hash home and the forced class eviction above keeps the run correct.
A single-engine spec is unchanged: everything lands on engine 0.

A step's "engine" may also be the string "pool": pool steps join one
pull queue that every spec engine feeds from, so a run of independent
calls splits work-conservingly instead of by static list - the faster
engine simply does more jobs and the tail is at most one job. A pool
step may consume another step's output: the feed hands out indices in
order and every producer sits earlier, so the pulling engine holds the
consumer back until its producers finish - waiting only once the feed
drains, and never under the engine's step lock.

A step with no "inputs" uses the embedded call (ASCII "call" on
debugfs, CALL_ONE ioctl on an accel node) instead: the program runs on
its embedded ANEP buffers and returns the digest only - that is the
standalone benchmark mode for packs built with --input. Steps that feed
another step must list explicit output surfaces; the handoff needs the
bytes back in userspace.

Spec (JSON):

    {
      "engines": ["/sys/kernel/debug/ane/resident", ...]
                 or ["/dev/accel/accel0", "/dev/accel/accel1"],
      "programs": {"sq": {"file": "sq.anep", "bufs": "0x30000000",
                          "text": "0x30008000", "text_const": "0x140",
                          "kern": "0x30060000", "kern_slot": 1}, ...},
      "data": {"x": {"file": "x.bin"} | {"hex": "0011..."}},
      "steps": [{"engine": 0, "program": "sq",
                 "inputs": {"5": "x"}, "outputs": {"4": "sq_out"}}, ...],
      "emit": {"sq_out": "sq_out.bin"}
    }

Layout fields default to the emitter's own link layout, derived from
the pack: bufs=0x30000000 with io surfaces laddered by aligned size,
text at the ladder end, kern right behind the text mapping,
text_const=0 for section 3 with embedded constants and 0x140 otherwise.
kern_slot defaults to 1 when section 2 holds bytes behind the 0x4000 const window.
"""

import argparse
import concurrent.futures
import errno
import fcntl
import json
import math
import os
import queue
import struct
import sys
import threading
import time
import zlib
from bisect import bisect_right
from pathlib import Path

ANE_H18_RES_ABI_VERSION = 1
ANE_H18_IOC_CALL_IO = 0xC0504801
ANE_H18_IOC_CALL_MULTI_IO = 0xC1304802
ANE_H18_RES_MAX_USER_IO = 8
_PLANS_MAX = 64

# Measured bound: an engine's resident IOVA window repeats every 16
# retained programs, so residency is capped at 16 slots per engine.
ANE_H18_RES_SLOTS = 16
# ane_h18_main.c ANE_H18_RES_CALLM_MAX: the most distinct programs one
# callm verb submits in one batch.
ANE_H18_RES_CALLM_MAX = 16


class _SessionKeepAlive:
    """Idle ping for one resident session: while armed, a daemon thread
    re-issues the armed handle's call() whenever the session has had no
    call for `period` seconds. An engine left idle past its wake
    threshold (about 3 ms on the M6 build measured in
    receipts/2026-12-18-m6-dual-ane-first-call-stall-fresh-boot) answers
    its next call roughly 0.6 to 1.5 ms late in wall time; a burst that
    follows an idle gap pays the stall on its first call. Keeping the
    engine warm moves that wake cost off the critical path.

    The ping is a plain call of a caller-chosen handle: it runs the
    program's embedded inputs, writes the program's own output BOs, and
    is idempotent against chain surfaces (call() returns no surface
    bytes). Any error auto-disarms: a dead engine or a freed handle
    must not spin a daemon. Opt-in only - arming burns device cycles
    while the engine would otherwise idle."""

    def __init__(self, session):
        self._s = session
        self._cv = threading.Condition()
        self._handle = None
        self._period = None
        self._thread = None
        self._stop = False
        self.pings = 0
        self.error = None

    @staticmethod
    def _validate_period(period):
        try:
            valid = math.isfinite(period) and period > 0
        except TypeError:
            valid = False
        if not valid:
            raise ValueError(
                "keep-alive period must be a finite number > 0 s (got %r)"
                % (period,))

    def arm(self, handle, period):
        self._validate_period(period)
        with self._cv:
            self._handle = handle
            self._period = period
            self.error = None
            if self._thread is None or not self._thread.is_alive():
                self._stop = False
                self._thread = threading.Thread(target=self._loop,
                                                daemon=True)
                self._thread.start()
            self._cv.notify_all()

    def disarm(self):
        with self._cv:
            self._handle = None
            self._cv.notify_all()

    def _join_thread(self, thread):
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        with self._cv:
            if self._thread is thread:
                self._thread = None

    def close(self):
        """Stop and join the daemon thread. Idempotent; callers that
        close a device fd or free the armed handle must call this first
        so no ping can touch the closed fd or freed handle."""
        with self._cv:
            self._handle = None
            self._stop = True
            self._cv.notify_all()
            thread = self._thread
        self._join_thread(thread)

    stop = close

    def stop_if_handle(self, handle):
        """Stop and join when `handle` is the armed handle. Returns True
        if this call stopped the thread."""
        with self._cv:
            if self._handle != handle:
                return False
            self._handle = None
            self._stop = True
            self._cv.notify_all()
            thread = self._thread
        self._join_thread(thread)
        return True

    def _loop(self):
        while True:
            with self._cv:
                if self._stop:
                    return
                handle, period = self._handle, self._period
                if handle is None:
                    self._cv.wait()
                    continue
                idle_s = (time.monotonic_ns()
                          - self._s._last_call_ns) / 1e9
                wait_s = period - idle_s
                if wait_s > 0:
                    self._cv.wait(timeout=wait_s)
                    continue
            try:
                self._s._keepalive_ping(handle)
            except Exception as exc:
                with self._cv:
                    self.error = exc
                    if self._handle == handle:
                        self._handle = None
            else:
                self.pings += 1

# DRM driver-private ioctls on /dev/accel/accelN (ioctl base 'd',
# DRM_COMMAND_BASE + n): the same retain/call/free/call_io protocol the
# debugfs session speaks in ASCII. Per-engine sessions - the debugfs
# resident node is globally exclusive, the accel nodes are not.
def _drm_iowr(nr, size):
    # Driver-private ioctls are numbered DRM_COMMAND_BASE(0x40) + nr.
    return 0xC0000000 | (size << 16) | 0x64 << 8 | 0x40 | nr


# struct ane_h18_res_* sizes per ane/h18/ane_h18_res_uapi.h.
DRM_IOCTL_ACCEL_CALL_IO = _drm_iowr(0x00, 72)
DRM_IOCTL_ACCEL_CALL_MULTI_IO = _drm_iowr(0x01, 304)
DRM_IOCTL_ACCEL_RETAIN = _drm_iowr(0x02, 128)
DRM_IOCTL_ACCEL_CALL_ONE = _drm_iowr(0x03, 40)
DRM_IOCTL_ACCEL_FREE = _drm_iowr(0x04, 40)
DRM_IOCTL_ACCEL_RETAIN_MEM = _drm_iowr(0x05, 80)
DRM_IOCTL_ACCEL_CALLM = _drm_iowr(0x06, 168)

ONE_REQ = "<IIQQQQ"
RETAIN_REQ = "<IIQQQQII64sQQ"
RETAIN_MEM_REQ = "<IIQQQQIIQQQQ"
assert struct.calcsize(ONE_REQ) == 40
assert struct.calcsize(RETAIN_REQ) == 128
assert struct.calcsize(RETAIN_MEM_REQ) == 80

ANEP_MAGIC = 0x50454E41
CONST_BYTES = 0x4000

MULTI_REQ = "<IIQII" + "IIQ" * ANE_H18_RES_MAX_USER_IO * 2 + "QQII"
assert struct.calcsize(MULTI_REQ) == 304

# struct ane_h18_res_call_multi_io flags: ANE_H18_RES_CALL_F_NODIGEST
# skips the kernel's FNV-1a pass over the whole output surface - the
# single largest per-call host cost on big tiles. digest comes back 0;
# callers that only move bytes (the shexp layer bench) opt in, callers
# that read digest as a check keep flags=0.
CALL_F_NODIGEST = 0x1

# struct ane_h18_res_callm_io: version, flags, n, reserved0, then
# ANE_H18_RES_CALLM_MAX handles, then latency_ns, digest, done, reserved1.
CALLM_REQ = "<IIII" + "Q" * ANE_H18_RES_CALLM_MAX + "QQII"
assert struct.calcsize(CALLM_REQ) == 168


class ChainError(Exception):
    pass


# The limits the driver's ane_h18_prog_parse enforces (ane/h18/ane_h18.h); the
# reader refuses here what the kernel would refuse at retain, so a bad pack
# fails once with a named reason instead of as an -EINVAL from the ioctl.
ANEP_MAX_SECS = 9
ANEP_MAX_IO = 16
ANEP_MAX_BUF = 0xa000000
ANEP_MAX_BYTES = 0x28000000
ANEP_PREFIX_BYTES = 0x20 * (1 + ANEP_MAX_SECS + ANEP_MAX_IO)


def _overlap(a_off, a_size, b_off, b_size):
    return a_off < b_off + b_size and b_off < a_off + a_size


class _Sections(list):
    """Keep the descriptor triples and the content check, not the pack bytes."""
    inline_const = False


def _has_inline_const(secs, read_at):
    by_id = {sid: (size, off) for sid, size, off in secs}
    size, text = by_id.get(3, (0, 0))
    window, const = by_id.get(2, (0, 0))
    td_size, td = by_id.get(7, (0, 0))
    if size <= CONST_BYTES or window < CONST_BYTES or td_size < 0x24:
        return False
    # Even a matching (e.g. all-zero) tail must lie outside the commands.
    stream = read_at(td + 0x20, 4)
    start = size - CONST_BYTES
    if len(stream) != 4 or int.from_bytes(stream, "little") > start:
        return False
    expected = read_at(const, CONST_BYTES)
    return len(expected) == CONST_BYTES and read_at(text + start, CONST_BYTES) == expected


def parse_anep(data):
    """(sections, ios): sections [(id, size, off)], ios [(id, dir, size,
    data_off, data_size)].

    Checks the same structure the driver checks before it allocates anything
    (ane_h18_prog_parse): the tables fit, every section and every buffer's
    initial data lies inside the file, no two sections, no buffer's data and
    no two buffers' data share a byte, a zero filled buffer carries a zero
    data offset, ids are unique and in range, and the sizes are within the
    driver's limits. Raises ChainError naming the first rule broken."""
    return _parse_anep(data, len(data), lambda off, n: data[off:off + n])


def read_anep_metadata(path):
    """Read the tables and, for large text, verify the two constant windows."""
    with open(path, "rb", buffering=0) as file:
        prefix = file.read(ANEP_PREFIX_BYTES)
        file_size = os.fstat(file.fileno()).st_size
        return _parse_anep(prefix, file_size, lambda off, n: os.pread(file.fileno(), n, off))


def _parse_anep(data, file_size, read_at):
    if len(data) < 0x20:
        raise ChainError("pack shorter than its header")
    magic, _version, nsec, nio = struct.unpack_from("<IIII", data, 0)
    fsize = struct.unpack_from("<Q", data, 16)[0]
    if magic != ANEP_MAGIC:
        raise ChainError("not an ANEP file")
    if fsize != file_size:
        raise ChainError("header size %d != file size %d" % (fsize, file_size))
    if not 1 <= nsec <= ANEP_MAX_SECS or not 1 <= nio <= ANEP_MAX_IO:
        raise ChainError("section or buffer count out of range: %d, %d" % (nsec, nio))
    pos = 0x20 + (nsec + nio) * 0x20
    if pos > len(data):
        raise ChainError("the record tables do not fit in the file")
    secs, ios = _Sections(), []
    total = 0
    for i in range(nsec):
        r = 0x20 + i * 0x20
        sid, = struct.unpack_from("<I", data, r)
        size, off = struct.unpack_from("<QQ", data, r + 8)
        if not 1 <= sid <= ANEP_MAX_SECS or not size or size > ANEP_MAX_BUF \
                or off % 16 or off < pos or off + size > file_size:
            raise ChainError("a section record is out of range")
        if any(s[0] == sid for s in secs):
            raise ChainError("two sections with the same id")
        if any(_overlap(off, size, s[2], s[1]) for s in secs):
            raise ChainError("two sections overlap")
        secs.append((sid, size, off))
        total += size
    for i in range(nio):
        r = 0x20 + (nsec + i) * 0x20
        bid, dirn = struct.unpack_from("<II", data, r)
        size, doff, dsize = struct.unpack_from("<QQQ", data, r + 8)
        if dirn > 2 or not size or size > ANEP_MAX_BUF or dsize > size \
                or (dsize and (doff < pos or doff + dsize > file_size)) \
                or (not dsize and doff):
            raise ChainError("a buffer record is out of range")
        if any(b[0] == bid for b in ios):
            raise ChainError("two buffers with the same id")
        if dsize and any(_overlap(doff, dsize, s[2], s[1]) for s in secs):
            raise ChainError("a buffer's initial data overlaps a section")
        if dsize and any(b[4] and _overlap(doff, dsize, b[3], b[4]) for b in ios):
            raise ChainError("two buffers' initial data overlap")
        ios.append((bid, dirn, size, doff, dsize))
        total += size
    if total > ANEP_MAX_BYTES:
        raise ChainError("the buffers together are over the limit")
    secs.inline_const = _has_inline_const(secs, read_at)
    return secs, ios


def _anep_unembed(blob, surfaces=None):
    """Zero (doff, dsize) of embedded input records the caller binds
    over: the bound-call ABI EINVALs only on surfaces the request
    actually names (ane_h18_res_resolve), and EINVAL'd binds wedge the
    domain (toxic-bind rule in the fixture NOTES). Unbound embedded
    inputs stay intact so the program's real input still reaches the
    unit. surfaces=None un-embeds every input record; an iterable
    selects surface ids. Returns the patched record count; a malformed
    blob is left for the driver's own parse to reject."""
    try:
        _secs, ios = parse_anep(bytes(blob))
    except ChainError:
        return 0
    patched = 0
    _magic, _ver, nsec, nio = struct.unpack_from("<IIII", blob, 0)
    for i, (bid, dirn, _size, doff, dsize) in enumerate(ios):
        if dirn == 0 and dsize and (surfaces is None or bid in surfaces):
            rec = 0x20 + (nsec + i) * 0x20
            struct.pack_into("<QQ", blob, rec + 16, 0, 0)
            patched += 1
    return patched


class _ResidentSession:
    _multi_ioctl: int

    def __init__(self, path, dev=None):
        self.path = path
        self.dev = dev or OsDev()
        self.fd = None
        # Keep debugfs write/reply pairs and reusable ioctl plans under the
        # same lock. Free holds it across the command and plan eviction.
        self._call_lock = threading.RLock()
        self._last_call_ns = 0
        self._keepalive = _SessionKeepAlive(self)
        self._plans = {}

    def open(self):
        self.fd = self.dev.open(self.path, os.O_RDWR)
        return self

    def close(self):
        self._keepalive.close()
        with self._call_lock:
            if self.fd is not None:
                self.dev.close(self.fd)
                self.fd = None
            self._plans.clear()

    def call_multi(self, handle, inputs, outputs, flags=0, *, bucket_bytes=None,
                   copy_outputs=True):
        """Optionally round cached surface sizes to bucket_bytes, not wire lengths.
        With copy_outputs=False the driver still writes every output, but
        return (latency_ns, digest, []) without snapshotting the buffers."""
        with self._call_lock:
            args = (self.dev, self.fd, self._multi_ioctl, handle, inputs, outputs, self._plans)
            try:
                out = _call_multi_io(*args, flags=flags, bucket_bytes=bucket_bytes,
                                     copy_outputs=copy_outputs)
            except OSError as exc:
                if exc.errno != errno.EINVAL or flags != CALL_F_NODIGEST:
                    raise
                # Older drivers reject NODIGEST. Retry once with a fresh plan.
                out = _call_multi_io(*args, bucket_bytes=bucket_bytes,
                                     copy_outputs=copy_outputs)
            self._last_call_ns = time.monotonic_ns()
            return out

    def arm_keepalive(self, handle, period_s):
        """Re-issue call(handle) whenever the session idles past
        period_s, so the engine never reaches its post-idle slow first
        call. Opt-in: the pings are real device work."""
        self._keepalive.arm(handle, period_s)

    def disarm_keepalive(self):
        self._keepalive.disarm()

    @property
    def keepalive(self):
        return self._keepalive


class Resident(_ResidentSession):
    """One resident debugfs session (one ANE engine)."""

    _multi_ioctl = ANE_H18_IOC_CALL_MULTI_IO

    def _cmd(self, text):
        with self._call_lock:
            self.dev.write(self.fd, text.encode() + b"\n")
            reply = self.dev.read(self.fd, 256)
            if not reply or not reply.endswith(b"\n"):
                raise ChainError("malformed resident reply %r" % reply)
            return reply[:-1].decode()

    def _keepalive_ping(self, handle):
        self.call(handle)

    def retain(self, name, bufs, text, text_const, kern, kern_slot):
        reply = self._cmd("retain %s %x %x %x %x %u"
                          % (name, bufs, text, text_const, kern, kern_slot))
        if len(reply) != 16:
            raise ChainError("retain %s: bad handle %r" % (name, reply))
        return int(reply, 16)

    def call(self, handle):
        reply = self._cmd("call %016x" % handle)
        fields = dict(kv.split("=") for kv in reply.split())
        self._last_call_ns = time.monotonic_ns()
        return int(fields["ns"]), int(fields["digest"], 16)

    def callm(self, handles):
        """One PROCEDURE_CALL per handle submitted back to back, all
        finishes drained in one wait: the firmware queues the batch so
        the per-call doorbell + wait drops out after the first submit.
        Needs a kernel with the callm verb (ane_h18 75a4a40b); older
        drivers fail the write with EINVAL. Calls run with each slot's
        device-bound surfaces, so caller data flow rides LINK borrows,
        not per-call buffers. Returns (ns, digest_xor, n_submitted)."""
        if not 1 <= len(handles) <= ANE_H18_RES_CALLM_MAX:
            raise ChainError("callm needs 1..%d handles"
                             % ANE_H18_RES_CALLM_MAX)
        reply = self._cmd("callm " + " ".join("%016x" % h
                                              for h in handles))
        fields = dict(kv.split("=") for kv in reply.split())
        self._last_call_ns = time.monotonic_ns()
        return (int(fields["ns"]), int(fields["digest"], 16),
                int(fields["n"]))

    def free(self, handle):
        self._keepalive.stop_if_handle(handle)
        with self._call_lock:
            reply = self._cmd("free %016x" % handle)
            if reply != "ok":
                raise ChainError("free: %r" % reply)
            _evict_call_multi_plans(self._plans, handle)


class AccelResident(_ResidentSession):
    """One resident session on a /dev/accel/accelN node - the same
    retain/call/free/call_multi protocol as the debugfs session but over
    binary DRM ioctls. Per-engine: accel0 and accel1 are independent
    sessions, which is what makes dual-ANE sharding possible on hosts
    where the debugfs resident node is globally exclusive."""

    _multi_ioctl = DRM_IOCTL_ACCEL_CALL_MULTI_IO

    def _keepalive_ping(self, handle):
        self.call(handle)

    def _one(self, nr, handle):
        req = bytearray(struct.pack(ONE_REQ, ANE_H18_RES_ABI_VERSION, 0,
                                    handle, 0, 0, 0))
        with self._call_lock:
            self.dev.ioctl(self.fd, nr, req)
        return req

    def retain(self, name, bufs, text, text_const, kern, kern_slot):
        """RETAIN by firmware basename - the pack must be staged under
        /lib/firmware. Prefer retain_mem when the blob is at hand."""
        if len(name.encode()) >= 64:
            raise ChainError("retain name %r longer than 63 bytes" % name)
        req = bytearray(struct.pack(RETAIN_REQ, ANE_H18_RES_ABI_VERSION, 0,
                                    bufs, text, kern, 0, text_const,
                                    kern_slot, name.encode(), 0, 0))
        with self._call_lock:
            self.dev.ioctl(self.fd, DRM_IOCTL_ACCEL_RETAIN, req)
        handle = struct.unpack_from("<Q", req, 32)[0]
        if not handle:
            raise ChainError("retain %s: zero handle" % name)
        return handle

    def retain_mem(self, blob, bufs, text, text_const, kern, kern_slot,
                   unembed_inputs=True):
        """RETAIN_MEM straight from the pack bytes - no /lib/firmware
        staging, but the program's task descriptors choose engine DMA
        addresses so the kernel wants CAP_SYS_ADMIN (-EPERM).
        unembed_inputs selects the embedded input records to un-embed:
        True un-embeds all, an iterable only the named surface ids,
        falsy keeps every record. The bound-call ABI EINVALs only on
        surfaces the request names; the embedded CALL_ONE needs them
        intact to feed the program's real input."""
        blob = bytearray(blob)
        if unembed_inputs is True:
            _anep_unembed(blob)
        elif unembed_inputs:
            _anep_unembed(blob, set(unembed_inputs))
        req = bytearray(struct.pack(RETAIN_MEM_REQ,
                                    ANE_H18_RES_ABI_VERSION, 0,
                                    bufs, text, kern, 0, text_const,
                                    kern_slot, self.dev.pin(blob),
                                    len(blob), 0, 0))
        with self._call_lock:
            self.dev.ioctl(self.fd, DRM_IOCTL_ACCEL_RETAIN_MEM, req)
        handle = struct.unpack_from("<Q", req, 32)[0]
        if not handle:
            raise ChainError("retain_mem: zero handle")
        return handle

    def call(self, handle):
        req = self._one(DRM_IOCTL_ACCEL_CALL_ONE, handle)
        _v, _f, _h, latency, digest, _r = struct.unpack(ONE_REQ, req)
        self._last_call_ns = time.monotonic_ns()
        return latency, digest

    def callm(self, handles):
        """The accel-node form of the debugfs callm verb: one
        PROCEDURE_CALL per handle submitted front-loaded, one finish
        drain. Returns (ns, digest, n_done) like Resident.callm. Needs a
        kernel with ioctl 6 (ane_h18_res_callm_io); older drivers fail
        the ioctl with EINVAL, which wavefront_calls reads as
        unsupported and falls back to serial calls."""
        if not 1 <= len(handles) <= ANE_H18_RES_CALLM_MAX:
            raise ChainError("callm needs 1..%d handles"
                             % ANE_H18_RES_CALLM_MAX)
        fields = [ANE_H18_RES_ABI_VERSION, 0, len(handles), 0]
        fields += list(handles)
        fields += [0] * (ANE_H18_RES_CALLM_MAX - len(handles))
        fields += [0, 0, 0, 0]
        req = bytearray(struct.pack(CALLM_REQ, *fields))
        with self._call_lock:
            self.dev.ioctl(self.fd, DRM_IOCTL_ACCEL_CALLM, req)
            latency, digest, done, _r1 = struct.unpack_from("<QQII", req,
                                                            144)
        self._last_call_ns = time.monotonic_ns()
        return latency, digest, done

    def free(self, handle):
        self._keepalive.stop_if_handle(handle)
        with self._call_lock:
            self._one(DRM_IOCTL_ACCEL_FREE, handle)
            _evict_call_multi_plans(self._plans, handle)


def _evict_call_multi_plans(plans, handle):
    for key in tuple(plans):
        if key[0] == handle:
            del plans[key]


def _input_nbytes(data):
    return data.nbytes if isinstance(data, memoryview) else len(data)


def bucket_sequence_length(length, multiple):
    """Round a positive sequence length up to a multiple, without padding data."""
    if (type(length) is not int or type(multiple) is not int
            or min(length, multiple) < 1):
        raise ChainError("length and bucket multiple must be positive integers")
    return (length + multiple - 1) // multiple * multiple


def _call_multi_shape(handle, inputs, outputs, bucket_bytes):
    ins = tuple((sid, _input_nbytes(d)) for sid, d in inputs)
    if bucket_bytes is None:
        return handle, ins, tuple(outputs)
    # Keep exact plans separate: their output descriptors never need repacking.
    def rounded(surfaces):
        return tuple((sid, bucket_sequence_length(n, bucket_bytes))
                     for sid, n in surfaces)
    return handle, rounded(ins), rounded(outputs), bucket_bytes


def _call_multi_plan(dev, outputs):
    """The call's invariant part, cached per (handle, io signature): a
    reusable 304-byte request with every output descriptor and pin
    already packed, the pinned output buffers, and a per-slot scratch
    for inputs that cannot be pinned in place."""
    req = bytearray(struct.calcsize(MULTI_REQ))
    out_bufs = [bytearray(n) for _sid, n in outputs]
    for i, ((sid, _n), mem) in enumerate(zip(outputs, out_bufs)):
        struct.pack_into("<IIQ", req, 24 + 8 * 16 + i * 16,
                         sid, len(mem), dev.pin(mem))
    return [req, out_bufs, [None] * ANE_H18_RES_MAX_USER_IO]


def _take_call_multi_plan(dev, plans, key):
    # Reinsert only after a successful ioctl: hits become MRU and a failed
    # partial copy cannot leave dirty request or output buffers in the cache.
    plan = plans.pop(key, None) if plans is not None else None
    if plan is None:
        return _call_multi_plan(dev, key[2])
    if not getattr(dev, "call_multi_full_output", False):
        # Partial writers must see the same zero-filled buffers as a fresh plan.
        for mem in plan[1]:
            mem[:] = bytes(len(mem))
    return plan


def _pack_multi_descriptors(dev, req, inputs, scratch, variable_outputs):
    for i, (sid, d) in enumerate(inputs):
        mem = d
        nbytes = _input_nbytes(d)
        if isinstance(d, memoryview) and (d.readonly or not d.c_contiguous):
            mem = scratch[i]
            # Keep the high-water allocation across shorter bucket hits.
            # A contiguous read-only view can copy straight into scratch.
            if mem is None or len(mem) < nbytes:
                mem = scratch[i] = bytearray(nbytes)
            memoryview(mem)[:nbytes] = d.cast("B") if d.c_contiguous else d.tobytes()
        struct.pack_into("<IIQ", req, 24 + i * 16, sid, nbytes, dev.pin(mem))
    for i, (_, n) in enumerate(variable_outputs):
        struct.pack_into("<I", req, 24 + 8 * 16 + i * 16 + 4, n)


def _call_multi_io(dev, fd, nr, handle, inputs, outputs, plans=None, *,
                   flags=0, bucket_bytes=None, copy_outputs=True):
    """inputs [(surface_id, bytes)]; outputs [(surface_id, len)] ->
    (latency_ns, digest, [bytes]).

    `plans` is a per-session LRU of requests, pinned outputs and input
    scratch. Optional bucket_bytes rounds the cached surface sizes up
    to a common stride, never the ioctl lengths or returned bytes."""
    if not (1 <= len(inputs) <= ANE_H18_RES_MAX_USER_IO
            and 1 <= len(outputs) <= ANE_H18_RES_MAX_USER_IO):
        raise ChainError("call_multi needs 1..%d io surfaces each"
                         % ANE_H18_RES_MAX_USER_IO)
    # Any other buffer (np.ndarray, array.array) becomes a bytearray: len()
    # is then the real byte count and the scratch copy accepts it.
    inputs = [(sid, d if isinstance(d, (bytes, bytearray, memoryview))
               else bytearray(d)) for sid, d in inputs]
    key = _call_multi_shape(handle, inputs, outputs, bucket_bytes)
    plan = _take_call_multi_plan(dev, plans, key)

    req, out_bufs, scratch = plan
    struct.pack_into("<IIQII", req, 0, ANE_H18_RES_ABI_VERSION, flags,
                     handle, len(inputs), len(outputs))
    # The 304-byte ABI tail is two u64 results and two u32 reserved words.
    # Pack every field without growing the ioctl argument on reuse.
    struct.pack_into("<QQII", req, 280, 0, 0, 0, 0)
    _pack_multi_descriptors(dev, req, inputs, scratch,
                            outputs if bucket_bytes is not None else ())
    dev.ioctl(fd, nr, req)
    if plans is not None:
        if len(plans) >= _PLANS_MAX:
            plans.pop(next(iter(plans)))
        plans[key] = plan
    latency, digest = struct.unpack_from("<QQ", req, 280)
    if not copy_outputs:
        return latency, digest, []
    if bucket_bytes is not None:
        return latency, digest, [bytes(memoryview(m)[:n])
                                 for m, (_, n) in zip(out_bufs, outputs)]
    return latency, digest, [bytes(m) for m in out_bufs]


def open_resident(path, dev=None):
    """The engine session for a spec path: /dev/accel/accelN gets the
    per-engine binary-ioctl session, anything else the debugfs ASCII
    session."""
    if path.startswith("/dev/accel/"):
        return AccelResident(path, dev)
    return Resident(path, dev)


def prewarm_enabled(env=None):
    """On unless ANE_PREWARM is exactly "0"."""
    return (os.environ if env is None else env).get("ANE_PREWARM") != "0"


def prewarm_period_s(env=None):
    """Seconds between keep-warm calls on a parked engine
    (ANE_PREWARM_MS, default 3 ms; the measured stall onset is ~5 ms
    of engine idle on t8152, so the default keeps every gap under it)."""
    raw = (os.environ if env is None else env).get("ANE_PREWARM_MS")
    if not raw:
        return 0.003
    try:
        val = float(raw) / 1e3
    except ValueError:
        return 0.003
    return val if val > 0 else 0.003


def start_keep_warm(call, period_s=None):
    """Run call() every period_s on a daemon thread until the returned
    event is set: keep-warm coverage for an engine idled by a phase it
    takes no part in (a bench serial arm, a peer's long retain).
    call() is one PROCEDURE_CALL - on an idle engine its device time is
    the only cost, and any error stops the warmer: a keep-warm failure
    is never the run's failure. Returns (stop_event, thread); join the
    thread after setting the event for a clean boundary."""
    if period_s is None:
        period_s = prewarm_period_s()
    if period_s <= 0:
        raise ValueError(
            "keep-warm period must be > 0 s (0 would busy-call the "
            "engine between stop checks)")
    stop = threading.Event()

    def run():
        while not stop.wait(period_s):
            try:
                call()
            except Exception:
                return

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return stop, t


class OsDev:
    """The real file/ioctl layer."""

    # Both native CALL_MULTI_IO handlers copy every output byte or fail.
    call_multi_full_output = True

    def open(self, path, flags):
        return os.open(path, flags)

    def close(self, fd):
        os.close(fd)

    def write(self, fd, data):
        if os.write(fd, data) != len(data):
            raise ChainError("short write on resident fd")

    def read(self, fd, size):
        return os.read(fd, size)

    def ioctl(self, fd, req, buf):
        fcntl.ioctl(fd, req, buf, True)

    def pin(self, mem):
        # fcntl.ioctl with a mutable buffer needs an address-stable
        # object; the buffer holds the u64 so any object works. A bytes
        # input pins its own data pointer (read-only, but the kernel
        # only reads input surfaces and the object stays alive for the
        # ioctl); every other buffer pins its writable address.
        import ctypes
        if isinstance(mem, bytes):
            return ctypes.cast(ctypes.c_char_p(mem), ctypes.c_void_p).value
        return ctypes.addressof(ctypes.c_char.from_buffer(mem))


def _resolve_layout(name, prog, secs, ios):
    by_id = {sid: size for sid, size, _off in secs}
    kern_slot = prog.get("kern_slot")
    if kern_slot is None:
        kern_slot = 1 if by_id.get(2, 0) > CONST_BYTES else 0
    # ane_h18_res_plan_ranges refuses self-overlapping retain ranges
    # (-EINVAL): io surfaces ladder upward from iova_bufs by aligned
    # size, text maps ALIGN(stream, 0x8000), kern the aligned bytes
    # behind the const window. The defaults reproduce the emitter's own
    # link layout: text at the ladder end, kern right behind text
    # (proven on the h18-relu/clip fixtures: bufs 0x30000000, text
    # 0x30010000, kern 0x30018000, text_const 0x140).
    bufs = int(prog.get("bufs", "0x30000000"), 0)
    ladder_end = bufs + sum((size + 0x3FFF) & ~0x3FFF
                            for _b, _d, size, _x, _y in ios)
    text = int(prog.get("text", hex((ladder_end + 0x7FFF) & ~0x7FFF)), 0)
    kern_default = text + ((by_id.get(3, 0) + 0x7FFF) & ~0x7FFF)
    kern = int(prog.get("kern", hex(kern_default) if kern_slot else "0"),
               0)
    if kern_slot and not kern:
        raise ChainError("%s: pack has a kern surface, 'kern' is required"
                         % name)
    inline = getattr(secs, "inline_const", False)
    if by_id.get(3, 0) > CONST_BYTES and not inline:
        raise ChainError("%s: large section 3 lacks verified embedded constants" % name)
    text_const = "0" if inline else "0x140"
    return dict(bufs=bufs,
                text=text,
                text_const=int(prog.get("text_const", text_const), 0),
                kern=kern, kern_slot=kern_slot)


def _check_surfaces(name, ios, inputs, outputs):
    plain = {bid: size for bid, dirn, size, doff, dsize in ios
             if dirn == 0 and not doff and not dsize}
    outs = {bid: size for bid, dirn, size, doff, dsize in ios
            if dirn == 1}
    for sid, data in inputs:
        if sid not in plain:
            raise ChainError(
                "%s: surface %d is not a plain input surface" % (name, sid))
        if len(data) > plain[sid]:
            raise ChainError(
                "%s: %d input bytes exceed surface %d (%d)"
                % (name, len(data), sid, plain[sid]))
    for sid, want in outputs:
        if sid not in outs:
            raise ChainError(
                "%s: surface %d is not an output surface" % (name, sid))
        if want > outs[sid]:
            raise ChainError(
                "%s: %d output bytes exceed surface %d (%d)"
                % (name, want, sid, outs[sid]))


class ChainRunner:
    """Executes the spec. opener(path) -> Resident-like, injectable.

    Residency: each engine keeps at most `slot_cap` programs resident
    (spec "resident_slots", default ANE_H18_RES_SLOTS - the measured
    16-program IOVA window). slots[engine] is an insertion-ordered
    name->handle table used as an LRU: a hit moves the program to the
    most-recent end, and a retain past the cap frees the oldest handle
    first - the freed slot must not coexist with the incoming program's
    IOVA, so free precedes retain. Steps on one engine run on one
    worker thread, so a slot table is only ever touched serially."""

    def __init__(self, spec, opener):
        self.spec = spec
        self.opener = opener
        self.engines = []
        self.slots = {}
        self.stats = {}
        self.surfaces = {}
        self.report = []
        self.programs = {}
        self.lock = threading.Lock()
        self.slot_cap = int(spec.get("resident_slots", ANE_H18_RES_SLOTS))
        if self.slot_cap < 1:
            raise ChainError("resident_slots must be >= 1")
        self._ka_s = float(spec.get("keepalive_ms", 0)) / 1e3
        self._classes = {}
        self._homes = {}
        self._class_engines = {}
        self._dead = set()
        # eviction: "lru" (default) frees the oldest resident at a cap
        # overflow. "opt" plans residency from the spec's step order -
        # a cap overflow frees the resident whose next use is farthest
        # out (a never-used-again program goes first), and on an engine
        # whose plan names more distinct programs than the slot cap, a
        # program's FREE is submitted on a worker as soon as its last
        # use runs. FREE costs ~25 ms of kernel time on the M6 resident
        # ABI and serializes per engine, but overlaps concurrent calls
        # on it, so "opt" only helps plans whose steps leave the engine
        # idle slack (producer waits, hits); on a strictly serial chain
        # the freed time is conserved and "lru" is the same wall.
        self._evict = spec.get("eviction", "lru")
        if self._evict not in ("opt", "lru", "recurrent"):
            raise ChainError("eviction must be 'opt', 'lru' or 'recurrent'")
        self._uses = {}
        self._last_step = {}
        self._pressure = set()
        self._freepool = None
        # A mixed spec runs two threads per engine (the static worker
        # plus its pool feeder): retain-through-call must be serialized
        # per engine or the slot table is mutated mid-call and the
        # session's serial protocol interleaves.
        self._step_locks = [threading.Lock()
                            for _ in self.spec["engines"]]

    def _engine(self, index):
        with self.lock:
            while len(self.engines) <= index:
                self.engines.append(None)
            if (self.engines[index] is None
                    or self.engines[index].fd is None):
                self.engines[index] = self.opener(
                    self.spec["engines"][index]).open()
            return self.engines[index]

    def _stat(self, engine_idx, key):
        with self.lock:
            self.stats.setdefault(engine_idx,
                                  {"retained": 0, "evicted": 0,
                                   "prefreed": 0, "calls": 0})[key] += 1

    def _next_use(self, engine_idx, name, after):
        """The next planned step on this engine, optionally in the next lap."""
        uses = self._uses.get(engine_idx, {}).get(name, ())
        i = bisect_right(uses, after)
        if i < len(uses):
            return uses[i]
        if uses and self._evict == "recurrent":
            return len(self.spec["steps"]) + uses[0]
        return None

    def _wait_free(self, engine_idx, slots, name):
        """Wait one ahead-of-time FREE and reclaim its slot: the future
        usually resolved during earlier calls, so the wait here is
        short. A failed FREE halts the engine the same way an on-path
        eviction failure does - the kernel-side slot state can no
        longer be trusted."""
        fut = slots[name].pop("freeing")
        try:
            fut.result()
        except Exception as exc:
            self._dead.add(engine_idx)
            raise ChainError(
                "%s: freeing resident %s failed on engine %d (%s); "
                "session halted" % (name, name, engine_idx, exc))
        del slots[name]

    def _layout_class(self, name):
        """The IOVA class: programs that request the same (bufs, text,
        kern) overlap on one engine - they share a residency slot class."""
        cls = self._classes.get(name)
        if cls is None:
            prog = self.programs[name]
            l = _resolve_layout(name, prog["spec"], prog["secs"],
                                prog["ios"])
            cls = (l["bufs"], l["text"], l["kern"])
            self._classes[name] = cls
        return cls

    def _step_engine(self, step):
        """A step's home engine: explicit "engine" wins, else the
        program's shard slot - crc32(program) % len(engines), nudged
        forward when a class sibling already lives there so same-IOVA
        programs never share an engine. Stable per program."""
        if "engine" in step:
            # bounds-checked here, not at _engine(): a too-large index crashed
            # on the engines table with a bare IndexError, and a negative one
            # silently aliased the last engine's slot table - exactly the IOVA
            # co-residency invariant the slot classes exist to keep.
            idx = step["engine"]
            if idx == "pool":
                # a documented engine: run() lifts pool steps out before this
                # is called, so only callers that walk every step (the
                # --dry-run listing) see it - hand the name back.
                return idx
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ChainError(f"step engine must be an integer index, got {idx!r}")
            n = len(self.spec["engines"])
            if not 0 <= idx < n:
                raise ChainError(
                    f"step engine {idx} out of range: the spec has {n} engines")
            return idx
        n = len(self.spec["engines"])
        if n == 0:
            raise ChainError("the spec lists no engines")
        if n <= 1:
            return 0
        name = step["program"]
        home = self._homes.get(name)
        if home is None:
            base = zlib.crc32(name.encode()) % n
            taken = self._class_engines.setdefault(
                self._layout_class(name), [])
            home = base
            for i in range(n):
                cand = (base + i) % n
                if cand not in taken:
                    taken.append(cand)
                    home = cand
                    break
            self._homes[name] = home
        return home

    def _retain(self, engine_idx, name, index=None):
        slots = self.slots.setdefault(engine_idx, {})
        entry = slots.get(name)
        if entry is not None and "freeing" not in entry:
            slots[name] = slots.pop(name)  # LRU: now most-recent
            return entry
        prog = self.programs[name]
        engine = self._engine(engine_idx)
        # Pack bytes are read per retain and dropped - the pool bounds
        # resident handles, not host memory (a debugfs engine never
        # sends them at all). Metadata is parsed from the exact bytes
        # the retain sends, so a pack swapped on disk between load and
        # retain can never desync the resident program's layout or
        # surface table from the calls emitted for it.
        blob = None
        secs, ios = prog["secs"], prog["ios"]
        if hasattr(engine, "retain_mem") and not os.environ.get("ANE_NO_RETAIN_MEM"):
            blob = Path(prog["file"]).read_bytes()
            secs, ios = parse_anep(blob)
        layout = _resolve_layout(name, prog["spec"], secs, ios)
        cls = (layout["bufs"], layout["text"], layout["kern"])
        self._classes[name] = cls
        if self._evict == "opt":
            # Reclaim slots whose FREE was submitted ahead of time -
            # lazily: a tombstone's FREE may still be in flight, and
            # frees serialize on the engine (~25 ms each on the M6
            # resident ABI), so wait only what this retain needs: any
            # tombstone holding this program's own window (same class,
            # or the name itself coming back), then just enough frees,
            # oldest first, for the incoming to fit under the cap.
            pending = [n2 for n2, e in slots.items() if "freeing" in e]
            if pending:
                wait = [n2 for n2 in pending
                        if n2 == name or slots[n2]["cls"] == cls]
                for n2 in pending:
                    if len(slots) <= self.slot_cap - 1:
                        break
                    if n2 not in wait:
                        wait.append(n2)
                for n2 in wait:
                    self._wait_free(engine_idx, slots, n2)
        # Same-class programs overlap on IOVA - evict the resident
        # sibling before its colliding twin is retained. The class of a
        # resident entry is the one its own retain used: a pack swapped
        # and re-retained on another engine rewrites _classes[name] but
        # not the IOVA window this copy still occupies.
        victim = next((n2 for n2 in slots
                       if "freeing" not in slots[n2]
                       and slots[n2]["cls"] == cls), None)
        if victim is None and len(slots) >= self.slot_cap:
            if self._evict in ("opt", "recurrent") and index is not None:
                # Free the resident whose next use on this engine is
                # farthest out - a program the plan never runs again is
                # the best victim. Dict order is LRU order, so the
                # oldest entry wins a distance tie.
                def dist(n):
                    nu = self._next_use(engine_idx, n, index)
                    return nu if nu is not None else float("inf")
                victim = max(slots, key=dist)
            else:
                victim = next(iter(slots))
        if victim is not None:
            # The slot leaves the table only after FREE succeeds: a
            # failed free means the kernel-side residency state can no
            # longer be trusted, so the engine's session is halted and
            # every later submission on it is refused.
            try:
                engine.free(slots[victim]["handle"])
            except (OSError, ChainError) as exc:
                self._dead.add(engine_idx)
                raise ChainError(
                    "%s: freeing resident %s failed on engine %d (%s); "
                    "session halted" % (name, victim, engine_idx, exc))
            del slots[victim]
            self._stat(engine_idx, "evicted")
        if blob is not None:
            try:
                handle = engine.retain_mem(
                    blob,
                    unembed_inputs=prog.get("unembed", ()), **layout)
            except PermissionError:
                # RETAIN_MEM wants CAP_SYS_ADMIN; fall back to the
                # firmware-name retain (pack staged under /lib/firmware).
                handle = engine.retain(prog["fw_name"], **layout)
        else:
            handle = engine.retain(prog["fw_name"], **layout)
        slots[name] = {"handle": handle, "ios": ios, "cls": cls}
        self._stat(engine_idx, "retained")
        # keepalive_ms: ping the newest handle on an idle engine so a
        # later step does not pay the post-idle wake stall. Re-arming on
        # every retain keeps the armed handle at the MRU end, where the
        # LRU is least likely to evict (and auto-disarm) it.
        if self._ka_s > 0:
            engine.arm_keepalive(handle, self._ka_s)
        return slots[name]

    def load_programs(self):
        # A bound call EINVALs only on surfaces the request names, so a
        # program's unembed set is the surface ids its steps feed - the
        # records of every other embedded input stay intact for the
        # embedded call (surface checks refuse embedded-surface binds,
        # so in practice the set is always disjoint from embedded
        # records and embedded-call packs retain verbatim).
        bound = {}
        for s in self.spec.get("steps", []):
            for sid in s.get("inputs", {}):
                bound.setdefault(s["program"], set()).add(int(sid))
        for name, spec in self.spec.get("programs", {}).items():
            if name in self.programs:
                continue
            file = spec["file"]
            secs, ios = read_anep_metadata(file)
            self.programs[name] = {
                "spec": spec, "secs": secs, "ios": ios, "file": file,
                "unembed": bound.get(name, ()),
                "fw_name": spec.get("fw_name", Path(file).name)}

    def load_data(self):
        for name, src in self.spec.get("data", {}).items():
            if "file" in src:
                self.surfaces[name] = Path(src["file"]).read_bytes()
            else:
                self.surfaces[name] = bytes.fromhex(src["hex"])

    def _wait_step_inputs(self, step, engine_idx, events, producers,
                          index=None):
        """Wait for the events of every producer this step reads. While
        parked, keep this engine warm: an engine idle for ~5 ms or more
        pays ~1 ms of wake on its next call (the t8152 first-call
        stall, receipts/2026-12-18-m6-dual-ane-first-call-stall-fresh-
        boot), and a step that waits is exactly an engine with a known
        pending call. The warm runs the step's own program through a
        plain call() - device-side surfaces only, no host bytes - so
        step digests and emitted surfaces are unchanged, and the step's
        own retain hides inside the wait. Any warm failure falls back
        to a plain wait; the step's call surfaces the real error.
        ANE_PREWARM=0 waits plainly."""
        pending = [events[producers[src]]
                   for src in step.get("inputs", {}).values()
                   if src in producers]
        if not pending or not prewarm_enabled():
            for e in pending:
                e.wait()
            return
        period = prewarm_period_s()
        engine = None
        while True:
            ev = next((e for e in pending if not e.is_set()), None)
            if ev is None:
                return
            ev.wait(period)
            if all(e.is_set() for e in pending):
                return
            try:
                with self._step_locks[engine_idx]:
                    if engine is None:
                        engine = self._engine(engine_idx)
                    entry = self._retain(engine_idx, step["program"], index)
                    engine.call(entry["handle"])
            except Exception:
                # Any warm-path failure (engine open included) must
                # not kill the worker with the producer events unset:
                # fall back to a plain wait and let the step's own
                # call raise the real error.
                for e in pending:
                    e.wait()
                return

    def _step(self, index, step):
        return self._step_on(index, step, self._step_engine(step))

    def _step_on(self, index, step, engine_idx):
        with self._step_locks[engine_idx]:
            return self._step_locked(index, step, engine_idx)

    def _step_locked(self, index, step, engine_idx):
        if engine_idx in self._dead:
            raise ChainError(
                "step %d: engine %d resident session is halted"
                % (index, engine_idx))
        entry = self._retain(engine_idx, step["program"], index)
        engine = self._engine(engine_idx)
        handle, ios = entry["handle"], entry["ios"]
        ins = [(int(sid), self.surfaces[src])
               for sid, src in sorted(step.get("inputs", {}).items(),
                                      key=lambda kv: int(kv[0]))]
        outs = []
        for sid, alias in sorted(step.get("outputs", {}).items(),
                                 key=lambda kv: int(kv[0])):
            sid = int(sid)
            size = next((size for bid, dirn, size, _d, _ds in ios
                         if bid == sid and dirn == 1), None)
            if size is None:
                raise ChainError(
                    "step %d: surface %d is not an output surface"
                    % (index, sid))
            outs.append((sid, size, alias))
        _check_surfaces(step["program"], ios, ins,
                        [(sid, size) for sid, size, _a in outs])
        if outs and not ins:
            raise ChainError(
                "step %d: reading outputs needs explicit inputs "
                "(the embedded call returns no surface bytes)" % index)
        if ins:
            latency, digest, out_bytes = engine.call_multi(
                handle, ins, [(sid, size) for sid, size, _a in outs])
        else:
            latency, digest = engine.call(handle)
            out_bytes = []
        self._stat(engine_idx, "calls")
        for (_sid, _n, alias), data in zip(outs, out_bytes):
            self.surfaces[alias] = data
        entry = {"step": index, "engine": engine_idx,
                 "program": step["program"], "latency_ns": latency,
                 "digest": "%016x" % digest}
        with self.lock:
            self.report.append(entry)
        self._post_step(engine_idx, index)
        return entry

    def _post_step(self, engine_idx, index):
        """Submit FREE for every resident whose last planned use on
        this engine just ran. FREE costs ~25 ms of kernel time (M6
        resident ABI) but overlaps concurrent calls on the same engine,
        so issuing it now - off the next retain's path - reclaims the
        slot by the time a later program needs it. Runs only on an
        engine whose plan names more distinct programs than the slot
        cap: at or under the cap nothing ever overflows, and the run's
        own close() is the cheaper teardown."""
        if (self._evict != "opt" or self._freepool is None
                or engine_idx not in self._pressure
                or index >= self._last_step.get(engine_idx, -1)):
            return
        slots = self.slots.get(engine_idx)
        if not slots:
            return
        for name, ent in list(slots.items()):
            fut = ent.get("freeing")
            if fut is not None:
                # A finished FREE's tombstone leaves the table on the
                # spot; a failed one halts the engine without waiting
                # for the next retain to drain it.
                if fut.done():
                    self._wait_free(engine_idx, slots, name)
                continue
            if self._next_use(engine_idx, name, index) is not None:
                continue
            ent["freeing"] = self._freepool.submit(
                self._engine(engine_idx).free, ent["handle"])
            self._stat(engine_idx, "prefreed")

    def run(self, keep_open=False):
        """Run every spec step once. With keep_open the engine sessions
        stay open and every retained pack stays resident, so a later
        run() of the same spec reuses the residency instead of paying
        retain+teardown again - call close() when done."""
        for idx, e in enumerate(self.engines):
            if e is not None and e.fd is None:
                # A slot entry on a closed session names a dead handle
                # and a halted mark belongs to the dead session - drop
                # both so the reopened engine starts cold.
                self.slots.pop(idx, None)
                self._dead.discard(idx)
        self.load_programs()
        self.load_data()
        steps = self.spec["steps"]
        producers = {}
        for i, step in enumerate(steps):
            for alias in step.get("outputs", {}).values():
                if alias in producers:
                    raise ChainError("output %r is produced twice" % alias)
                producers[alias] = i
        for i, step in enumerate(steps):
            for src in step.get("inputs", {}).values():
                if src not in self.surfaces and src not in producers:
                    raise ChainError(
                        "step %d: input %r is never produced" % (i, src))
                if producers.get(src, -1) >= i:
                    raise ChainError(
                        "step %d: input %r is produced later" % (i, src))
        for name in self.spec.get("emit", {}):
            if name not in self.surfaces and name not in producers:
                # Checked before stepping: the emit loop would otherwise
                # die on a bare KeyError after the whole run ran.
                raise ChainError("emit %r is never produced" % name)
        # One worker per engine, each running that engine's steps in spec
        # order; a step waits for the steps that produced its inputs, so
        # independent steps on accel0 and accel1 overlap. Steps with
        # "engine": "pool" instead join one pull queue every spec engine
        # feeds from - a static split leaves the slower engine's list as
        # the wall, the pull queue moves its share to the faster engine.
        # A pool step may consume produced surfaces: the feed hands out
        # indices in order, every producer sits earlier and is therefore
        # pulled first. A consumer whose producers have not finished is
        # held back while the worker pulls on - it only waits on the
        # events once the feed is drained, and never while holding the
        # engine's step lock (a static producer on that engine would
        # deadlock against it).
        events = {i: threading.Event() for i in range(len(steps))}
        errors = []

        pool_set = {i for i, s in enumerate(steps)
                    if s.get("engine") == "pool"}
        if self._evict == "recurrent" and pool_set:
            raise ChainError("recurrent eviction needs a static engine schedule")

        def work(my_steps):
            for i in my_steps:
                # The wait lives inside the try: a raised failure there
                # still sets this step's event, so dependents hang on
                # nothing.
                try:
                    self._wait_step_inputs(steps[i],
                                           self._step_engine(steps[i]),
                                           events, producers, index=i)
                    self._step(i, steps[i])
                except Exception as exc:
                    with self.lock:
                        errors.append((i, exc))
                finally:
                    events[i].set()

        feed = queue.Queue()
        for i in sorted(pool_set):
            feed.put(i)

        def pool_work(engine_idx):
            deferred = []

            def stop():
                # Steps never pulled still own producer events: set them
                # or a downstream waiter hangs past the error forever.
                while True:
                    try:
                        events[feed.get_nowait()].set()
                    except queue.Empty:
                        break
                # Deferred indices were pulled but never ran: they own
                # producer events too, so release them on the way out.
                for i in deferred:
                    events[i].set()

            def failed():
                with self.lock:
                    return bool(errors)

            while True:
                if failed():
                    return stop()
                try:
                    i = feed.get_nowait()
                except queue.Empty:
                    if not deferred:
                        return
                    # Feed is drained: run the held-back items in pull
                    # order, waiting on their producers' events - every
                    # producer was pulled earlier, so the wait is only
                    # for a call already in flight somewhere.
                    i = deferred.pop(0)
                    try:
                        self._wait_step_inputs(steps[i], engine_idx,
                                               events, producers, index=i)
                    except Exception as exc:
                        with self.lock:
                            errors.append((i, exc))
                        events[i].set()
                        return stop()
                    if failed():
                        events[i].set()
                        return stop()
                else:
                    if any(src in producers
                           and not events[producers[src]].is_set()
                           for src in steps[i].get("inputs", {}).values()):
                        # Not ready yet: hold it and pull the next one
                        # so a consumer parked on a long producer does
                        # not stall the independent jobs behind it.
                        deferred.append(i)
                        continue
                try:
                    self._step_on(i, steps[i], engine_idx)
                except Exception as exc:
                    with self.lock:
                        errors.append((i, exc))
                finally:
                    events[i].set()

        by_engine = {}
        for i, step in enumerate(steps):
            if i in pool_set:
                continue
            by_engine.setdefault(self._step_engine(step), []).append(i)
        # Residency plan: the step indices each program
        # runs on each engine, in spec order. A pool step names no
        # engine - its program counts as used on every engine at its
        # index, so a resident is never freed ahead of a pull that
        # could land here ("opt" only).
        if self._evict in ("opt", "recurrent"):
            self._uses = {e: {} for e in range(len(self.spec["engines"]))}
            for i, step in enumerate(steps):
                targets = (range(len(self.spec["engines"]))
                           if i in pool_set else (self._step_engine(step),))
                for e in targets:
                    self._uses[e].setdefault(
                        step["program"], []).append(i)
        if self._evict == "opt":
            self._last_step = {e: idxs[-1]
                               for e, idxs in by_engine.items() if idxs}
            self._pressure = {e for e, uses in self._uses.items()
                              if len(uses) > self.slot_cap}
            self._freepool = concurrent.futures.ThreadPoolExecutor(
                max_workers=max(1, len(self.spec["engines"])))
        threads = [threading.Thread(target=work, args=(idxs,))
                   for idxs in by_engine.values()]
        if pool_set:
            threads += [
                threading.Thread(target=pool_work, args=(e,))
                for e in range(len(self.spec["engines"]))
            ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if self._freepool is not None:
            self._freepool.shutdown(wait=True)
            self._freepool = None
        free_error = None
        for e_idx, slots in self.slots.items():
            for name, ent in list(slots.items()):
                fut = ent.pop("freeing", None)
                if fut is None:
                    continue
                try:
                    fut.result()
                except Exception as exc:
                    if free_error is None:
                        free_error = (name, e_idx, exc)
                del slots[name]
        if not keep_open:
            self.close()
        if errors:
            index, exc = errors[0]
            raise ChainError("step %d failed: %s" % (index, exc)) from exc
        if free_error is not None:
            name, e_idx, exc = free_error
            raise ChainError(
                "%s: freeing resident %s failed on engine %d (%s); "
                "session halted" % (name, name, e_idx, exc)) from exc
        for name, file in self.spec.get("emit", {}).items():
            Path(file).write_bytes(self.surfaces[name])
        return self.report

    def close(self):
        """Close every live engine session. A session close frees its
        retained programs serially inside the kernel (~26 ms per
        program on t8152), so the engines close in parallel and the
        per-engine drains overlap. The closed sessions stay in
        self.engines and the residency table stays populated for
        post-run inspection; the next run() sees the dead sessions and
        resets it before retaining."""
        live = [e for e in self.engines
                if e is not None and e.fd is not None]
        close_errors = []

        def _close(e):
            try:
                e.close()
            except Exception as exc:
                close_errors.append(exc)

        if len(live) > 1:
            cts = [threading.Thread(target=_close, args=(e,))
                   for e in live]
            for t in cts:
                t.start()
            for t in cts:
                t.join()
        else:
            for e in live:
                _close(e)
        if close_errors:
            raise close_errors[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec", help="the chain spec JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the resolved plan; open nothing")
    ap.add_argument("--runs", type=int, default=1,
                    help="run the spec this many times; sessions stay "
                         "open between runs so resident packs are "
                         "reused instead of re-retained")
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text())
    runner = ChainRunner(spec, open_resident)
    if args.dry_run:
        runner.load_programs()
        runner.load_data()
        for i, step in enumerate(spec["steps"]):
            prog = runner.programs[step["program"]]
            layout = _resolve_layout(step["program"], prog["spec"],
                                     prog["secs"], prog["ios"])
            print("step %d: engine %s retain %s (%s) layout %s"
                  % (i, runner._step_engine(step), step["program"],
                     prog["fw_name"], layout))
            if step.get("inputs"):
                print("   inputs  %s -> outputs %s"
                      % (step["inputs"], step["outputs"]))
            else:
                print("   embedded call -> outputs %s" % step["outputs"])
        return 0
    if args.runs < 1:
        ap.error("--runs must be >= 1")
    if args.runs == 1:
        report = runner.run()
        for entry in sorted(report, key=lambda e: e["step"]):
            print("step %(step)d engine %(engine)d %(program)s "
                  "%(latency_ns)d ns digest %(digest)s" % entry)
        print(json.dumps({"steps": sorted(report,
                                          key=lambda e: e["step"]),
                          "residency": runner.stats}))
        return 0
    prev = 0
    try:
        for i in range(args.runs):
            report = runner.run(keep_open=i + 1 < args.runs)
            run_report = sorted(report[prev:], key=lambda e: e["step"])
            prev = len(report)
            print(json.dumps({"run": i, "steps": run_report,
                              "residency": runner.stats}))
    finally:
        runner.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
