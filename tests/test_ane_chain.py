#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""The H18 chain runner (tools/ane_chain.py), verified on a fake resident
fd - no silicon: the ASCII retain/call/free protocol, the CALL_MULTI_IO
request layout against ane_h18_res_uapi.h, output->input handoff across
chain steps, and per-engine parallelism."""

import ctypes
import errno
import json
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain
from ane_chain import (ChainError, ChainRunner, Resident, parse_anep,
                       _resolve_layout)

PACK = ROOT / "tests" / "fixtures" / "h18-relu" / "pack-plain.anep"
EMBEDDED_PACK = ROOT / "tests" / "fixtures" / "h18-relu" / "pack.anep"
CLIP_PACK = ROOT / "tests" / "fixtures" / "h18-clip-low" / "pack-plain.anep"


@pytest.mark.parametrize("path", [PACK, EMBEDDED_PACK, CLIP_PACK])
def test_anep_metadata_matches_full_pack(path):
    assert ane_chain.read_anep_metadata(path) == parse_anep(path.read_bytes())


@pytest.mark.parametrize("damage", ["header", "table", "extent", "section", "embedded"])
def test_anep_metadata_rejects_truncated_or_invalid_packs(tmp_path, damage):
    blob = bytearray(EMBEDDED_PACK.read_bytes())
    if damage == "header":
        del blob[16:]
    elif damage == "table":
        del blob[64:]
        struct.pack_into("<Q", blob, 16, len(blob))
    elif damage == "extent":
        del blob[-1:]
    elif damage == "section":
        struct.pack_into("<Q", blob, 0x30, (len(blob) + 15) & ~15)
    else:
        _, ios = parse_anep(blob)
        nsec, = struct.unpack_from("<I", blob, 8)
        i = next(i for i, io in enumerate(ios) if io[4])
        struct.pack_into("<Q", blob, 0x20 * (1 + nsec + i) + 16, len(blob))

    path = tmp_path / "bad.anep"
    path.write_bytes(blob)
    with pytest.raises(ChainError) as full:
        parse_anep(blob)
    with pytest.raises(ChainError) as prefix:
        ane_chain.read_anep_metadata(path)
    assert str(prefix.value) == str(full.value)


class FakeDev:
    """A resident debugfs node: queued ASCII replies, a pmem registry for
    pinned buffers (the kernel reads/writes through the pointers, so the
    fake resolves desc ptrs the same way)."""

    def __init__(self):
        self.writes = []
        self.replies = []
        self.ioctls = []
        self.mem = {}
        self.next_addr = 0x1000
        self.handle = 0x100000000
        self.fail_frees = 0

    def open(self, path, flags):
        self.path = path
        return 7

    def close(self, fd):
        pass

    def write(self, fd, data):
        self.writes.append(data)
        text = data.decode().strip()
        toks = text.split()
        if toks[0] == "retain":
            self.handle += 1
            self.replies.append(("%016x" % self.handle).encode() + b"\n")
        elif toks[0] == "call":
            self.replies.append(b"ns=111 digest=00000000000000ab\n")
        elif toks[0] == "free":
            if self.fail_frees > 0:
                self.fail_frees -= 1
                self.replies.append(b"fail\n")
            else:
                self.replies.append(b"ok\n")

    def read(self, fd, size):
        return self.replies.pop(0) if self.replies else b""

    def pin(self, mem):
        self.next_addr += 0x1000
        self.mem[self.next_addr] = mem
        return self.next_addr

    def ioctl(self, fd, req, buf):
        assert req == ane_chain.ANE_H18_IOC_CALL_MULTI_IO
        (_ver, _flags, _handle, ni, no) = struct.unpack_from("<IIQII", buf, 0)
        ins, outs = [], []
        for i in range(ni):
            sid, ln, ptr = struct.unpack_from("<IIQ", buf, 24 + i * 16)
            ins.append((sid, bytes(self.mem[ptr][:ln])))
        for i in range(no):
            sid, ln, ptr = struct.unpack_from("<IIQ",
                                              buf, 24 + 8 * 16 + i * 16)
            outs.append((sid, self.mem[ptr], ln))
        # Fake execution: every output byte = the xor of all input bytes
        # at that offset (a checkable transform, not a model of the ANE).
        for sid, mem, ln in outs:
            for k in range(ln):
                mem[k] = ins[0][1][k % len(ins[0][1])] ^ sid
        struct.pack_into("<QQ", buf, 280, 4242, 0xdeadbeef)
        self.ioctls.append((bytes(buf), ins, outs))


def _pack(tmp_path, name="p.anep", data=None):
    path = tmp_path / name
    path.write_bytes(data if data is not None else PACK.read_bytes())
    return path


def _runner(tmp_path, steps, engines=None, data=None, programs=None,
            spec_extra=None):
    pack = _pack(tmp_path)
    devs = {}

    def opener(path):
        dev = FakeDev()
        devs[path] = dev
        return Resident(path, dev)

    spec = {
        "engines": engines or ["eng0"],
        "programs": programs or {"p": {"file": str(pack)}},
        "data": data or {},
        "steps": steps,
    }
    spec.update(spec_extra or {})
    return ChainRunner(spec, opener), devs


def test_parse_anep_the_committed_pack():
    secs, ios = parse_anep(PACK.read_bytes())
    assert sorted(s[0] for s in secs) == [1, 2, 3, 4, 5, 7]
    assert [(bid, dirn) for bid, dirn, _s, _d, _ds in ios] == [(5, 0), (4, 1)]


def test_default_layout_matches_the_emitter_link():
    """Derived retain layout is the HWX's own: surfaces ladder from
    0x30000000 by aligned size, text at the ladder end, kern behind the
    text mapping - disjoint, so ane_h18_res_plan_ranges accepts it."""
    secs, ios = parse_anep(PACK.read_bytes())
    layout = _resolve_layout("relu", {}, secs, ios)
    assert layout == dict(bufs=0x30000000, text=0x30010000,
                          text_const=0x140, kern=0, kern_slot=0)
    secs, ios = parse_anep(CLIP_PACK.read_bytes())
    layout = _resolve_layout("clip", {}, secs, ios)
    assert layout == dict(bufs=0x30000000, text=0x30010000,
                          text_const=0x140, kern=0x30018000, kern_slot=1)


def test_retain_wire_format():
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", bufs=0x30000000, text=0x30008000,
                        text_const=0x140, kern=0x30060000, kern_slot=1)
    assert dev.writes == [b"retain p.anep 30000000 30008000 140 30060000 1\n"]
    assert handle == dev.handle


def test_call_and_free_wire_format():
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    ns, digest = res.call(dev.handle)
    assert ns == 111 and digest == 0xab
    res.free(dev.handle)
    assert dev.writes[1] == b"call %016x\n" % dev.handle
    assert dev.writes[2] == b"free %016x\n" % dev.handle


def test_call_multi_request_matches_uapi():
    """The 304-byte request layout is the one test_libane_h18_resident.c
    static-asserts: inputs[] at 24, outputs[] at 152, latency at 280."""
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 128)])
    buf, ins, outs = dev.ioctls[0]
    assert len(buf) == 304
    ver, flags, h, ni, no = struct.unpack_from("<IIQII", buf, 0)
    assert (ver, flags, h, ni, no) == (1, 0, handle, 1, 1)
    sid, ln, ptr = struct.unpack_from("<IIQ", buf, 24)
    assert (sid, ln) == (5, 64) and ptr in dev.mem
    assert dev.mem[ptr] == b"\x11" * 64
    sid, ln, ptr = struct.unpack_from("<IIQ", buf, 24 + 8 * 16)
    assert (sid, ln) == (4, 128) and ptr in dev.mem
    for i in range(1, 8):
        assert not any(struct.unpack_from("<IIQ", buf, 24 + i * 16))
    for i in range(1, 8):
        assert not any(struct.unpack_from("<IIQ", buf, 24 + 8 * 16 + i * 16))


def test_call_multi_nodigest_flag_marshals():
    """CALL_F_NODIGEST rides the flags field; default stays 0."""
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 128)],
                   flags=ane_chain.CALL_F_NODIGEST)
    _ver, flags, _h, _ni, _no = struct.unpack_from("<IIQII",
                                                 dev.ioctls[0][0], 0)
    assert flags == ane_chain.CALL_F_NODIGEST


def test_call_multi_nodigest_falls_back_on_old_kernel():
    """A driver that predates the flag EINVALs it; the call retries
    once with flags=0 so the same code runs on old and new kernels."""
    dev = FakeDev()
    real_ioctl = dev.ioctl
    seen = []

    def picky(fd, req, buf):
        flags = struct.unpack_from("<I", buf, 4)[0]
        seen.append(flags)
        if flags:
            raise OSError(errno.EINVAL, "EINVAL")
        return real_ioctl(fd, req, buf)

    dev.ioctl = picky
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    _, _, out = res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 127)],
                               flags=ane_chain.CALL_F_NODIGEST, bucket_bytes=64)
    assert seen == [ane_chain.CALL_F_NODIGEST, 0]
    assert out == [b"\x15" * 127]
    # The retry must populate the same bucket, not an exact-size plan.
    res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 128)], bucket_bytes=64)
    assert dev.ioctls[0][2][0][1] is dev.ioctls[1][2][0][1]


@pytest.mark.parametrize("flags, error", [(ane_chain.CALL_F_NODIGEST, errno.EIO),
                                           (2, errno.EINVAL), (0, errno.EINVAL)])
def test_call_multi_nodigest_propagates_other_errors(flags, error):
    """Only EINVAL on the known optional flag permits a retry."""
    dev = FakeDev()

    def broken(fd, req, buf):
        assert struct.unpack_from("<I", buf, 4)[0] == flags
        raise OSError(error, "ioctl failed")

    dev.ioctl = broken
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    with pytest.raises(OSError) as exc:
        res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 128)], flags=flags)
    assert exc.value.errno == error


def test_chain_hands_output_bytes_to_the_next_input(tmp_path):
    """Stage 0's output surface bytes land verbatim in stage 1's input."""
    runner, devs = _runner(
        tmp_path,
        steps=[
            {"program": "p", "inputs": {"5": "x"}, "outputs": {"4": "s0"}},
            {"program": "p", "inputs": {"5": "s0"}, "outputs": {"4": "s1"}},
        ],
        data={"x": {"hex": "aa" * 512}},
    )
    runner.run()
    dev = next(iter(devs.values()))
    s0 = runner.surfaces["s0"]
    assert len(s0) == 0x8000
    assert s0[:4] == bytes([0xaa ^ 4] * 4)
    # stage 1's input was exactly s0
    _, ins, _outs = dev.ioctls[1]
    assert ins[0][1] == s0
    assert len(dev.ioctls) == 2


def test_two_engines_retain_and_run_independently(tmp_path):
    """Independent steps on accel0/accel1 each retain their own copy of
    the program and run on their own fd."""
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[
            {"engine": 0, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": 1, "program": "p",
             "inputs": {"5": "y"}, "outputs": {"4": "b"}},
        ],
        data={"x": {"hex": "11" * 32}, "y": {"hex": "22" * 32}},
    )
    runner.run()
    assert set(devs) == {"eng0", "eng1"}
    for path, dev in devs.items():
        assert dev.writes[0].startswith(b"retain ")
        assert len(dev.ioctls) == 1


def test_pool_steps_pull_dispatch_across_engines(tmp_path):
    """"engine": "pool" steps run on whichever engine's worker comes
    free, each with its own retained copy - the work-conserving split
    a static per-engine list cannot give."""
    pack = _pack(tmp_path)
    devs = {}
    # Instant fakes let the first worker drain the feed before the
    # second starts, so the first call on each engine waits on a
    # barrier: both workers must be inside a call before either
    # proceeds, and the split is deterministic rather than a race.
    barrier = threading.Barrier(2)

    class BarrierDev(FakeDev):
        def __init__(self):
            super().__init__()
            self._first = True

        def ioctl(self, fd, req, buf):
            if self._first:
                self._first = False
                barrier.wait(10)
            return super().ioctl(fd, req, buf)

    def opener(path):
        devs[path] = BarrierDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a%d" % i}}
            for i in range(6)
        ],
    }
    runner = ChainRunner(spec, opener)
    runner.run()
    assert set(devs) == {"eng0", "eng1"}
    total = sum(len(dev.ioctls) for dev in devs.values())
    assert total == 6
    # both engines worked; neither ran the whole list
    assert all(0 < len(dev.ioctls) < 6 for dev in devs.values())
    engines = sorted(e["engine"] for e in runner.report)
    assert all(e in (0, 1) for e in engines)


def test_pool_step_consumes_a_produced_surface(tmp_path):
    """A pooled step may read an earlier step's output: the feed hands
    out indices in order and every producer sits earlier, so the
    pulling engine waits on the producer's completion event."""
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[
            {"program": "p", "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": "pool", "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
        data={"x": {"hex": "11" * 32}},
    )
    runner.run()
    # step 1's input was step 0's produced bytes, not the static data
    data_in = None
    for dev in devs.values():
        for _buf, ins, _outs in dev.ioctls:
            if ins and ins[0][1] != b"\x11" * len(ins[0][1]):
                data_in = ins[0][1]
    produced = bytes(b ^ 4 for b in b"\x11" * len(data_in))
    assert data_in == produced


def test_pool_consumer_parks_without_its_engine_lock(tmp_path):
    """The pool worker waits on the producer event BEFORE _step_on
    takes the engine lock. Worker A sits inside a gated call holding
    its engine's lock while worker B parks on the producer event:
    exactly one lock is held, and it must be A's."""
    gate = threading.Event()
    marker = b"\x99" * 32
    pack = _pack(tmp_path)
    devs = {}

    class GatedDev(FakeDev):
        def ioctl(self, fd, req, buf):
            super().ioctl(fd, req, buf)
            ins = self.ioctls[-1][1]
            if ins and ins[0][1] == marker:
                gate.wait(30)

    def opener(path):
        devs[path] = GatedDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"xg": {"hex": "99" * 32}},
        "steps": [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "xg"}, "outputs": {"4": "a"}},
            {"engine": "pool", "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
    }
    runner = ChainRunner(spec, opener)
    outcome = []

    def go():
        try:
            runner.run()
        except Exception as exc:
            outcome.append(exc)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not any(d.ioctls for d in devs.values()):
        assert time.monotonic() < deadline, "producer never submitted"
        time.sleep(0.02)
    time.sleep(0.3)  # the consumer worker has parked on the event
    free = [i for i, lock in enumerate(runner._step_locks)
            if lock.acquire(timeout=5)]
    for i in free:
        runner._step_locks[i].release()
    gate.set()
    t.join(15)
    assert not t.is_alive(), "run() deadlocked on a pool consumer"
    assert outcome == []
    # the parked consumer held no lock; only the gated producer's does
    assert len(free) == 1


def test_pool_runs_independents_while_a_consumer_parks(tmp_path):
    """A consumer whose producers have not finished must not stall the
    independent jobs behind it: the worker holds it back and pulls on.
    Three workers each hold a parked consumer; the trailing
    independents still run while the gated producer sits mid-call."""
    gate = threading.Event()
    marker = b"\x99" * 32
    pack = _pack(tmp_path)
    devs = {}

    class GatedDev(FakeDev):
        def ioctl(self, fd, req, buf):
            super().ioctl(fd, req, buf)
            ins = self.ioctls[-1][1]
            if ins and ins[0][1] == marker:
                gate.wait(30)

    def opener(path):
        devs[path] = GatedDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1", "eng2"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"xg": {"hex": "99" * 32}, "x": {"hex": "11" * 32}},
        "steps": [
            {"engine": 0, "program": "p",
             "inputs": {"5": "xg"}, "outputs": {"4": "a"}},
        ] + [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b%d" % i}}
            for i in range(3)
        ] + [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "c%d" % i}}
            for i in range(3)
        ],
    }
    runner = ChainRunner(spec, opener)
    outcome = []

    def go():
        try:
            runner.run()
        except Exception as exc:
            outcome.append(exc)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    # the producer plus at least two independents land while the gate
    # is still closed - the third may sit behind the producer's lock
    deadline = time.monotonic() + 15
    while sum(len(d.ioctls) for d in devs.values()) < 3:
        assert time.monotonic() < deadline, "independents never ran"
        time.sleep(0.02)
    assert not any(k.startswith("b") for k in runner.surfaces)
    gate.set()
    t.join(15)
    assert not t.is_alive(), "run() deadlocked behind a parked consumer"
    assert outcome == []
    assert {"b0", "b1", "b2", "c0", "c1", "c2"} <= set(runner.surfaces)


def test_pool_steps_chain_through_produced_surfaces(tmp_path):
    """A pooled step's output feeds a later pooled step: producers are
    pulled first because the feed is index-ordered."""
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": "pool", "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
        data={"x": {"hex": "11" * 32}},
    )
    runner.run()
    data_in = None
    for dev in devs.values():
        for _buf, ins, _outs in dev.ioctls:
            if ins and ins[0][1] != b"\x11" * len(ins[0][1]):
                data_in = ins[0][1]
    produced = bytes(b ^ 4 for b in b"\x11" * len(data_in))
    assert data_in == produced


class GuardDev(FakeDev):
    """FakeDev that counts protocol calls in flight: the per-engine
    step lock must keep a shared engine single-threaded."""

    def __init__(self):
        super().__init__()
        self.in_flight = 0
        self.max_in_flight = 0
        self._fl = threading.Lock()

    def _enter(self):
        with self._fl:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)

    def _leave(self):
        with self._fl:
            self.in_flight -= 1

    def write(self, fd, data):
        self._enter()
        try:
            time.sleep(0.001)
            return super().write(fd, data)
        finally:
            self._leave()

    def ioctl(self, fd, req, buf):
        self._enter()
        try:
            time.sleep(0.001)
            return super().ioctl(fd, req, buf)
        finally:
            self._leave()


def test_mixed_spec_serializes_each_engine(tmp_path):
    """Static and pool workers share an engine on a mixed spec; the
    per-engine lock must keep retain-through-call single-threaded -
    a second protocol call in flight would corrupt the ASCII session
    and the slot table."""
    pack = _pack(tmp_path)
    devs = {}

    def opener(path):
        devs[path] = GuardDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": 0, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "s"}},
            {"engine": 0, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "s2"}},
        ] + [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "q%d" % i}}
            for i in range(6)
        ],
    }
    runner = ChainRunner(spec, opener)
    runner.run()
    assert set(devs) == {"eng0", "eng1"}
    for path, dev in devs.items():
        assert dev.max_in_flight == 1, path


class BoomDev(FakeDev):
    """FakeDev whose call fails when the input is the 'bad' payload."""

    def ioctl(self, fd, req, buf):
        super().ioctl(fd, req, buf)
        ins = self.ioctls[-1][1]
        if ins and ins[0][1] == b"\xef" * len(ins[0][1]):
            raise OSError(22, "ioctl refused")


def test_pool_error_drains_the_queue_so_waiters_do_not_hang(tmp_path):
    """A pooled failure stops the feed; steps never pulled must still
    release their producer events or a static waiter deadlocks and the
    real ChainError never surfaces."""
    pack = _pack(tmp_path)
    devs = {}

    def opener(path):
        devs[path] = BoomDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}, "bad": {"hex": "ef" * 32}},
        "steps": [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "bad"}, "outputs": {"4": "r"}},
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "q"}},
            {"engine": 0, "program": "p",
             "inputs": {"5": "q"}, "outputs": {"4": "s"}},
        ],
    }
    runner = ChainRunner(spec, opener)
    outcome = []

    def go():
        try:
            runner.run()
        except Exception as exc:
            outcome.append(exc)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(15)
    assert outcome, "run() deadlocked on a pool failure"
    assert isinstance(outcome[0], ChainError)
    assert "step 0 failed" in str(outcome[0])


def test_pool_step_output_feeds_a_later_static_step(tmp_path):
    """A pooled step's output still hands to a dependent static step
    through the producer event."""
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": 0, "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
        data={"x": {"hex": "11" * 32}},
    )
    runner.run()
    # the FakeDev transform xor's input by surface id: step 1's input
    # must be step 0's produced bytes, not the original data
    last_ioctl = devs["eng0"].ioctls[-1]
    data_in = last_ioctl[1][0][1]
    produced = bytes(b ^ 4 for b in b"\x11" * len(data_in))
    assert data_in == produced


def test_step_without_inputs_uses_the_embedded_call(tmp_path):
    runner, devs = _runner(
        tmp_path,
        steps=[{"program": "p", "outputs": {}}],
    )
    runner.run()
    dev = next(iter(devs.values()))
    assert dev.writes[1].startswith(b"call ")
    assert not dev.ioctls


def test_kern_slot_is_derived_from_section_2(tmp_path):
    pack = _pack(tmp_path, "c.anep", CLIP_PACK.read_bytes())
    devs = {}

    def opener(path):
        devs[path] = FakeDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0"],
        "programs": {"c": {"file": str(pack), "kern": "0x30060000"}},
        "steps": [{"program": "c", "outputs": {}}],
    }
    ChainRunner(spec, opener).run()
    assert b"kern" not in devs["eng0"].writes[0]
    assert devs["eng0"].writes[0].endswith(b"30060000 1\n")


def test_kern_pack_derives_the_kern_address(tmp_path):
    """A kern pack without an explicit kern IOVA retains at the derived
    address behind the text mapping (the emitter's own layout)."""
    pack = _pack(tmp_path, "c.anep", CLIP_PACK.read_bytes())
    spec = {
        "engines": ["eng0"],
        "programs": {"c": {"file": str(pack)}},
        "steps": [{"program": "c", "outputs": {}}],
    }
    dev = FakeDev()
    ChainRunner(spec, lambda p: Resident(p, dev)).run()
    assert dev.writes[0] == \
        b"retain c.anep 30000000 30010000 140 30018000 1\n"


def test_an_input_must_be_produced_before_use(tmp_path):
    runner, _devs = _runner(
        tmp_path,
        steps=[
            {"program": "p", "inputs": {"5": "later"},
             "outputs": {"4": "a"}},
            {"program": "p", "inputs": {"5": "a"},
             "outputs": {"4": "later"}},
        ],
    )
    with pytest.raises(ChainError, match="produced later"):
        runner.run()


def test_an_unknown_input_is_refused(tmp_path):
    runner, _devs = _runner(
        tmp_path,
        steps=[{"program": "p", "inputs": {"5": "ghost"},
                "outputs": {"4": "a"}}],
    )
    with pytest.raises(ChainError, match="never produced"):
        runner.run()


def test_outputs_need_explicit_inputs(tmp_path):
    runner, _devs = _runner(
        tmp_path,
        steps=[{"program": "p", "outputs": {"4": "a"}}],
    )
    with pytest.raises(ChainError, match="explicit inputs"):
        runner.run()


def test_embedded_input_surface_is_not_writable(tmp_path):
    """A pack built with --input has dir-0 surfaces with data; the
    multi-io ABI refuses them (the kernel's doff/dsize check)."""
    runner, _devs = _runner(
        tmp_path,
        programs={"p": {"file": str(_pack(tmp_path, "e.anep",
                                         EMBEDDED_PACK.read_bytes()))}},
        steps=[{"program": "p", "inputs": {"5": "x"},
                "outputs": {"4": "a"}}],
        data={"x": {"hex": "11" * 8}},
    )
    with pytest.raises(ChainError, match="plain input surface"):
        runner.run()


def _distinct_pack(tmp_path, name, cls=0):
    """One file per program name so fw_name (and thus the retain wire
    line) is unique; `cls` selects the IOVA slot class via a distinct
    bufs base (the fixture ladder steps 0x170000 per slot)."""
    spec = {"file": str(_pack(tmp_path, "%s.anep" % name))}
    if cls:
        spec["bufs"] = hex(0x30000000 + cls * 0x170000)
    return spec


def test_lru_evicts_the_oldest_program_at_the_slot_cap(tmp_path):
    """17 programs on one engine: the 17th retain frees program 0's
    handle first - free precedes retain so the freed IOVA slot never
    coexists with the incoming program. The "lru" policy is pinned:
    "opt" prefrees each single-use program right after its step."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(n + 1)}
    steps = [{"program": "p%d" % i, "outputs": {}}
             for i in range(n + 1)]
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "lru"})
    runner.run()
    writes = next(iter(devs.values())).writes
    retains = [w for w in writes if w.startswith(b"retain")]
    frees = [w for w in writes if w.startswith(b"free")]
    assert len(retains) == n + 1 and len(frees) == 1
    # The free is issued after 16 retains and before the 17th.
    assert writes.index(frees[0]) > writes.index(retains[n - 1])
    assert writes.index(frees[0]) < writes.index(retains[n])
    assert runner.stats[0]["retained"] == n + 1
    assert runner.stats[0]["evicted"] == 1
    assert runner.stats[0]["calls"] == n + 1


def test_lru_hit_marks_the_program_most_recent(tmp_path):
    """Re-calling the oldest program before the overflow keeps it
    resident; the next-oldest is evicted instead."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(n + 1)}
    steps = ([{"program": "p%d" % i, "outputs": {}} for i in range(n)]
             + [{"program": "p0", "outputs": {}},
                {"program": "p%d" % n, "outputs": {}}])
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "lru"})
    runner.run()
    writes = next(iter(devs.values())).writes
    retains = [w for w in writes if w.startswith(b"retain")]
    frees = [w for w in writes if w.startswith(b"free")]
    assert len(retains) == n + 1 and len(frees) == 1
    # p0 was re-touched, so p1's handle is the one freed. Handle for
    # p1 was the 2nd retain reply: FakeDev bumps its counter per retain.
    assert frees[0] == b"free %016x\n" % (0x100000001 + 1)
    assert runner.stats[0]["evicted"] == 1


def test_slot_cap_is_per_engine(tmp_path):
    """Two engines each hold a full slot table - 16 + 16 programs
    resident with no eviction."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(2 * n)}
    steps = [{"engine": i // n, "program": "p%d" % i, "outputs": {}}
             for i in range(2 * n)]
    runner, devs = _runner(tmp_path, steps,
                           engines=["eng0", "eng1"], programs=programs)
    runner.run()
    for path, dev in devs.items():
        assert not [w for w in dev.writes if w.startswith(b"free")]
    assert runner.stats[0]["retained"] == n
    assert runner.stats[1]["retained"] == n


def test_opt_evicts_the_farthest_next_use_at_the_slot_cap(tmp_path):
    """17 programs all reused in a second round: at the overflow the
    "opt" policy frees the resident whose next use is farthest out
    (p15 at step 32), not the LRU head (p0)."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(n + 1)}
    steps = ([{"program": "p%d" % i, "outputs": {}} for i in range(n)]
             + [{"program": "p%d" % n, "outputs": {}}]
             + [{"program": "p%d" % i, "outputs": {}}
                for i in range(n + 1)])
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "opt"})
    runner.run()
    writes = next(iter(devs.values())).writes
    retains = [w for w in writes if w.startswith(b"retain")]
    frees = [w for w in writes if w.startswith(b"free")]
    # p15's handle was the 16th retain reply; it is evicted at step 16
    # because its next use (step 32) is the farthest of all residents.
    assert frees[0] == b"free %016x\n" % (0x100000001 + n - 1)
    # p15 is retained a second time when step 32 runs it again.
    assert len(retains) == n + 2
    assert runner.stats[0]["evicted"] == 1
    assert runner.stats[0]["retained"] == n + 2


def test_recurrent_ab_counts_real_retains_across_laps(tmp_path):
    from ane_h18g_recurrent_ab import resident_ab

    programs = {name: _distinct_pack(tmp_path, name, i)
                for i, name in enumerate(("a", "b", "c", "d"))}
    steps = [{"program": name, "outputs": {}} for name in programs]
    runner, _ = _runner(tmp_path, steps, programs=programs,
                         spec_extra={"resident_slots": 3})
    result = resident_ab(runner.spec, laps=6, rounds=1, opener=runner.opener)
    assert result["digests_match"]
    assert len(result["arms"]["lru"]) == len(result["arms"]["recurrent"]) == 2
    for lru, recurrent in zip(result["arms"]["lru"], result["arms"]["recurrent"]):
        assert lru["calls"] == recurrent["calls"] == 24
        assert lru["evicted"] == lru["retained"] == 24
        assert recurrent["evicted"] == recurrent["retained"] == 8


def test_opt_prefree_reclaims_slots_before_the_next_retain(tmp_path):
    """A linear 18-program chain never overflows: each program's FREE
    is submitted right after its last use, so every retain finds room
    without an on-path eviction."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(n + 2)}
    steps = [{"program": "p%d" % i, "outputs": {}}
             for i in range(n + 2)]
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "opt"})
    runner.run()
    writes = next(iter(devs.values())).writes
    retains = [w for w in writes if w.startswith(b"retain")]
    frees = [w for w in writes if w.startswith(b"free")]
    assert len(retains) == n + 2
    assert runner.stats[0]["evicted"] == 0
    # p0..p16 are freed after their steps; p17's step is the plan's
    # last, left to the session teardown.
    assert len(frees) == n + 1
    assert runner.stats[0]["prefreed"] == n + 1


def test_opt_prefree_failure_halts_the_engine(tmp_path):
    """A FREE submitted ahead of time that fails halts the engine the
    same way an on-path eviction failure does: the next retain drains
    the future and raises."""
    n = ane_chain.ANE_H18_RES_SLOTS
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i)
                for i in range(n + 2)}
    steps = [{"program": "p%d" % i, "outputs": {}}
             for i in range(n + 2)]
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "opt"})
    runner._engine(0)  # open eagerly so the dev exists to flag
    devs["eng0"].fail_frees = 1
    try:
        runner.run()
    except ChainError as exc:
        assert "session halted" in str(exc)
    else:
        raise AssertionError("the failed free must halt the engine")


def test_resident_class_is_the_one_its_own_retain_used(tmp_path):
    """A pack swapped and re-retained on a second engine rewrites
    _classes[name], but the first engine's resident copy still sits in
    the original IOVA class. A same-class retain on engine 0 must free
    that copy first - the stale entry's stored class, not the new one,
    decides the collision (wB4)."""
    pack = _pack(tmp_path)
    runner, devs = _runner(
        tmp_path, [],
        engines=["eng0", "eng1"],
        programs={"p": {"file": str(pack)},
                  "q": {"file": str(pack)}})
    runner.load_programs()
    runner._retain(0, "p")
    cls0 = runner._classes["p"]
    # The layout changes before engine 1 retains the same name.
    runner.programs["p"]["spec"]["bufs"] = "0x31000000"
    runner._retain(1, "p")
    assert runner._classes["p"] != cls0
    # q resolves to p's ORIGINAL class; engine 0's stale p still occupies
    # that window, so the retain must free it first.
    runner._retain(0, "q")
    writes = devs["eng0"].writes
    frees = [w for w in writes if w.startswith(b"free")]
    retains = [w for w in writes if w.startswith(b"retain")]
    assert len(frees) == 1 and len(retains) == 2
    # The free sits between the two retains (both wires are identical,
    # so order is checked positionally).
    assert writes[0].startswith(b"retain")
    assert writes[1].startswith(b"free")
    assert writes[2].startswith(b"retain")
    assert runner.stats[0]["evicted"] == 1
    assert set(runner.slots[0]) == {"q"}


def test_unpinned_steps_shard_by_program_name(tmp_path):
    """With no explicit "engine" and distinct IOVA classes, a step lands
    on crc32(program) % len(engines) - stable across runs, so the
    program stays resident on one engine."""
    names = ["p%d" % i for i in range(8)]
    split = {}
    for name in names:
        split.setdefault(zlib.crc32(name.encode()) % 2, []).append(name)
    assert len(split) == 2  # sanity: the fixture names really shard
    programs = {name: _distinct_pack(tmp_path, name, i + 1)
                for i, name in enumerate(names)}
    steps = [{"program": name, "outputs": {}} for name in names]
    runner, devs = _runner(tmp_path, steps,
                           engines=["eng0", "eng1"], programs=programs)
    report = runner.run()
    for entry in report:
        assert entry["engine"] == \
            zlib.crc32(entry["program"].encode()) % 2
    assert set(devs) == {"eng0", "eng1"}


def test_a_repeated_program_keeps_its_shard(tmp_path):
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[{"program": "p", "outputs": {}},
               {"program": "p", "outputs": {}},
               {"program": "p", "outputs": {}}],
    )
    runner.run()
    home = zlib.crc32(b"p") % 2
    assert len(runner.slots[home]) == 1
    assert runner.stats[home]["retained"] == 1
    assert runner.stats[home]["calls"] == 3


def test_explicit_engine_overrides_the_shard(tmp_path):
    runner, devs = _runner(
        tmp_path,
        engines=["eng0", "eng1"],
        steps=[{"engine": 0, "program": "p", "outputs": {}}],
    )
    runner.run()
    home = zlib.crc32(b"p") % 2
    assert 0 in runner.slots
    assert home not in runner.slots or home == 0


def test_same_class_siblings_never_share_an_engine(tmp_path):
    """Two programs requesting the same IOVAs are assigned different
    home engines even when their hashes agree - the shard nudge keeps
    class siblings apart."""
    base = [n for n in ("a", "b", "c", "d", "e", "f")
            if zlib.crc32(n.encode()) % 2 == zlib.crc32(b"a") % 2]
    names = base[:2]  # same crc parity, same class (no bufs override)
    programs = {name: _distinct_pack(tmp_path, name)
                for name in names}
    steps = [{"program": name, "outputs": {}} for name in names]
    runner, devs = _runner(tmp_path, steps,
                           engines=["eng0", "eng1"], programs=programs)
    report = runner.run()
    assert {e["engine"] for e in report} == {0, 1}


@pytest.mark.parametrize("eviction", ["lru", "recurrent"])
def test_same_class_on_one_engine_forces_eviction(tmp_path, eviction):
    """Class siblings pinned to one engine: the incoming retain frees
    the resident sibling first - the colliding retain is never issued."""
    programs = {name: _distinct_pack(tmp_path, name)
                for name in ("p", "q")}  # same default class
    steps = [{"engine": 0, "program": "p", "outputs": {}},
             {"engine": 0, "program": "q", "outputs": {}}]
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": eviction})
    runner.run()
    writes = next(iter(devs.values())).writes
    retains = [w for w in writes if w.startswith(b"retain")]
    frees = [w for w in writes if w.startswith(b"free")]
    assert len(retains) == 2 and len(frees) == 1
    assert writes.index(frees[0]) < writes.index(retains[1])
    assert runner.stats[0]["evicted"] == 1


def test_resident_slots_override(tmp_path):
    programs = {"p%d" % i: _distinct_pack(tmp_path, "p%d" % i, i + 1)
                for i in range(3)}
    steps = [{"program": "p%d" % i, "outputs": {}} for i in range(3)]
    runner, devs = _runner(tmp_path, steps, programs=programs,
                           spec_extra={"eviction": "lru"})
    runner.spec["resident_slots"] = 2
    runner.slot_cap = 2
    runner.run()
    dev = next(iter(devs.values()))
    assert len([w for w in dev.writes if w.startswith(b"free")]) == 1
    assert runner.stats[0]["evicted"] == 1


def test_resident_slots_refuses_zero(tmp_path):
    spec = {"engines": ["eng0"], "programs": {}, "steps": [],
            "resident_slots": 0}
    with pytest.raises(ChainError, match="resident_slots"):
        ChainRunner(spec, lambda p: Resident(p, FakeDev()))


class FakeAccelDev:
    """A /dev/accel/accelN node: binary ioctls only (no ASCII); RETAIN_MEM
    hands back the next handle and stores the pinned blob per handle,
    CALL_ONE reports a digest computed from the retained pack's embedded
    input - a stripped record yields the zeroed-input digest, so tests
    catch a patch that ate an input it should have kept."""

    def __init__(self):
        self.ioctls = []
        self.mem = {}
        self.progs = {}
        self.next_addr = 0x2000
        self.handle = 0x200000000

    def open(self, path, flags):
        self.path = path
        return 9

    def close(self, fd):
        pass

    def write(self, fd, data):
        raise AssertionError("accel nodes take binary ioctls, not ASCII")

    def read(self, fd, size):
        raise AssertionError("accel nodes take binary ioctls, not ASCII")

    def pin(self, mem):
        ptr = ane_chain.OsDev().pin(mem)
        self.mem[ptr] = mem
        return ptr

    def ioctl(self, fd, req, buf):
        self.ioctls.append((req, bytes(buf), fd))
        if req == ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM:
            self.handle += 1
            ptr, size = struct.unpack_from("<QQ", buf, 48)
            blob = self.mem[ptr]
            self.progs[self.handle] = bytes(blob[:size])
            struct.pack_into("<Q", buf, 32, self.handle)
        elif req == ane_chain.DRM_IOCTL_ACCEL_RETAIN:
            self.handle += 1
            struct.pack_into("<Q", buf, 32, self.handle)
        elif req == ane_chain.DRM_IOCTL_ACCEL_CALL_ONE:
            handle = struct.unpack_from("<Q", buf, 8)[0]
            blob = self.progs.get(handle, b"")
            emb = b""
            if blob:
                _secs, ios = parse_anep(blob)
                for _bid, dirn, _s, doff, dsize in ios:
                    if dirn == 0 and dsize:
                        emb += blob[doff:doff + dsize]
            h = 0xcbf29ce484222325
            for (w,) in struct.iter_unpack("<I", emb or bytes(4)):
                h = ((h ^ w) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
            struct.pack_into("<QQ", buf, 16, 777, h)
        elif req == ane_chain.DRM_IOCTL_ACCEL_CALLM:
            n = struct.unpack_from("<I", buf, 8)[0]
            struct.pack_into("<QQII", buf, 144, 500 * n,
                             0xBEEF ^ n, n, 0)


def _pinned_blob(dev, ptr):
    return dev.mem[ptr]


def test_accel_resident_retain_mem_request_layout(tmp_path):
    """The 80-byte RETAIN_MEM request matches ane_h18_res_retain_mem_req:
    iovas first, out-handle at 32, prog ptr/size at 48/56 - and the
    embedded input record's (doff, dsize) are zeroed before submit."""
    blob = bytearray(EMBEDDED_PACK.read_bytes())
    _secs, ios = parse_anep(bytes(blob))
    dev = FakeAccelDev()
    eng = ane_chain.AccelResident("/dev/accel/accel0", dev).open()
    handle = eng.retain_mem(bytes(blob), 0x30000000, 0x30008000, 0x140,
                            0x30060000, 1)
    assert handle == dev.handle
    req, buf, _fd = dev.ioctls[0]
    assert req == ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM
    assert len(buf) == 80
    ver, flags, bufs, text, kern, _h, tc, ks, ptr, size = \
        struct.unpack_from("<IIQQQQIIQQ", buf, 0)
    assert (ver, flags, bufs, text, kern, tc, ks) == \
        (1, 0, 0x30000000, 0x30008000, 0x30060000, 0x140, 1)
    assert size == len(blob)
    pinned = _pinned_blob(dev, ptr)
    _magic, _ver, nsec, _nio = struct.unpack_from("<IIII", blob, 0)
    for i, (_bid, dirn, _s, doff, dsize) in enumerate(ios):
        if dirn == 0 and dsize:
            # The record's (doff, dsize) sit at +16/+24: zeroed in the
            # pinned copy, everything else intact.
            rec = 0x20 + (nsec + i) * 0x20
            assert struct.unpack_from("<QQ", pinned, rec + 16) == (0, 0)
            before = bytes(pinned)
            assert before[:rec + 16] == bytes(blob)[:rec + 16]
            assert before[rec + 32:] == bytes(blob)[rec + 32:]


def test_retain_mem_unembed_off_pins_the_blob_verbatim(tmp_path):
    """Embedded-call programs retain with input records intact so
    CALL_ONE feeds the pack's real embedded input."""
    blob = EMBEDDED_PACK.read_bytes()
    dev = FakeAccelDev()
    eng = ane_chain.AccelResident("/dev/accel/accel0", dev).open()
    eng.retain_mem(blob, 0x30000000, 0x30008000, 0x140, 0x30060000, 1,
                   unembed_inputs=False)
    _req, buf, _fd = dev.ioctls[0]
    ptr = struct.unpack_from("<Q", buf, 48)[0]
    assert bytes(_pinned_blob(dev, ptr)) == blob


def test_anep_unembed_only_patches_embedded_inputs():
    """Plain packs (no dir-0 data records) are returned untouched;
    only embedded input records lose their (doff, dsize)."""
    plain = bytearray(PACK.read_bytes())
    assert ane_chain._anep_unembed(plain) == 0
    assert plain == PACK.read_bytes()
    emb = bytearray(EMBEDDED_PACK.read_bytes())
    assert ane_chain._anep_unembed(emb) == 1
    _secs, ios = parse_anep(EMBEDDED_PACK.read_bytes())
    src = EMBEDDED_PACK.read_bytes()
    _m, _v, nsec, _n = struct.unpack_from("<IIII", src, 0)
    for i, (_bid, dirn, _s, _doff, _dsize) in enumerate(ios):
        rec = 0x20 + (nsec + i) * 0x20
        if dirn == 0 and _dsize:
            assert struct.unpack_from("<QQ", emb, rec + 16) == (0, 0)
        else:
            assert emb[rec:rec + 0x20] == src[rec:rec + 0x20]


def _build_anep(sec_datas, io_recs):
    """sec_datas [(sid, bytes)]; io_recs [(bid, dirn, size, data|None)]
    -> ANEP pack bytes, io data payloads embedded after the sections."""
    nsec, nio = len(sec_datas), len(io_recs)
    pos = 0x20 + (nsec + nio) * 0x20
    body = bytearray(pos)
    secs = []
    for sid, data in sec_datas:
        off = len(body)
        body += data
        body += bytes(-len(body) % 16)
        secs.append((sid, len(data), off))
    ios = []
    for bid, dirn, size, data in io_recs:
        if data is None:
            ios.append((bid, dirn, size, 0, 0))
        else:
            doff = len(body)
            body += data
            body += bytes(-len(body) % 16)
            ios.append((bid, dirn, size, doff, len(data)))
    out = struct.pack("<4sIIIQQ", b"ANEP", 1, nsec, nio, len(body), 0)
    for sid, size, off in secs:
        out += struct.pack("<IIQQQ", sid, 0, size, off, 0)
    for bid, dirn, size, doff, dsize in ios:
        out += struct.pack("<IIQQQ", bid, dirn, size, doff, dsize)
    return out + bytes(body[pos:])


def test_runner_unembed_flag_follows_the_step_kind(tmp_path):
    """The unembed set is the surface ids the steps feed, not the
    program: the bound-call ABI EINVALs per requested surface, so a
    bound call on a plain surface leaves every embedded input record
    intact - including for a program used both ways, whose CALL_ONE
    then still runs on its real embedded input."""
    x_in = bytes(range(256)) * 32
    y_in = bytes(range(255, -1, -1)) * 32
    mixed = _build_anep(
        [(1, bytes(0x60))],
        [(5, 0, 0x8000, x_in),        # embedded input, never bound
         (7, 0, 0x8000, y_in),        # second embedded input
         (6, 0, 0x8000, None),        # plain input    -> bindable
         (4, 1, 0x8000, None)])       # output
    programs = {"e": {"file": str(_pack(tmp_path, "e.anep",
                                        EMBEDDED_PACK.read_bytes()))},
                "b": {"file": str(_pack(tmp_path, "b.anep", mixed))},
                "x": {"file": str(_pack(tmp_path, "x.anep", mixed))}}
    dev = FakeAccelDev()
    spec = {
        "engines": ["/dev/accel/accel0"],
        "programs": programs,
        "data": {"d": {"hex": "11" * 8}},
        "steps": [
            {"program": "e", "outputs": {}},
            {"program": "b", "inputs": {"6": "d"}, "outputs": {"4": "o"}},
            {"program": "x", "outputs": {}},
            {"program": "x", "inputs": {"6": "d"}, "outputs": {"4": "o2"}},
        ],
    }
    runner = ChainRunner(spec, lambda p: ane_chain.AccelResident(p, dev))
    runner.load_programs()
    assert runner.programs["e"]["unembed"] == ()
    assert runner.programs["b"]["unembed"] == {6}
    assert runner.programs["x"]["unembed"] == {6}
    runner.run()
    # Every pinned blob is verbatim - no bound step ever feeds an
    # embedded surface, so no record is un-embedded (wB4's mixed-use
    # regression: the embedded call on x must see its real input).
    pinned = [_pinned_blob(dev, struct.unpack_from("<Q", buf, 48)[0])
              for req, buf, _f in dev.ioctls
              if req == ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM]
    assert bytes(pinned[0]) == EMBEDDED_PACK.read_bytes()
    assert bytes(pinned[1]) == mixed
    assert bytes(pinned[2]) == mixed
    # x's embedded call digests the REAL embedded inputs (5+7), proving
    # the preserved records reached CALL_ONE.
    want = 0xcbf29ce484222325
    for (w,) in struct.iter_unpack("<I", x_in + y_in):
        want = ((want ^ w) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    x_call = next(e for e in runner.report
                  if e["program"] == "x" and e["step"] == 2)
    assert int(x_call["digest"], 16) == want


def test_anep_unembed_per_surface_selection():
    """_anep_unembed(blob, ids) zeroes only the named surfaces' records;
    a bound step feeding one embedded surface leaves the rest intact."""
    x_in = bytes(range(256)) * 32
    y_in = bytes(range(255, -1, -1)) * 32
    blob = bytearray(_build_anep(
        [(1, bytes(0x60))],
        [(5, 0, 0x8000, x_in),
         (7, 0, 0x8000, y_in),
         (6, 0, 0x8000, None),
         (4, 1, 0x8000, None)]))
    src = bytes(blob)
    _m, _v, nsec, _n = struct.unpack_from("<IIII", blob, 0)
    rec = lambda i: 0x20 + (nsec + i) * 0x20
    assert ane_chain._anep_unembed(blob, {5}) == 1
    assert struct.unpack_from("<QQ", blob, rec(0) + 16) == (0, 0)
    assert blob[rec(1):rec(1) + 0x20] == src[rec(1):rec(1) + 0x20]
    # And a second pass un-embeds 7 without touching anything else.
    assert ane_chain._anep_unembed(blob, {7}) == 1
    assert struct.unpack_from("<QQ", blob, rec(1) + 16) == (0, 0)
    assert blob[rec(2):] == src[rec(2):]


def test_accel_resident_call_one_and_free(tmp_path):
    """CALL_ONE's digest is a real function of the retained pack's
    embedded input: the verbatim pack hashes its payload, a pack whose
    input record was un-embedded hashes the zeroed surface."""
    blob = EMBEDDED_PACK.read_bytes()
    _secs, ios = parse_anep(blob)
    emb = b"".join(blob[d:d + ds] for _b, dn, _s, d, ds in ios
                   if dn == 0 and ds)
    want = 0xcbf29ce484222325
    for (w,) in struct.iter_unpack("<I", emb):
        want = ((want ^ w) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    dev = FakeAccelDev()
    eng = ane_chain.AccelResident("/dev/accel/accel0", dev).open()
    h1 = eng.retain_mem(blob, 0x30000000, 0x30008000, 0x140, 0x30060000,
                        1, unembed_inputs=False)
    latency, digest = eng.call(h1)
    assert (latency, digest) == (777, want)
    h2 = eng.retain_mem(blob, 0x30000000, 0x30008000, 0x140, 0x30060000,
                        1)   # unembed_inputs=True strips the record
    _lat, digest2 = eng.call(h2)
    assert digest2 != digest    # zeroed input -> different result
    eng.free(h1)
    eng.free(h2)
    reqs = [r for r, _b, _f in dev.ioctls]
    assert reqs == [ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM,
                    ane_chain.DRM_IOCTL_ACCEL_CALL_ONE,
                    ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM,
                    ane_chain.DRM_IOCTL_ACCEL_CALL_ONE,
                    ane_chain.DRM_IOCTL_ACCEL_FREE,
                    ane_chain.DRM_IOCTL_ACCEL_FREE]


def test_open_resident_picks_the_transport(tmp_path):
    assert isinstance(ane_chain.open_resident("/dev/accel/accel1"),
                      ane_chain.AccelResident)
    assert isinstance(ane_chain.open_resident("/sys/kernel/debug/ane/resident"),
                      Resident)


def test_accel_callm_request_layout_and_roundtrip():
    """The 168-byte CALLM request matches ane_h18_res_callm_io: n at
    offset 8, handles[16] at 16, latency/digest/done/reserved1 at
    144/152/160/164 - and AccelResident.callm returns (ns, digest, done)
    like the debugfs verb."""
    dev = FakeAccelDev()
    eng = ane_chain.AccelResident("/dev/accel/accel0", dev).open()
    ns, digest, done = eng.callm([0x1111, 0x2222, 0x3333])
    assert (ns, digest, done) == (1500, 0xBEEF ^ 3, 3)
    req, buf, _fd = dev.ioctls[0]
    assert req == ane_chain.DRM_IOCTL_ACCEL_CALLM
    assert len(buf) == 168
    ver, flags, n, r0 = struct.unpack_from("<IIII", buf, 0)
    handles = struct.unpack_from("<16Q", buf, 16)
    assert (ver, flags, n, r0) == (1, 0, 3, 0)
    assert handles[:3] == (0x1111, 0x2222, 0x3333)
    assert handles[3:] == (0,) * 13
    with pytest.raises(ChainError):
        eng.callm([])
    with pytest.raises(ChainError):
        eng.callm(list(range(ane_chain.ANE_H18_RES_CALLM_MAX + 1)))


def test_runner_uses_retain_mem_on_accel_engines(tmp_path):
    """An accel engine retains straight from the pack bytes - no
    /lib/firmware staging - and records residency stats."""
    dev = FakeAccelDev()
    spec = {
        "engines": ["/dev/accel/accel0"],
        "programs": {"p": {"file": str(_pack(tmp_path))}},
        "steps": [{"program": "p", "outputs": {}}],
    }
    ChainRunner(spec, lambda p: ane_chain.AccelResident(p, dev)).run()
    reqs = [r for r, _b, _f in dev.ioctls]
    assert ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM in reqs
    assert ane_chain.DRM_IOCTL_ACCEL_CALL_ONE in reqs


def test_runner_skips_retain_mem_when_env_set(tmp_path, monkeypatch):
    """ANE_NO_RETAIN_MEM=1 avoids RETAIN_MEM (omarchy-ane#824 skewed .ko)."""
    monkeypatch.setenv("ANE_NO_RETAIN_MEM", "1")
    dev = FakeAccelDev()
    spec = {
        "engines": ["/dev/accel/accel0"],
        "programs": {"p": {"file": str(_pack(tmp_path)), "fw_name": "p.anep"}},
        "steps": [{"program": "p", "outputs": {}}],
    }
    ChainRunner(spec, lambda p: ane_chain.AccelResident(p, dev)).run()
    reqs = [r for r, _b, _f in dev.ioctls]
    assert ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM not in reqs
    assert ane_chain.DRM_IOCTL_ACCEL_RETAIN in reqs


def test_load_programs_keeps_no_pack_bytes(tmp_path):
    """load_programs keeps parsed metadata + the path, not the pack
    bytes: the pool bounds resident handles, not host memory."""
    r = ChainRunner({"engines": ["eng0"],
                     "programs": {"p": {"file": str(_pack(tmp_path))}},
                     "steps": []},
                    lambda p: Resident(p, FakeDev()))
    r.load_programs()
    assert "data" not in r.programs["p"]
    assert r.programs["p"]["file"].endswith(".anep")


def test_debugfs_run_never_rereads_pack_bytes(tmp_path):
    """Once loaded, a debugfs run does not touch the pack file at all -
    the bytes are only for a memory retain, which debugfs never does."""
    pack = _pack(tmp_path)
    spec = {"engines": ["eng0"],
            "programs": {"p": {"file": str(pack)}},
            "steps": [{"program": "p", "outputs": {}}]}
    r = ChainRunner(spec, lambda p: Resident(p, FakeDev()))
    r.load_programs()
    pack.unlink()
    r.run()


def test_accel_retain_rereads_pack_on_demand(tmp_path):
    """The memory retain reads the pack at retain time, not at load:
    unlinking it after load fails the run at the retain, not earlier."""
    pack = _pack(tmp_path)
    spec = {"engines": ["/dev/accel/accel0"],
            "programs": {"p": {"file": str(pack)}},
            "steps": [{"program": "p", "outputs": {}}]}
    r = ChainRunner(spec,
                    lambda p: ane_chain.AccelResident(p, FakeAccelDev()))
    r.load_programs()
    pack.unlink()
    with pytest.raises(ChainError, match="No such file"):
        r.run()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_pack_swap_after_load_retains_and_calls_the_new_pack(tmp_path):
    """An ANEP replaced on disk after load_programs is retained by its
    own bytes: layout and surface tables are parsed from the exact
    buffer RETAIN_MEM pins, so a step naming the swapped-in surface
    runs and a step naming the stale one is refused before any call
    reaches the engine (wB4 round 4: load-time metadata + lazy bytes
    let a swapped pack retain surface 7 while emitting calls for
    stale surface 6)."""
    pack_a = _build_anep([(1, bytes(0x60))],
                         [(6, 0, 0x8000, None), (4, 1, 0x8000, None)])
    pack_b = _build_anep([(1, bytes(0x60))],
                         [(7, 0, 0x8000, None), (4, 1, 0x8000, None)])
    path = _pack(tmp_path, "p.anep", pack_a)
    dev = FakeAccelDev()
    spec = {
        "engines": ["/dev/accel/accel0"],
        "programs": {"p": {"file": str(path)}},
        "data": {"d": {"hex": "11" * 8}},
        "steps": [{"program": "p", "inputs": {"7": "d"},
                   "outputs": {"4": "o"}},
                  {"program": "p", "inputs": {"6": "d"},
                   "outputs": {"4": "o2"}}],
    }
    runner = ChainRunner(spec, lambda p: ane_chain.AccelResident(p, dev))
    runner.load_programs()
    runner.load_data()
    path.write_bytes(pack_b)  # swap after metadata load
    with pytest.raises(ChainError, match="not a plain input surface"):
        runner.run()
    # The pinned blob is the swapped pack, and the only call issued
    # names its real input surface (7): nothing was emitted for stale
    # surface 6.
    pinned = [_pinned_blob(dev, struct.unpack_from("<Q", buf, 48)[0])
              for req, buf, _f in dev.ioctls
              if req == ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM]
    assert bytes(pinned[0]) == pack_b
    calls = [buf for req, buf, _f in dev.ioctls
             if req == ane_chain.DRM_IOCTL_ACCEL_CALL_MULTI_IO]
    assert len(calls) == 1
    assert struct.unpack_from("<I", calls[0], 24)[0] == 7
    assert runner.report[0]["step"] == 0


class BusyFreeAccelDev(FakeAccelDev):
    """An accel node whose lifecycle FREE always fails - the kernel-side
    residency table can no longer be trusted after that."""

    def ioctl(self, fd, req, buf):
        if req == ane_chain.DRM_IOCTL_ACCEL_FREE:
            self.ioctls.append((req, bytes(buf), fd))
            raise OSError(errno.EBUSY, "device or resource busy")
        super().ioctl(fd, req, buf)


def test_a_failed_free_halts_the_engine_session(tmp_path):
    """The slot leaves the table only after FREE succeeds: an EBUSY
    free keeps the resident entry, marks the engine's session dead,
    and every later step on it is refused before any ioctl goes out
    (wB4 round 6). The other engine's session runs to completion."""
    programs = {name: _distinct_pack(tmp_path, name)
                for name in ("p", "q", "r")}  # same default class
    steps = [{"engine": 0, "program": "p", "outputs": {}},
             {"engine": 0, "program": "q", "outputs": {}},
             {"engine": 0, "program": "r", "outputs": {}},
             {"engine": 1, "program": "r", "outputs": {}}]
    devs = {}
    spec = {"engines": ["/dev/accel/accel0", "/dev/accel/accel1"],
            "programs": programs, "steps": steps}
    runner = ChainRunner(
        spec, lambda p: ane_chain.AccelResident(
            p, devs.setdefault(p, BusyFreeAccelDev())))
    # p retains + calls on engine 0; q's step tries to evict p and the
    # FREE fails; r's step on engine 0 is refused before any ioctl.
    with pytest.raises(ChainError, match="step 1 failed"):
        runner.run()
    # p's entry never left the table - the free did not succeed.
    assert set(runner.slots[0]) == {"p"}
    dev0 = devs["/dev/accel/accel0"]
    reqs = [req for req, _b, _f in dev0.ioctls]
    retains = [r for r in reqs if r == ane_chain.DRM_IOCTL_ACCEL_RETAIN_MEM]
    calls = [r for r in reqs if r == ane_chain.DRM_IOCTL_ACCEL_CALL_ONE]
    frees = [r for r in reqs if r == ane_chain.DRM_IOCTL_ACCEL_FREE]
    assert len(retains) == 1 and len(calls) == 1 and len(frees) == 1
    assert runner.stats[1]["calls"] == 1


class RefusingFreeDev(FakeDev):
    """A debugfs resident node that refuses the free verb."""

    def write(self, fd, data):
        if data.startswith(b"free"):
            self.writes.append(data)
            self.replies.append(b"busy\n")
            return
        super().write(fd, data)


def test_a_refused_debugfs_free_also_halts_the_session(tmp_path):
    """The same halt applies on the ASCII transport: Resident.free
    raises ChainError when the reply is not "ok", and a refused free
    keeps the slot, marks the session dead and refuses every later
    step on it before any wire traffic (wB4 round 7)."""
    programs = {name: _distinct_pack(tmp_path, name)
                for name in ("p", "q", "r")}  # same default class
    steps = [{"program": "p", "outputs": {}},
             {"program": "q", "outputs": {}},
             {"program": "r", "outputs": {}}]
    pack = _pack(tmp_path)
    dev = RefusingFreeDev()
    spec = {"engines": ["eng0"], "programs": programs, "steps": steps}
    runner = ChainRunner(spec, lambda p: Resident(p, dev))
    with pytest.raises(ChainError, match="step 1 failed"):
        runner.run()
    # p's entry never left the table; q and r never reached the wire
    # (one retain + one call + the refused free only).
    assert set(runner.slots[0]) == {"p"}
    assert [w.split()[0] for w in dev.writes] == [
        b"retain", b"call", b"free"]
    assert 0 in runner._dead


class SlowCloseDev(FakeDev):
    delay = 0.0

    def close(self, fd):
        time.sleep(self.delay)
        super().close(fd)


class FailingCloseDev(SlowCloseDev):
    def close(self, fd):
        time.sleep(self.delay)
        raise OSError("close refused")


def _two_engine_spec(tmp_path):
    pack = _pack(tmp_path)
    return {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": 0, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": 1, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "b"}},
        ],
    }


def test_engine_closes_overlap(tmp_path):
    """A session close frees every retained program serially inside the
    kernel (~26 ms each on t8152), so the engines must close in
    parallel: the wall is one drain, not the sum of them."""
    spec = _two_engine_spec(tmp_path)

    def opener(path):
        dev = SlowCloseDev()
        dev.delay = 0.15
        return Resident(path, dev)

    t0 = time.monotonic()
    ChainRunner(spec, opener).run()
    assert time.monotonic() - t0 < 0.15 * 2 - 0.04


def test_a_failing_close_still_closes_the_other_engine(tmp_path):
    """The parallel close runs every engine's teardown even when one
    close raises; the first close error surfaces after all joins."""
    closed = []

    class RecordingSlowDev(SlowCloseDev):
        def close(self, fd):
            time.sleep(self.delay)
            closed.append(fd)
            super().close(fd)

    spec = _two_engine_spec(tmp_path)
    devs = {}

    def opener(path):
        dev = FailingCloseDev() if path == "eng0" else RecordingSlowDev()
        dev.delay = 0.05
        devs[path] = dev
        return Resident(path, dev)

    with pytest.raises(OSError, match="close refused"):
        ChainRunner(spec, opener).run()
    assert closed == [7]


def test_keep_open_reuses_residency_across_runs(tmp_path):
    """With keep_open the sessions and retained packs survive the run:
    a second run() reuses the residency - no re-retain, no close - so
    repeated runs of one spec skip the ~550 ms retain+teardown cycle
    measured on t8152 (receipts/2026-12-21-w82-m6-chain-parclose)."""
    spec = _two_engine_spec(tmp_path)
    devs = {}

    def opener(path):
        dev = FakeDev()
        devs[path] = dev
        return Resident(path, dev)

    r = ChainRunner(spec, opener)
    r.run(keep_open=True)
    first = {k: bytes(v) for k, v in r.surfaces.items()}
    r.run(keep_open=True)
    assert {k: bytes(v) for k, v in r.surfaces.items()} == first
    assert len(devs) == 2
    for dev in devs.values():
        retains = [w for w in dev.writes if w.startswith(b"retain")]
        frees = [w for w in dev.writes if w.startswith(b"free")]
        assert len(retains) == 1 and not frees
        assert len(dev.ioctls) == 2
    r.close()


def test_run_reopens_fresh_sessions_after_close(tmp_path):
    """A closed runner is reusable: run() after the teardown opens new
    sessions and re-retains instead of touching dead handles."""
    spec = _two_engine_spec(tmp_path)
    opened = []

    def opener(path):
        dev = FakeDev()
        opened.append((path, dev))
        return Resident(path, dev)

    r = ChainRunner(spec, opener)
    r.run()
    r.run()
    assert len(opened) == 4
    for _path, dev in opened:
        retains = [w for w in dev.writes if w.startswith(b"retain")]
        assert len(retains) == 1


def _engine_runner(engines):
    return ChainRunner({"engines": engines, "programs": {}, "steps": []}, opener=lambda p: None)


def test_an_out_of_range_engine_index_is_refused_by_name():
    r = _engine_runner(["eng0", "eng1"])
    with pytest.raises(ChainError, match="out of range"):
        r._step_engine({"engine": 5, "program": "sq"})
    with pytest.raises(ChainError, match="out of range"):
        r._step_engine({"engine": 2, "program": "sq"})


def test_a_negative_engine_index_cannot_alias_the_last_engine():
    r = _engine_runner(["eng0", "eng1"])
    with pytest.raises(ChainError, match="out of range"):
        r._step_engine({"engine": -1, "program": "sq"})


def test_a_non_integer_engine_is_refused():
    r = _engine_runner(["eng0", "eng1"])
    with pytest.raises(ChainError, match="must be an integer"):
        r._step_engine({"engine": "0", "program": "sq"})
    with pytest.raises(ChainError, match="must be an integer"):
        r._step_engine({"engine": True, "program": "sq"})


def test_an_engine_less_spec_is_refused_before_the_shard_math():
    r = _engine_runner([])
    with pytest.raises(ChainError, match="no engines"):
        r._step_engine({"program": "sq"})


def test_explicit_and_default_engines_still_resolve():
    r = _engine_runner(["eng0", "eng1"])
    assert r._step_engine({"engine": 1, "program": "sq"}) == 1
    single = _engine_runner(["eng0"])
    assert single._step_engine({"program": "sq"}) == 0


def test_dry_run_lists_a_pool_step(monkeypatch, tmp_path, capsys):
    # "engine": "pool" is a documented step engine; the --dry-run listing
    # calls _step_engine on every step and must print it, not raise.
    pack = _pack(tmp_path)
    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
        ],
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    monkeypatch.setattr(sys, "argv", ["ane_chain", str(path), "--dry-run"])
    assert ane_chain.main() == 0
    assert "engine pool" in capsys.readouterr().out
def test_run_refuses_an_emit_naming_no_produced_surface(tmp_path):
    """An emit alias no step produces (and no data entry fills) used to
    die on a bare KeyError after the run; it refuses up front like the
    'input is never produced' check beside it."""
    spec = {"engines": [], "steps": [], "programs": {}, "data": {},
            "emit": {"ghost": str(tmp_path / "g.bin")}}
    with pytest.raises(ChainError):
        ChainRunner(spec, lambda p: None).run()
    # An emit of a data alias stays legal (the input is written back).
    spec = {"engines": [], "steps": [], "programs": {},
            "data": {"x": {"hex": "abcd"}},
            "emit": {"x": str(tmp_path / "x.bin")}}
    ChainRunner(spec, lambda p: None).run()
    assert (tmp_path / "x.bin").read_bytes() == bytes.fromhex("abcd")


def test_call_multi_lru_keeps_recent_shapes(monkeypatch):
    monkeypatch.setattr(ane_chain, "_PLANS_MAX", 2)
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    for n in (1, 2, 1, 3, 1, 2):
        res.call_multi(1, [(5, b"x" * n)], [(4, 4)])
        assert len(res._plans) <= 2
    pins = [outs[0][1] for _, _, outs in dev.ioctls]
    assert pins[0] is pins[2] is pins[4]
    assert pins[1] is not pins[5]


def test_bucket_sequence_length():
    assert [ane_chain.bucket_sequence_length(n, 6) for n in (1, 6, 7)] == [6, 6, 12]
    for n, step in ((-1, 6), (0, 6), (1, 0), (1, -1), (1, 1.5), (1.5, 6)):
        with pytest.raises(ChainError):
            ane_chain.bucket_sequence_length(n, step)


@pytest.mark.parametrize("resident", [Resident, ane_chain.AccelResident])
def test_call_multi_buckets_keep_exact_wire_lengths(resident):
    class BothDev(FakeDev):
        def ioctl(self, fd, req, buf):
            super().ioctl(fd, ane_chain.ANE_H18_IOC_CALL_MULTI_IO, buf)

    dev = BothDev()
    res = resident("eng0", dev).open()
    for n in (7, 5, 8, 9):
        data = memoryview(bytes(range(n)))
        _, _, out = res.call_multi(1, [(5, data)], [(4, n), (6, n - 1)],
                                   bucket_bytes=8)
        buf, ins, outs = dev.ioctls[-1]
        assert struct.unpack_from("<II", buf, 24) == (5, n)
        assert ins == [(5, bytes(data))]
        assert [(sid, size) for sid, _, size in outs] == [(4, n), (6, n - 1)]
        assert out == [bytes(x ^ 4 for x in data), bytes(x ^ 6 for x in data[:-1])]
    pins = [outs[0][1] for _, _, outs in dev.ioctls]
    assert pins[0] is pins[1] is pins[2]
    assert pins[2] is not pins[3]
    assert len(res._plans) == 2


def test_call_multi_shorter_readonly_views_keep_scratch_capacity():
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    buffers = []
    for n in (16, 4, 12):
        payload = bytes([n]) * n
        data = memoryview(payload).cast("H")
        res.call_multi(1, [(5, data)], [(4, n)], bucket_bytes=16)
        req, ins, _ = dev.ioctls[-1]
        assert ins == [(5, payload)]
        buffers.append(dev.mem[struct.unpack_from("<Q", req, 32)[0]])
        assert len(buffers[-1]) == 16
    assert buffers[0] is buffers[1] is buffers[2]


@pytest.mark.parametrize("resident", [Resident, ane_chain.AccelResident])
def test_dual_pool_reuses_private_buffers_without_exposing_them(resident):
    from ane_engine_pool import EnginePool

    overlap = threading.Barrier(2, timeout=5)

    class DualDev(FakeDev):
        def ioctl(self, fd, req, buf):
            overlap.wait()
            super().ioctl(fd, ane_chain.ANE_H18_IOC_CALL_MULTI_IO, buf)

    sessions = [resident(name, DualDev()).open() for name in ("e0", "e1")]

    def submit(session, engine, job):
        return session.call_multi(1, [(5, bytes([job]))], [(4, 8)],
                                  copy_outputs=job not in (2, 3))

    result = EnginePool(sessions).run(iter(range(6)), submit)
    for job, (ns, digest, outputs) in enumerate(result.results):
        assert (ns, digest) == (4242, 0xdeadbeef)
        assert outputs == ([] if job in (2, 3) else [bytes([job ^ 4]) * 8])
    pins = [[outs[0][1] for _, _, outs in s.dev.ioctls] for s in sessions]
    for first, second, third in pins:
        assert first is second is third
    assert pins[0][0] is not pins[1][0]


def test_call_multi_bucket_keys_isolate_surfaces_and_exact_calls():
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    for sid, size in ((5, 7), (6, 7), (5, 9)):
        res.call_multi(1, [(sid, bytes(size))], [(4, 5)], bucket_bytes=8)
    assert len(res._plans) == 3
    assert res.call_multi(1, [(5, bytes(8))], [(4, 8)])[2] == [b"\x04" * 8]
    with pytest.raises(ChainError):
        res.call_multi(1, [(5, b"x")], [(4, 5)], bucket_bytes=0)
    assert len(dev.ioctls) == 4


def test_call_multi_ab_matches_shape_traces(monkeypatch, capsys):
    import ane_call_multi_ab

    monkeypatch.setattr(sys, "argv", ["ane_call_multi_ab", "--laps", "4"])
    assert ane_call_multi_ab.main() == 0
    report = capsys.readouterr().out
    assert "homogeneous exact plans=1" in report
    assert "homogeneous bucketed plans=1" in report
    assert "heterogeneous exact plans=4" in report
    assert "heterogeneous bucketed plans=1" in report


def test_call_multi_reuses_the_plan_across_calls():
    """The second call with the same io signature repacks only the header
    and the input descriptors: output buffers and pins are built once."""
    class CountDev(FakeDev):
        def __init__(self):
            super().__init__()
            self.pin_calls = 0

        def pin(self, mem):
            self.pin_calls += 1
            return super().pin(mem)

    dev = CountDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    res.call_multi(handle, [(5, b"\x11" * 64)], [(4, 128)])
    res.call_multi(handle, [(5, b"\x22" * 64)], [(4, 128)])
    # call 1: 1 input pin + 1 output pin; call 2: the input pin only
    assert dev.pin_calls == 3
    buf1, _ins1, outs1 = dev.ioctls[0]
    buf2, _ins2, outs2 = dev.ioctls[1]
    # identical requests except the input descriptor's pinned pointer
    assert buf1[:32] == buf2[:32]
    assert buf1[40:] == buf2[40:]
    # the output buffer is the same pinned object on both calls
    assert outs1[0][1] is outs2[0][1]
    assert outs2[0][2] == 128


@pytest.mark.parametrize("as_view", [False, True])
def test_call_multi_pins_contiguous_writable_inputs_in_place(as_view):
    """Bytearrays and C-contiguous writable views need no input copy."""
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    data = bytearray(b"\x33" * 64)
    payload = memoryview(data).cast("H") if as_view else data
    res.call_multi(handle, [(5, payload)], [(4, 128)])
    _buf, ins, _outs = dev.ioctls[0]
    assert ins == [(5, b"\x33" * 64)]
    sid, ln, ptr = struct.unpack_from("<IIQ", dev.ioctls[0][0], 24)
    assert (sid, ln) == (5, 64)
    assert dev.mem[ptr] is payload


def test_call_multi_packs_a_strided_writable_view_before_pinning():
    class ContiguousDev(FakeDev):
        def pin(self, mem):
            if isinstance(mem, memoryview):
                assert mem.c_contiguous
            return super().pin(mem)

    dev = ContiguousDev()
    res = Resident("eng0", dev).open()
    payload = memoryview(bytearray(b"AxBxCx"))[::2]

    res.call_multi(1, [(5, payload)], [(4, 6)])
    res.call_multi(1, [(5, payload)], [(4, 6)])

    assert [ins for _, ins, _ in dev.ioctls] == [[(5, b"ABC")]] * 2
    ptrs = [struct.unpack_from("<Q", buf, 32)[0] for buf, _, _ in dev.ioctls]
    assert dev.mem[ptrs[0]] is dev.mem[ptrs[1]]
    assert isinstance(dev.mem[ptrs[0]], bytearray)


def test_call_multi_clears_the_abi_tail_and_unwritten_output_on_reuse():
    class PartialDev(FakeDev):
        def ioctl(self, fd, req, buf):
            assert len(buf) == 304
            assert buf[280:] == bytes(24)
            if not self.ioctls:
                super().ioctl(fd, req, buf)
                # Simulate a backend changing the entire result tail.
                struct.pack_into("<II", buf, 296, 0x55, 0xAA)
                return
            ptr = struct.unpack_from("<Q", buf, 160)[0]
            self.mem[ptr][0] = 0x42
            struct.pack_into("<Q", buf, 280, 9000)  # no digest copied back

    dev = PartialDev()
    res = Resident("eng0", dev).open()
    assert res.call_multi(1, [(5, b"a")], [(4, 4)]) == (4242, 0xdeadbeef, [b"eeee"])
    assert res.call_multi(1, [(5, b"b")], [(4, 4)]) == (9000, 0, [b"B\x00\x00\x00"])


def test_call_multi_drops_a_plan_after_a_partial_ioctl_error():
    class CopyErrorDev(FakeDev):
        call_multi_full_output = True

        def ioctl(self, fd, req, buf):
            if len(self.ioctls) == 1:
                ptr = struct.unpack_from("<Q", buf, 160)[0]
                self.mem[ptr][0] = 0xff
                self.ioctls.append(None)
                raise OSError(errno.EFAULT, "partial output copy")
            super().ioctl(fd, req, buf)

    dev = CopyErrorDev()
    res = Resident("eng0", dev).open()
    res.call_multi(1, [(5, b"a")], [(4, 4)])
    with pytest.raises(OSError, match="partial output copy"):
        res.call_multi(1, [(5, b"b")], [(4, 4)])
    assert not res._plans

    assert res.call_multi(1, [(5, b"c")], [(4, 4)]) == (4242, 0xdeadbeef, [b"gggg"])
    assert dev.ioctls[0][2][0][1] is not dev.ioctls[2][2][0][1]


@pytest.mark.parametrize("resident", [Resident, ane_chain.AccelResident])
def test_call_multi_and_free_hold_the_plan_lock_and_evict_only_the_freed_handle(resident):
    class LockedDev(FakeDev):
        def write(self, fd, data):
            assert res._call_lock._is_owned()
            super().write(fd, data)

        def ioctl(self, fd, req, buf):
            assert res._call_lock._is_owned()
            if req != ane_chain.DRM_IOCTL_ACCEL_FREE:
                super().ioctl(fd, ane_chain.ANE_H18_IOC_CALL_MULTI_IO, buf)

    res = resident("eng0", LockedDev()).open()
    for handle, nbytes in ((1, 4), (1, 8), (2, 4)):
        res.call_multi(handle, [(5, b"a")], [(4, nbytes)])
    old = next(plan for key, plan in res._plans.items() if key[0] == 1)
    res.free(1)
    assert {key[0] for key in res._plans} == {2}

    # The kernel may reuse an ID. The new handle must get a new output buffer.
    res.call_multi(1, [(5, b"b")], [(4, 4)])
    new = next(plan for key, plan in res._plans.items() if key[0] == 1)
    assert new[1][0] is not old[1][0]
    res.close()
    assert not res._plans


def test_call_multi_returns_bytes_for_every_output():
    dev = FakeDev()
    res = Resident("eng0", dev).open()
    handle = res.retain("p.anep", 0x30000000, 0x30008000, 0x140, 0, 0)
    _lat, _dg, outs = res.call_multi(handle, [(5, b"\x07" * 64)],
                                   [(4, 128), (6, 32)])
    assert all(type(o) is bytes for o in outs)
    assert outs[0] == bytes(b ^ 4 for b in b"\x07" * 128)
    assert outs[1] == bytes(b ^ 6 for b in b"\x07" * 32)


def test_osdev_pin_gives_bytes_their_own_data_address():
    """OsDev.pin on bytes returns the object's data pointer: a read-only
    input pins with no copy (verified, not assumed)."""
    import ctypes
    data = b"\x5a" * 32
    addr = ane_chain.OsDev().pin(data)
    assert ctypes.string_at(addr, 8) == b"\x5a" * 8
    # a second pin of the same object is the same address: no copy
    assert ane_chain.OsDev().pin(data) == addr
