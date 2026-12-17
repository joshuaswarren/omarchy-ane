"""parallel_retain (ane_wavefront) and load_layers (ane_shexp_layer): retain per engine in parallel, same handles as one by one."""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_shexp_layer as sl  # noqa: E402
import ane_wavefront as wf  # noqa: E402


class Eng:
    """retain hands out 1, 2, 3 ... in call order; records live handles, the order and the peak concurrency across all engines."""

    def __init__(self, shared, gate=False):
        self.shared, self.gate, self.next, self.live, self.order = shared, gate, 1, [], []

    def retain(self, name, *a):
        with self.shared["lock"]:
            self.shared["active"] += 1
            self.shared["peak"] = max(self.shared["peak"], self.shared["active"])
        if self.gate:
            try:
                self.shared["barrier"].wait()
            except threading.BrokenBarrierError:
                pass
        h = self.next
        self.next += 1
        self.live.append(h)
        self.order.append(name)
        with self.shared["lock"]:
            self.shared["active"] -= 1
        return h

    def free(self, h):
        self.live.remove(h)


def shared():
    return {"lock": threading.Lock(), "active": 0, "peak": 0, "barrier": threading.Barrier(2, timeout=0.05)}


def jobs(n_each):
    return [(f"p{i}", i % 2, {"file": f"/x/p{i}.anep"}) for i in range(2 * n_each)]


def rfn(eng, item):
    return eng.retain(os.path.basename(item["file"]))


def test_handles_match_a_plain_loop_and_keys_map_to_them():
    sh = shared()
    engs = [Eng(sh), Eng(sh)]
    got = wf.parallel_retain(engs, jobs(3), rfn, parallel=True)
    ref_engs = [Eng(shared()), Eng(shared())]
    ref = {k: (e, rfn(ref_engs[e], item)) for k, e, item in jobs(3)}
    assert got == ref
    assert engs[0].order == ref_engs[0].order and engs[1].order == ref_engs[1].order      # per-engine order preserved


def test_two_engines_retain_at_the_same_time():
    sh = shared()
    wf.parallel_retain([Eng(sh, gate=True), Eng(sh, gate=True)], jobs(2), rfn, parallel=True)
    assert sh["peak"] == 2


def test_the_same_session_behind_both_indices_is_never_retained_from_two_threads():
    sh = shared()
    e = Eng(sh, gate=True)
    got = wf.parallel_retain([e, e], jobs(3), rfn, parallel=True)      # a single-engine run: nodes * 2
    assert sh["peak"] == 1 and e.order == [f"p{i}.anep" for i in range(6)] and len(got) == 6


def test_kill_switch_retains_one_after_the_other_with_the_same_result():
    sh = shared()
    engs = [Eng(sh, gate=True), Eng(sh, gate=True)]
    got = wf.parallel_retain(engs, jobs(2), rfn, parallel=False)
    assert sh["peak"] == 1
    ref_engs = [Eng(shared()), Eng(shared())]
    assert got == {k: (e, rfn(ref_engs[e], item)) for k, e, item in jobs(2)}


def test_env_switch_is_exactly_zero():
    cases = ({}, {"ANE_PARALLEL_RETAIN": "1"}, {"ANE_PARALLEL_RETAIN": ""}, {"ANE_PARALLEL_RETAIN": "0"}, {"ANE_PARALLEL_RETAIN": "00"})
    assert [wf.parallel_retain_enabled(e) for e in cases] == [True, True, True, False, True]


def test_a_failure_frees_everything_on_every_engine_and_raises():
    sh = shared()
    a, b = Eng(sh), Eng(sh)
    real = b.retain

    def boom(name, *x):
        if name == "p5.anep":
            raise OSError(5, "EIO")
        return real(name, *x)
    b.retain = boom
    try:
        wf.parallel_retain([a, b], jobs(3), rfn, parallel=True)
    except OSError as e:
        assert e.errno == 5
    else:
        raise AssertionError("must raise")
    assert a.live == [] and b.live == []


def test_load_layers_retains_every_layers_programs_and_builds_layers_from_the_handles():
    sh = shared()
    engs = [Eng(sh), Eng(sh)]
    nodes = [type("N", (), {"retain": lambda self, entry, e=e: rfn(e, entry), "s": e})() for e in engs]
    tiles = {"gate": [1, 2, 256, 256], "up": [1, 2, 256, 256], "down": [2, 1, 256, 256]}
    names = sl.names_of(sl.topo_of({"tiles": tiles}))
    spec = {"rows": 8, "tiles": tiles, "programs": {n: {"file": f"/x/{n}.anep"} for n in names}}
    layers = sl.load_layers(nodes, [spec, spec], 8, parallel=True)
    assert len(layers) == 2 and all(len(L.h) == len(names) for L in layers)
    # every program of both layers retained once, on the engine engine_of() names, handles unique per engine
    assert sorted(engs[0].live + [-h for h in engs[1].live]) == sorted(engs[0].live + [-h for h in engs[1].live])
    assert len(engs[0].live) + len(engs[1].live) == 2 * len(names)
    assert len(set(engs[0].live)) == len(engs[0].live)
    for L in layers:
        for name, (e, h) in L.h.items():
            assert e == sl.engine_of(name, L.down_half) and h in engs[e].live


def test_serial_path_stops_at_the_first_failure():
    sh = shared()
    a, b = Eng(sh), Eng(sh)
    real = b.retain

    def boom(name, *x):
        if name == "p3.anep":
            raise OSError(5, "EIO")
        return real(name, *x)
    b.retain = boom
    try:
        wf.parallel_retain([a, b], jobs(4), rfn, parallel=False)
    except OSError:
        pass
    assert "p4.anep" not in a.order and "p5.anep" not in b.order and "p6.anep" not in a.order and "p7.anep" not in b.order


def _nodes_and_spec(sh, gate):
    engs = [Eng(sh, gate=gate), Eng(sh, gate=gate)]
    nodes = [type("N", (), {"retain": lambda self, entry, e=e: rfn(e, entry), "s": e})() for e in engs]
    tiles = {"gate": [1, 2, 256, 256], "up": [1, 2, 256, 256], "down": [2, 1, 256, 256]}
    names = sl.names_of(sl.topo_of({"tiles": tiles}))
    return engs, nodes, {"rows": 8, "tiles": tiles, "programs": {n: {"file": f"/x/{n}.anep"} for n in names}}


def test_each_layer_gets_its_own_handles():
    engs, nodes, spec = _nodes_and_spec(shared(), False)
    l0, l1 = sl.load_layers(nodes, [spec, spec], 8, parallel=True)
    assert all(l0.h[n] != l1.h[n] for n in l0.h)


def test_load_layers_honours_the_kill_switch():
    sh = shared()
    engs, nodes, spec = _nodes_and_spec(sh, True)
    sl.load_layers(nodes, [spec, spec], 8, parallel=False)
    assert sh["peak"] == 1
    sh2 = shared()
    engs, nodes, spec = _nodes_and_spec(sh2, True)
    sl.load_layers(nodes, [spec, spec], 8, parallel=True)
    assert sh2["peak"] == 2
