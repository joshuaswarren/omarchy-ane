"""Self-test for profile-dual.py: fake engines and fake ane_stats files, no hardware.

Checks the engine-to-stats-node detection in both orders and that a corrupted digest aborts the run.
usage: python3 selftest-profile-dual.py   (from a checkout; uses tools/ next to the receipts directory)
"""
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "tools"))
import ane_chain  

spec = importlib.util.spec_from_file_location("prof", HERE / "profile-dual.py")
prof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prof)

import tempfile
TMP = Path(tempfile.mkdtemp(prefix="profile-dual-selftest-"))


class Engine:
    def __init__(self, base, stats, dev_ns=300_000, host_ns=20_000, bad_digest=False):
        self.base, self.stats, self.dev_ns, self.host_ns, self.bad = base, Path(stats), dev_ns, host_ns, bad_digest
        self.live = []
        self.lock = threading.Lock()
        self.calls = 0
        self.stats.write_text("busy_ns 0\njobs 0\n")

    def open(self):
        return self

    def retain(self, *a):
        self.live.append(self.base + len(self.live) + 1)
        return self.live[-1]

    def close(self):
        pass

    def free(self, h):
        pass

    def call(self, h):
        t_end = time.perf_counter_ns() + self.dev_ns + self.host_ns
        while time.perf_counter_ns() < t_end:
            pass
        with self.lock:
            self.calls += 1
            b, j = (int(x.split()[1]) for x in self.stats.read_text().strip().split("\n"))
            self.stats.write_text("busy_ns %d\njobs %d\n" % (b + self.dev_ns, j + 1))
        d = (h * 0x9E3779B97F4A7C15) & ((1 << 64) - 1)
        if self.bad and self.calls > 20 and self.calls % len(self.live) == 0:
            d ^= 1
        return self.dev_ns, d


def run(swap=False, bad=False):
    s_a, s_b = TMP / "stats_a", TMP / "stats_b"
    e0 = Engine(0x1000, s_b if swap else s_a, bad_digest=False)
    e1 = Engine(0x2000, s_a if swap else s_b, bad_digest=bad)
    spec_p = TMP / "spec.json"
    spec_p.write_text(json.dumps({"programs": [{"file": "p%d.anep" % i, "runProg": {"bufs": "0x1", "text": "0x2", "text_const": "0x3", "kern": "0x4", "kern_slot": 1}} for i in range(8)]}))
    out = TMP / "out.json"
    import glob as g
    orig_glob, orig_open = g.glob, ane_chain.open_resident
    paths = ["/sys/kernel/debug/ane/resident", "/sys/kernel/debug/ane1/resident"]
    nodes = [str(s_a), str(s_b)]
    g.glob = lambda pat: paths if "debug" in pat else nodes
    ane_chain.open_resident = lambda p: [e0, e1][paths.index(p)]
    sys.argv = ["profile-dual.py", "--spec", str(spec_p), "--n", "4", "--blocks", "3", "--out", str(out)]
    try:
        prof.main()
    finally:
        g.glob, ane_chain.open_resident = orig_glob, orig_open
    return json.loads(out.read_text())


print("=== normal order")
r = run()
assert r["stats_mapping"] == [0, 1], r["stats_mapping"]
print("=== swapped stats order (engine 0 owns the second node)")
r = run(swap=True)
assert r["stats_mapping"] == [1, 0], r["stats_mapping"]
print("=== a corrupted digest must abort")
try:
    run(bad=True)
    raise AssertionError("did not abort")
except RuntimeError as exc:
    print("aborted:", exc)
print("ALL OK")
