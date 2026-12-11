#!/usr/bin/env python3
"""FakeDev coverage for tools/ane_resident_sweep.py: co-resident
retains at disjoint windows, retain-failure reach reporting, per-call
free-by-default cleanup, and the solo-baseline digest check.
Offline, no hardware, no pytest.
"""
import io
import json
import struct
import sys
import tempfile
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ane_resident_sweep  # noqa: E402
from ane_chain import ANE_H18_IOC_CALL_MULTI_IO  # noqa: E402

PACK = ROOT / "tests" / "fixtures" / "h18-relu" / "pack-plain.anep"


class FakeDev:
    """Debugfs resident node: ASCII retain replies + call_multi ioctl."""

    def __init__(self):
        self.replies = []
        self.mem = {}
        self.retains = []
        self.frees = []
        self.next_addr = 0x1000
        self.handle = 0x100000000
        self.fail_on_retain = None
        self.digests = {}  # handle -> fixed call digest

    def open(self, path, flags):
        return 7

    def close(self, fd):
        pass

    def write(self, fd, data):
        toks = data.decode().strip().split()
        if toks[0] == "retain":
            self.retains.append(toks)
            if len(self.retains) == self.fail_on_retain:
                self.replies.append(b"busy\n")
            else:
                self.handle += 1
                self.digests[self.handle] = 0xdeadbeef
                self.replies.append(("%016x" % self.handle).encode() + b"\n")
        elif toks[0] == "free":
            self.frees.append(int(toks[1], 16))
            self.replies.append(b"ok\n")

    def read(self, fd, size):
        return self.replies.pop(0) if self.replies else b""

    def pin(self, mem):
        self.next_addr += 0x1000
        self.mem[self.next_addr] = mem
        return self.next_addr

    def ioctl(self, fd, req, buf):
        assert req == ANE_H18_IOC_CALL_MULTI_IO
        handle = struct.unpack_from("<Q", buf, 8)[0]
        struct.pack_into("<QQ", buf, 280, 4242,
                         self.digests.get(handle, 0xdeadbeef))


def _spec(tmp, names):
    programs = {}
    for i, name in enumerate(names):
        p = tmp / ("%s.anep" % name)
        p.write_bytes(PACK.read_bytes())
        programs[name] = {"file": str(p),
                          "bufs": hex(0x30000000 + i * 0x100000)}
    s = tmp / "spec.json"
    s.write_text(json.dumps({"programs": programs}))
    return s


def _run(dev, spec, calls=1, extra=()):
    argv = ["sweep", "--engine", "/sys/kernel/debug/ane0/resident",
            "--spec", str(spec), "--calls", str(calls)] + list(extra)
    out = io.StringIO()
    with unittest.mock.patch.object(ane_resident_sweep, "OsDev",
                                    lambda *a, **k: dev), \
         unittest.mock.patch.object(ane_resident_sweep.os, "geteuid",
                                    lambda: 0), \
         unittest.mock.patch.object(sys, "argv", argv), \
         unittest.mock.patch.object(sys, "stdout", out):
        code = ane_resident_sweep.main()
    return code, json.loads(out.getvalue())


def check(name, cond, detail=""):
    if not cond:
        print("FAIL %s %s" % (name, detail))
        sys.exit(1)
    print("ok %s" % name)


with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)

    dev = FakeDev()
    code, res = _run(dev, _spec(tmp, ["a", "b", "c"]), calls=2)
    check("all-packs-coresident exit", code == 0, code)
    check("retained", res["retained"] == 3, res["retained"])
    check("calls_ok", res["calls_ok"] == 6, res["calls_ok"])
    check("solo_match", res["solo_match"] is True, res["solo_match"])
    bufs = [int(t[2], 16) for t in dev.retains]
    check("distinct windows", len(set(bufs)) == 3, bufs)
    check("free-by-default", sorted(dev.frees) ==
          sorted(h for h in dev.digests), dev.frees)

    dev = FakeDev()
    code, res = _run(dev, _spec(tmp, ["keepme"]), extra=("--keep",))
    check("--keep exit", code == 0, code)
    check("--keep no free", dev.frees == [], dev.frees)

    dev = FakeDev()
    dev.fail_on_retain = 3
    code, res = _run(dev, _spec(tmp, ["a", "b", "c", "d"]))
    check("retain-fail exit", code == 1, code)
    check("reach", res["retained"] == 2, res["retained"])
    check("failed_at", res["failed_at"]["name"] == "c" and
          res["failed_at"]["phase"] == "retain", res["failed_at"])
    check("live-still-called", res["calls_ok"] == 2, res["calls_ok"])

    dev = FakeDev()
    code, res = _run(dev, _spec(tmp, ["e"]), calls=1)
    first = dev.retains and dev.digests
    # corrupt the first program's co-resident ring digest after solo
    dev.digests[dev.handle] = 0xbad
    # rebuild run manually: retain again and flip before ring
    dev2 = FakeDev()
    orig_ioctl = dev2.ioctl

    def flip_once(fd, req, buf):
        handle = struct.unpack_from("<Q", buf, 8)[0]
        solo = handle in dev2.seen_solo
        if not solo:
            dev2.seen_solo.add(handle)
        struct.pack_into("<QQ", buf, 280, 4242,
                         0xdeadbeef if not solo else 0xbad)
    dev2.seen_solo = set()
    dev2.ioctl = flip_once
    code, res = _run(dev2, _spec(tmp, ["f"]), calls=1)
    check("solo-mismatch exit", code == 1, code)
    check("solo_match false", res["solo_match"] is False,
          res.get("solo_match"))

    code, res = _run(FakeDev(), tmp / "nope.json")
    check("missing-spec exit", code == 2, code)

print("PASS ane_resident_sweep FakeDev cases")
