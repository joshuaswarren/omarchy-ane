#!/usr/bin/env python3
"""FakeDev coverage for tools/ane_shexp_layer.py + ane_shexp_build.py:
the 48-tile topology and engine split, spec-driven retain layout, the
S-row call surface contract, and the full matvec orchestration checked
against a composed reference over per-tile scalar "weights". Offline,
no hardware, no pytest.
"""
import json
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ane_chain  # noqa: E402
import ane_shexp_layer as L  # noqa: E402
import ane_shexp_build as B  # noqa: E402

IN_DESC = 24          # MULTI_REQ: 5 header fields then 8 input triples
OUT_DESC = IN_DESC + 8 * 16


class FakeDev:
    """Per-tile scalar weights: y = x * w(name) on call_multi."""

    def __init__(self):
        self.mem = {}
        self.next_addr = 0x1000
        self.retains = []
        self.names = {}   # handle -> tile name
        self.calls = []
        self.attempts = 0
        self.fail_on_call = None

    def open(self, path, flags):
        return 7

    def close(self, fd):
        pass

    def write(self, fd, data):
        toks = data.decode().strip().split()
        if toks[0] == "retain":
            self.retains.append(toks)
            handle = 0x100000000 + len(self.retains)
            self.names[handle] = Path(toks[1]).name
            self.replies = [("%016x\n" % handle).encode()]
        elif toks[0] == "free":
            self.replies = [b"ok\n"]

    def read(self, fd, size):
        return self.replies.pop(0)

    def pin(self, mem):
        self.next_addr += 0x1000
        self.mem[self.next_addr] = mem
        return self.next_addr

    def ioctl(self, fd, req, buf):
        assert req == ane_chain.ANE_H18_IOC_CALL_MULTI_IO
        handle = struct.unpack_from("<Q", buf, 8)[0]
        # attempts must count up front: two engine threads can both pass a
        # "len(calls) == fail_on_call" check before either appends, which
        # would skip the injected failure and make the test flaky.
        self.attempts += 1
        if self.fail_on_call is not None and self.attempts > self.fail_on_call:
            raise OSError(5, "EIO")
        sid, ilen, iaddr = struct.unpack_from("<IIQ", buf, IN_DESC)
        _osid, olen, oaddr = struct.unpack_from("<IIQ", buf, OUT_DESC)
        name = self.names[handle]
        tile = re.search(r"(gu|gate|up|down)-n\d+-k\d+",
                         name).group(0)
        w = 1.0 + (abs(hash(tile)) % 7)         # per-tile scalar in [1,8)
        x = np.frombuffer(bytes(self.mem[iaddr][:ilen]), np.float16)
        # outputs can be wider than inputs (N > K); tile the input to
        # the requested output length so the fake stays deterministic
        y = (np.resize(x, olen // 2) * w).astype(np.float16).tobytes()
        self.mem[oaddr][:olen] = y[:olen]
        struct.pack_into("<QQ", buf, 280, 1000, 0xBEEF)
        self.calls.append(handle)


def w_of(name):
    return 1.0 + (abs(hash(name)) % 7)


def spec(tmp, s, names, tiles=None):
    progs = {}
    for i, n in enumerate(names):
        progs[n] = {"file": "q4sx8-l00-%s.anep" % n,
                    "bufs": hex(0x30000000 + i * 0x01000000),
                    "text": hex(0x30040000 + i * 0x01000000),
                    "text_const": "0x280",
                    "kern": hex(0x30048000 + i * 0x01000000),
                    "kern_slot": 1}
    p = tmp / "spec.json"
    doc = {"rows": s, "programs": progs}
    if tiles:
        doc["tiles"] = tiles
    p.write_text(json.dumps(doc))
    return p


def make_layer(s=8, fail_on_call=None, tiles=None):
    dev = FakeDev()
    dev.fail_on_call = fail_on_call
    nodes = [L.Node(ane_chain.Resident("dbg0", dev).open()),
             L.Node(ane_chain.Resident("dbg1", dev).open())]
    with tempfile.TemporaryDirectory() as td:
        topo = ({m: tuple(t) for m, t in tiles.items()}
                if tiles else L.DEFAULT_TILES)
        sp = json.loads(spec(Path(td), s, L.names_of(topo), tiles).read_text())
    return dev, L.Layer(nodes, sp, s)


NAMES48 = L.names_of(L.DEFAULT_TILES)


class TestTopology(unittest.TestCase):
    def test_48_tiles_24_per_engine(self):
        self.assertEqual(len(NAMES48), 48)
        self.assertEqual(sum(L.engine_of(n, 4) == 0 for n in NAMES48), 24)
        self.assertEqual(sum(L.engine_of(n, 4) == 1 for n in NAMES48), 24)

    def test_engine_split(self):
        self.assertEqual(L.engine_of("gate-n0-k0", 4), 0)
        self.assertEqual(L.engine_of("up-n0-k0", 4), 1)
        self.assertEqual(L.engine_of("down-n3-k1", 4), 0)
        self.assertEqual(L.engine_of("down-n4-k0", 4), 1)


class TestOrchestration(unittest.TestCase):
    def test_run_matches_composed_reference(self):
        s = 8
        dev, layer = make_layer(s)
        rng = np.random.default_rng(7)
        x8 = (rng.standard_normal((s, 2048)) * 0.25).astype(np.float16)
        got = layer.run(x8)
        # composed reference over per-tile scalar weights
        g = np.zeros((s, 512)); u = np.zeros((s, 512))
        d = np.zeros((s, 2048))
        def tile_out(x, name):   # the fake rounds each call to fp16
            return (x * w_of(name)).astype(np.float16).astype(np.float32)
        for nb in range(2):
            for kb in range(8):
                xs = x8[:, kb * 256:(kb + 1) * 256].astype(np.float32)
                g[:, nb * 256:(nb + 1) * 256] += tile_out(xs, "gate-n%d-k%d" % (nb, kb))
                u[:, nb * 256:(nb + 1) * 256] += tile_out(xs, "up-n%d-k%d" % (nb, kb))
        hid = (L.silu(g) * u).astype(np.float16)
        for nb in range(8):
            for kb in range(2):
                xs = hid[:, kb * 256:(kb + 1) * 256].astype(np.float32)
                d[:, nb * 256:(nb + 1) * 256] += tile_out(xs, "down-n%d-k%d" % (nb, kb))
        np.testing.assert_allclose(got, d, rtol=0, atol=0.5)
        self.assertEqual(len(dev.calls), 48)

    def test_call_surface_is_s_times_512(self):
        s = 8
        dev, layer = make_layer(s)
        lens = []
        orig = L.Node.call
        def spy(node, h, x, y_len):
            lens.append((x.nbytes, y_len))
            return orig(node, h, x, y_len)
        L.Node.call = spy
        try:
            layer.run(np.zeros((s, 2048), np.float16))
        finally:
            L.Node.call = orig
        self.assertTrue(lens)
        for in_b, out_b in lens:
            self.assertEqual((in_b, out_b), (s * 512, s * 512))

    def test_call_failure_propagates(self):
        dev, layer = make_layer(fail_on_call=3)
        with self.assertRaises(OSError):
            layer.run(np.zeros((8, 2048), np.float16))

    def test_retain_args_from_spec(self):
        dev, _layer = make_layer()
        self.assertEqual(len(dev.retains), 48)
        toks = dev.retains[0]
        self.assertEqual(toks[0], "retain")
        self.assertTrue(toks[1].startswith("q4sx8-l00-"))
        self.assertEqual(toks[2], "30000000")   # %x: bare hex
        self.assertEqual(toks[3], "30040000")
        self.assertEqual(toks[4], "280")
        self.assertEqual(toks[5], "30048000")
        self.assertEqual(toks[6], "1")


WIDE_TILES = {"gate": (1, 2, 512, 1024), "up": (1, 2, 512, 1024),
              "down": (2, 1, 1024, 512)}


class TestWideTopology(unittest.TestCase):
    def test_wide_is_6_tiles_3_per_engine(self):
        names = L.names_of(WIDE_TILES)
        self.assertEqual(len(names), 6)
        self.assertEqual(sum(L.engine_of(n, 1) == 0 for n in names), 3)
        self.assertEqual(sum(L.engine_of(n, 1) == 1 for n in names), 3)

    def test_wide_run_matches_composed_reference(self):
        s = 8
        dev, layer = make_layer(s, tiles=WIDE_TILES)
        rng = np.random.default_rng(7)
        x8 = (rng.standard_normal((s, 2048)) * 0.25).astype(np.float16)
        got = layer.run(x8)

        def tile_out(x, name, n):
            # mirrors the fake: input tiled to s*n elements, then x*w
            xf = np.resize(x.astype(np.float16), s * n)
            return ((xf * w_of(name)).astype(np.float16)
                    .astype(np.float32).reshape(s, n))
        g = np.zeros((s, 512)); u = np.zeros((s, 512))
        for kb in range(2):
            xs = x8[:, kb * 1024:(kb + 1) * 1024]
            g += tile_out(xs, "gate-n0-k%d" % kb, 512)
            u += tile_out(xs, "up-n0-k%d" % kb, 512)
        hid = (L.silu(g) * u).astype(np.float16)
        d = np.zeros((s, 2048))
        for nb in range(2):
            d[:, nb * 1024:(nb + 1) * 1024] += tile_out(
                hid, "down-n%d-k0" % nb, 1024)
        np.testing.assert_allclose(got, d, rtol=0, atol=0.5)
        self.assertEqual(len(dev.calls), 6)


FUSED_TILES = {"gu": (1, 2, 1024, 1024), "down": (2, 1, 1024, 512)}


class TestFusedTopology(unittest.TestCase):
    def test_fused_is_4_tiles_2_per_engine(self):
        names = L.names_of(FUSED_TILES)
        self.assertEqual(len(names), 4)
        self.assertEqual(
            names, ["gu-n0-k0", "gu-n0-k1", "down-n0-k0", "down-n1-k0"])
        self.assertEqual(sum(L.engine_of(n, 1) == 0 for n in names), 2)
        self.assertEqual(sum(L.engine_of(n, 1) == 1 for n in names), 2)
        # gu K-tiles must land on separate engines to parallelize
        self.assertEqual(L.engine_of("gu-n0-k0", 1), 0)
        self.assertEqual(L.engine_of("gu-n0-k1", 1), 1)

    def test_fused_run_matches_composed_reference(self):
        s = 8
        dev, layer = make_layer(s, tiles=FUSED_TILES)
        rng = np.random.default_rng(7)
        x8 = (rng.standard_normal((s, 2048)) * 0.25).astype(np.float16)
        got = layer.run(x8)

        def tile_out(x, name, n):
            xf = np.resize(x.astype(np.float16), s * n)
            return ((xf * w_of(name)).astype(np.float16)
                    .astype(np.float32).reshape(s, n))
        gu = np.zeros((s, 1024))
        for kb in range(2):
            xs = x8[:, kb * 1024:(kb + 1) * 1024]
            gu += tile_out(xs, "gu-n0-k%d" % kb, 1024)
        hid = (L.silu(gu[:, :512]) * gu[:, 512:]).astype(np.float16)
        d = np.zeros((s, 2048))
        for nb in range(2):
            d[:, nb * 1024:(nb + 1) * 1024] += tile_out(
                hid, "down-n%d-k0" % nb, 1024)
        np.testing.assert_allclose(got, d, rtol=0, atol=0.5)
        self.assertEqual(len(dev.calls), 4)

    def test_gu_legs_each_call_only_their_engines_tiles(self):
        # The two gu K-tiles of one n-block row sit on different engines;
        # each leg must submit only its own engine's tile. A row-level
        # engine check on the k0 tile used to strand both calls on the
        # engine-0 leg (m6: ~940 us gu phase instead of ~470 us).
        s = 8
        dev, layer = make_layer(s, tiles=FUSED_TILES)
        x8 = np.zeros((s, 2048), np.float16)

        def leg_tiles(eng):
            before = len(dev.calls)
            layer.matvec("gu", x8, eng,
                         np.zeros((s, 1024), np.float32))
            return [re.search(r"gu-n\d+-k\d+",
                              dev.names[h]).group(0)
                    for h in dev.calls[before:]]

        self.assertEqual(leg_tiles(0), ["gu-n0-k0"])
        self.assertEqual(leg_tiles(1), ["gu-n0-k1"])

    def test_chained_fp32_input_reaches_the_tiles_as_fp16(self):
        # Layer.run returns fp32 and a chained pass feeds that straight
        # into the next layer. The tiles read fp16, so raw fp32 bytes are
        # garbage values at twice the length.
        s = 8
        rng = np.random.default_rng(7)
        x32 = (rng.standard_normal((s, 2048)) * 0.25).astype(np.float32)
        _dev, layer = make_layer(s, tiles=FUSED_TILES)
        want = layer.run(x32.astype(np.float16))
        got = layer.run(x32)
        np.testing.assert_array_equal(got, want)

    def test_fused_tile_weights_concat(self):
        with tempfile.TemporaryDirectory() as td:
            wg = np.full((512, 2048), 2.0, np.float32)
            wu = np.full((512, 2048), 3.0, np.float32)
            np.save(Path(td) / "blk.0.ffn_gate_shexp.weight.npy", wg)
            np.save(Path(td) / "blk.0.ffn_up_shexp.weight.npy", wu)
            w0 = B.tile_weights(td, 0, "gu-n0-k0", FUSED_TILES)
            w1 = B.tile_weights(td, 0, "gu-n0-k1", FUSED_TILES)
            self.assertEqual(w0.shape, (1024, 1024))
            np.testing.assert_array_equal(w0[:512], 2.0)
            np.testing.assert_array_equal(w0[512:], 3.0)
            np.testing.assert_array_equal(w1[:512], 2.0)


class TestMultiLayer(unittest.TestCase):
    def test_chained_pass_uses_each_layer_programs(self):
        s = 8
        dev = FakeDev()
        nodes = [L.Node(ane_chain.Resident("dbg0", dev).open()),
                 L.Node(ane_chain.Resident("dbg1", dev).open())]
        with tempfile.TemporaryDirectory() as td:
            specs = []
            for li in range(3):
                progs = {}
                for i, n in enumerate(L.names_of(FUSED_TILES)):
                    progs[n] = {"file": "q4sx8-l%02d-%s.anep" % (li, n),
                                "bufs": hex(0x30000000 + i * 0x1000000),
                                "text": hex(0x30040000 + i * 0x1000000),
                                "text_const": "0x280",
                                "kern": hex(0x30048000 + i * 0x1000000),
                                "kern_slot": 1}
                specs.append({"rows": s, "tiles": FUSED_TILES,
                              "programs": progs})
        layers = [L.Layer(nodes, sp, s) for sp in specs]
        self.assertEqual(len(dev.retains), 12)
        x = np.zeros((s, 2048), np.float16)
        for layer in layers:
            x = layer.run(x)
        self.assertEqual(len(dev.calls), 12)
        # every call hit a distinct resident program
        self.assertEqual(len(set(dev.calls)), 12)


class TestBuild(unittest.TestCase):
    def test_mil_rows_substitution(self):
        mil = B.MIL.format(rows=8, n=256, k=256)
        self.assertIn("[8, 256]", mil)
        self.assertNotIn("{rows}", mil)

    def test_retain_opts_regex(self):
        plan = ("retain opts    iova_bufs=0x30000000 iova_text=0x30040000"
                " iova_kern=0x30048000 kern_slot=1")
        mo = B.RETAIN_RE.search(plan)
        self.assertIsNotNone(mo)
        self.assertEqual(mo.groups(),
                         ("0x30000000", "0x30040000", "0x30048000", "1"))

    def test_tile_weights_slices(self):
        with tempfile.TemporaryDirectory() as td:
            w = np.arange(512 * 2048, dtype=np.float32).reshape(512, 2048)
            np.save(Path(td) / "blk.0.ffn_gate_shexp.weight.npy", w)
            wt = B.tile_weights(td, 0, "gate-n1-k3", B.DEFAULT_TILES)
            np.testing.assert_array_equal(
                wt, w[256:512, 768:1024])

    def test_mil_dims_substitution(self):
        mil = B.MIL.format(rows=8, n=512, k=1024)
        self.assertIn("[8, 1024]", mil)
        self.assertIn("[512, 1024]", mil)

    def test_rows_envelope(self):
        self.assertEqual(B.ROWS_OK, (1, 2, 8, 64))


if __name__ == "__main__":
    unittest.main()
