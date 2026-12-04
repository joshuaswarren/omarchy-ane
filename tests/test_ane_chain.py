#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""The H18 chain runner (tools/ane_chain.py), verified on a fake resident
fd - no silicon: the ASCII retain/call/free protocol, the CALL_MULTI_IO
request layout against ane_h18_res_uapi.h, output->input handoff across
chain steps, and per-engine parallelism."""

import struct
import sys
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


def _runner(tmp_path, steps, engines=None, data=None, programs=None):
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


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
