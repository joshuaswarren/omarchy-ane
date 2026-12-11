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


class FakeAccel:
    """AccelResident stand-in for the /dev/accel retain_mem path."""

    instances = []

    def __init__(self, path):
        self.path = path
        self.retained = []
        self.freed = []
        self.handle = 0x200000000
        self.digests = {}
        self.fail_call_on = None
        FakeAccel.instances.append(self)

    def open(self):
        return self

    def close(self):
        pass

    def retain_mem(self, blob, bufs, text, text_const, kern, kern_slot):
        self.handle += 1
        self.retained.append((bufs, kern_slot))
        self.digests[self.handle] = 0xcafe
        return self.handle

    def call_multi(self, handle, ins, outs):
        if self.fail_call_on == len(self.retained):
            raise OSError(5, "Input/output error")
        return 4242, self.digests[handle], b""

    def free(self, handle):
        self.freed.append(handle)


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
    # every handle freed: 3 solo + 3 co-resident
    check("free-by-default", sorted(dev.frees) ==
          sorted(h for h in dev.digests), dev.frees)

    dev = FakeDev()
    code, res = _run(dev, _spec(tmp, ["keepme"]), extra=("--keep",))
    check("--keep exit", code == 0, code)
    check("--keep ring not freed", len(dev.frees) == 1, dev.frees)

    dev = FakeDev()
    dev.fail_on_retain = 7  # 4 solo retains pass, 3rd ring retain fails
    code, res = _run(dev, _spec(tmp, ["a", "b", "c", "d"]))
    check("retain-fail exit", code == 1, code)
    check("reach", res["retained"] == 2, res["retained"])
    check("failed_at", res["failed_at"]["name"] == "c" and
          res["failed_at"]["phase"] == "retain", res["failed_at"])
    check("live-still-called", res["calls_ok"] == 2, res["calls_ok"])

    # solo pass failing early also reports
    dev = FakeDev()
    dev.fail_on_retain = 3
    code, res = _run(dev, _spec(tmp, ["a", "b", "c", "d"]))
    check("solo-retain-fail exit", code == 1, code)
    check("solo-retain phase", res["failed_at"]["phase"] == "solo-retain",
          res["failed_at"])
    check("solo-retain reach", res["retained"] == 0, res["retained"])

    # co-resident ring digest differing from the solo baseline fails
    dev = FakeDev()
    n = {"c": 0}

    def flip_ring(fd, req, buf):
        n["c"] += 1
        handle = struct.unpack_from("<Q", buf, 8)[0]
        struct.pack_into("<QQ", buf, 280, 4242,
                         0xdeadbeef if n["c"] == 1 else 0xbad)
    dev.ioctl = flip_ring
    code, res = _run(dev, _spec(tmp, ["f"]), calls=1)
    check("solo-mismatch exit", code == 1, code)
    check("solo_match false", res["solo_match"] is False,
          res.get("solo_match"))

    code, res = _run(FakeDev(), tmp / "nope.json")
    check("missing-spec exit", code == 2, code)

    # call-failure break: a ring call raises -> phase "call" on that
    # program, exit 1
    dev = FakeDev()
    calls = {"n": 0}
    orig_ioctl = dev.ioctl

    def flaky(fd, req, buf):
        calls["n"] += 1
        if calls["n"] == 4:  # 2 solo + first ring call pass, second fails
            raise OSError(5, "Input/output error")
        orig_ioctl(fd, req, buf)
    dev.ioctl = flaky
    code, res = _run(dev, _spec(tmp, ["a", "b"]), calls=2)
    check("call-fail exit", code == 1, code)
    check("call-fail phase", res["failed_at"]["phase"] == "call",
          res["failed_at"])
    check("call-fail name", res["failed_at"]["name"] == "a",
          res["failed_at"])
    check("call-fail calls_ok", res["calls_ok"] == 1, res["calls_ok"])

    # /dev/accel path exercises retain_mem with the pack blob
    FakeAccel.instances.clear()
    spec = _spec(tmp, ["x", "y"])
    argv = ["sweep", "--engine", "/dev/accel/accel0", "--spec", str(spec),
            "--calls", "1"]
    out = io.StringIO()
    with unittest.mock.patch.object(ane_resident_sweep, "AccelResident",
                                    FakeAccel), \
         unittest.mock.patch.object(ane_resident_sweep.os, "geteuid",
                                    lambda: 0), \
         unittest.mock.patch.object(sys, "argv", argv), \
         unittest.mock.patch.object(sys, "stdout", out):
        code = ane_resident_sweep.main()
    res = json.loads(out.getvalue())
    ac = FakeAccel.instances[0]
    check("accel exit", code == 0, res)
    check("accel retains", len(ac.retained) == 4, ac.retained)  # 2 solo + 2 ring
    check("accel freed all", sorted(ac.freed) == sorted(ac.digests),
          ac.freed)
    check("accel solo_match", res["solo_match"] is True, res["solo_match"])

print("PASS ane_resident_sweep FakeDev cases")
