import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_resident_sweep
from ane_chain import ANE_H18_IOC_CALL_MULTI_IO

ROOT = Path(__file__).resolve().parents[1]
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
        struct.pack_into("<QQ", buf, 280, 4242, 0xdeadbeef)


def _spec(tmp_path, names):
    programs = {}
    for i, name in enumerate(names):
        p = tmp_path / ("%s.anep" % name)
        p.write_bytes(PACK.read_bytes())
        programs[name] = {"file": str(p),
                          "bufs": hex(0x30000000 + i * 0x100000)}
    s = tmp_path / "spec.json"
    s.write_text(json.dumps({"programs": programs}))
    return s


def _run(monkeypatch, tmp_path, dev, spec, calls=1, extra=()):
    monkeypatch.setattr(ane_resident_sweep, "OsDev",
                        lambda *a, **k: dev)
    monkeypatch.setattr(ane_resident_sweep.os, "geteuid", lambda: 0)
    argv = ["sweep", "--engine", "/sys/kernel/debug/ane0/resident",
            "--spec", str(spec), "--calls", str(calls)] + list(extra)
    monkeypatch.setattr(sys, "argv", argv)
    out = []

    class Cap:
        def write(self, s):
            out.append(s)

    monkeypatch.setattr(sys, "stdout", Cap())
    code = ane_resident_sweep.main()
    return code, json.loads("".join(out))


def test_all_packs_coresident(monkeypatch, tmp_path):
    dev = FakeDev()
    spec = _spec(tmp_path, ["a", "b", "c"])
    code, res = _run(monkeypatch, tmp_path, dev, spec, calls=2)
    assert code == 0
    assert res["retained"] == 3
    assert res["calls_ok"] == 6
    assert res["solo_match"] is True
    assert len(res["handles"]) == 3
    # every retain carried its own iova_bufs window (arg 2 of the line)
    bufs = [int(t[2], 16) for t in dev.retains]
    assert len(set(bufs)) == 3
    # frees are the default; --keep opts out (3 solo + 3 ring frees)
    assert len(dev.frees) == 6


def test_retain_failure_reports_reach(monkeypatch, tmp_path):
    dev = FakeDev()
    dev.fail_on_retain = 7  # 4 solo retains pass, 3rd ring retain fails
    spec = _spec(tmp_path, ["a", "b", "c", "d"])
    code, res = _run(monkeypatch, tmp_path, dev, spec)
    assert code == 1
    assert res["retained"] == 2
    assert res["failed_at"]["name"] == "c"
    assert res["failed_at"]["phase"] == "retain"
    # the two live handles still got called before the report
    assert res["calls_ok"] == 2


def test_missing_spec_exits_2(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv",
                        ["sweep", "--engine", "e0", "--spec",
                         str(tmp_path / "nope.json")])
    monkeypatch.setattr(ane_resident_sweep.os, "geteuid", lambda: 0)
    assert ane_resident_sweep.main() == 2
