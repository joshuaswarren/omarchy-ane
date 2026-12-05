#!/usr/bin/env python3
"""Host checks for tools/qwen4/session_prefill.py. No device, no packs.

envelope_packs must accept only a single-program subset pack whose
manifest input rows equal the requested S: a multi-program manifest is
a slicer fallback (it would run but cost ~10x), a pack built for a
different S silently computes the wrong batch, and a manifest whose
named program file is absent would fail inside the binding. All three
must fall back to the per-row chain path, i.e. return None.

--layers/--rounds <= 0 must be rejected at parse time, before any
file load.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

import session_prefill  # noqa: E402

session_prefill.PACK_FALLBACK_ROOTS = ()  # keep /tmp packs out of tests


def _prog(s, k, n):
    return {"file": "program-0.anec",
            "inputs": [{"shape": [s, k]}],
            "outputs": [{"shape": [s, n]}]}


def _pack(root, name, progs, anec=True):
    od = root / name / "out"
    od.mkdir(parents=True)
    (od / "manifest.json").write_text(json.dumps({"programs": progs}))
    if anec:
        (od / "program-0.anec").write_bytes(b"\0" * 64)


def _pair(root, s, gu_progs=None, dn_progs=None, gu_anec=True,
          dn_anec=True):
    _pack(root, f"envpack_guN{s}",
          gu_progs or [_prog(s, 2048, 1024)], gu_anec)
    _pack(root, f"envpack_downK{s}",
          dn_progs or [_prog(s, 512, 2048)], dn_anec)


def test_matching_pair_accepted(tmp_path):
    _pair(tmp_path, 144)
    got = session_prefill.envelope_packs(144, str(tmp_path), "none")
    assert got is not None
    assert got[0].endswith("envpack_guN144/out/program-0.anec")
    assert got[1].endswith("envpack_downK144/out/program-0.anec")


def test_two_program_pack_is_slicer_fallback(tmp_path):
    _pair(tmp_path, 144,
          gu_progs=[_prog(144, 2048, 1024), _prog(144, 2048, 1024)])
    assert session_prefill.envelope_packs(144, str(tmp_path), "none") \
        is None


def test_missing_manifest_falls_back(tmp_path):
    od = tmp_path / "envpack_guN144" / "out"
    od.mkdir(parents=True)
    (od / "program-0.anec").write_bytes(b"\0" * 64)
    _pack(tmp_path, "envpack_downK144", [_prog(144, 512, 2048)])
    assert session_prefill.envelope_packs(144, str(tmp_path), "none") \
        is None


def test_missing_program_file_falls_back(tmp_path):
    _pair(tmp_path, 144, dn_anec=False)
    assert session_prefill.envelope_packs(144, str(tmp_path), "none") \
        is None


def test_pack_row_mismatch_falls_back(tmp_path):
    # Pack emitted for S=160 must not serve a --rows 144 batch.
    _pair(tmp_path, 144, gu_progs=[_prog(160, 2048, 1024)])
    assert session_prefill.envelope_packs(144, str(tmp_path), "none") \
        is None


def test_pack_rows_helper():
    assert session_prefill._pack_rows(_prog(224, 512, 2048)) == 224
    assert session_prefill._pack_rows({}) == -1
    assert session_prefill._pack_rows({"inputs": [{}]}) == -1


def _weights_bin(root, name, payload):
    md = root / name / "model"
    md.mkdir(parents=True, exist_ok=True)
    (md / "weights.bin").write_bytes(b"\0" * 88 + payload)


def _expect():
    import numpy as np
    rng = np.random.default_rng(0)
    return {"envpack_guN": rng.standard_normal(
                (1024, 2048)).astype("<f2"),
            "envpack_downK": rng.standard_normal(
                (2048, 512)).astype("<f2")}


def _bound_pair(root, ex, s=144):
    _pair(root, s)
    _weights_bin(root, f"envpack_guN{s}",
                 ex["envpack_guN"].tobytes())
    _weights_bin(root, f"envpack_downK{s}",
                 ex["envpack_downK"].tobytes())


def test_pack_weights_bound_accepted(tmp_path):
    ex = _expect()
    _bound_pair(tmp_path, ex)
    got = session_prefill.envelope_packs(
        144, str(tmp_path), "none", ex)
    assert got is not None


def test_pack_weights_mismatch_rejected(tmp_path):
    # A stale/wrong-model pack must not serve even when its manifest
    # and anec pass every shape check.
    ex = _expect()
    _bound_pair(tmp_path, ex)
    _weights_bin(tmp_path, "envpack_guN144",
                 b"\x01" * (1024 * 2048 * 2))
    assert session_prefill.envelope_packs(
        144, str(tmp_path), "none", ex) is None


def test_pack_weights_missing_blob_rejected(tmp_path):
    ex = _expect()
    _pair(tmp_path, 144)          # no model/weights.bin at all
    assert session_prefill.envelope_packs(
        144, str(tmp_path), "none", ex) is None


def test_pack_weights_unbound_without_reference(tmp_path):
    # With no reference weights the manifest/row checks still apply.
    _pair(tmp_path, 144)
    got = session_prefill.envelope_packs(144, str(tmp_path), "none")
    assert got is not None


def test_expected_payloads_layout(tmp_path):
    import numpy as np
    rng = np.random.default_rng(1)
    g = rng.standard_normal((512, 2048))
    u = rng.standard_normal((512, 2048))
    d = rng.standard_normal((2048, 512))
    np.save(tmp_path / "gate.npy", g)
    np.save(tmp_path / "up.npy", u)
    np.save(tmp_path / "down.npy", d)
    ex = session_prefill.expected_payloads(str(tmp_path))
    assert np.array_equal(
        ex["envpack_guN"],
        np.concatenate((g.astype("<f2"), u.astype("<f2")), axis=0))
    assert np.array_equal(ex["envpack_downK"], d.astype("<f2"))
    assert session_prefill.weights_dir(str(tmp_path)) == str(tmp_path)
    assert session_prefill.weights_dir("/nonexistent") is None


def _main_rejects(argv_tail):
    argv = ["session_prefill.py", "bin", "base", "x.npy"] + argv_tail
    old = sys.argv
    sys.argv = argv
    try:
        session_prefill.main()
    except SystemExit:
        return
    finally:
        sys.argv = old
    raise AssertionError(f"expected SystemExit for {argv_tail}")


def test_layers_zero_rejected():
    _main_rejects(["--layers", "0"])


def test_layers_negative_rejected():
    _main_rejects(["--layers", "-2"])


def test_rounds_zero_rejected():
    _main_rejects(["--rounds", "0"])


def test_envelope_blocks_partition():
    cases = {144: [144], 256: [256], 512: [512],
             1024: [512, 512], 2048: [512] * 4}
    for n, want in cases.items():
        assert session_prefill.envelope_blocks(n) == want, n
    for n in (1, 8, 100, 143, 300, 513, 530, 600, 700, 1500, 2048):
        blocks = session_prefill.envelope_blocks(n)
        assert all(r in session_prefill.ENVELOPE_ROWS for r in blocks)
        rem, cov = n, 0
        for fam in blocks:
            cov += min(fam, rem)
            rem -= min(fam, rem)
        assert cov == n and rem <= 0


def test_envelope_blocks_minimal_padding():
    import itertools
    fams = sorted(session_prefill.ENVELOPE_ROWS)
    for n in (300, 530, 640, 1000):
        kmax = n // fams[0] + 1
        best = min(sum(c) for k in range(1, kmax + 1)
                   for c in itertools.product(fams, repeat=k)
                   if sum(c) >= n)
        assert sum(session_prefill.envelope_blocks(n)) == best, n


def test_rms_norm_unit_rms():
    import numpy as np
    y = np.array([[1.0, -2.0, 3.0, -4.0]] * 3, dtype=np.float64) * 37
    z = session_prefill.rms_norm(y)
    rms = np.sqrt((z * z).mean(axis=1))
    assert np.all(np.abs(rms - 1.0) < 0.01)
    assert z.dtype == y.dtype


def test_swiglu_bridge_off_disables(monkeypatch=None):
    import os
    os.environ["SWIGLU_BRIDGE_SO"] = "off"
    try:
        assert session_prefill._load_swiglu_bridge() is None
    finally:
        del os.environ["SWIGLU_BRIDGE_SO"]


def test_swiglu_bridge_bad_path_falls_back():
    import os
    os.environ["SWIGLU_BRIDGE_SO"] = "/nonexistent/swiglu_bridge.so"
    try:
        assert session_prefill._load_swiglu_bridge() is None
    finally:
        del os.environ["SWIGLU_BRIDGE_SO"]


def test_swiglu_bridge_numeric_parity():
    """When the .so builds on this host, its output must equal the
    numpy fp32 bridge within fp16 rounding (skip otherwise)."""
    import os
    import numpy as np
    os.environ.pop("SWIGLU_BRIDGE_SO", None)
    lib = session_prefill._load_swiglu_bridge()
    if lib is None:
        print("swiglu_bridge .so unavailable; parity check skipped")
        return
    rng = np.random.default_rng(3)
    gu = (rng.standard_normal((65, 1024)) * 4).astype("<f2")
    xp = np.zeros((65, 512), "<f2")
    lib.swiglu_bridge_fp16(gu.ctypes.data, xp.ctypes.data, 65)
    g = gu[:, :512].astype(np.float32)
    u = gu[:, 512:].astype(np.float32)
    ref = (g / (1.0 + np.exp(-g)) * u).astype("<f2")
    diff = np.abs(xp.astype(np.float32) - ref.astype(np.float32))
    assert diff.max() <= 0.001  # within one fp16 ulp


def test_pipelined_scheduler_products():
    """The multi-block op stream must realize the same dataflow as the
    per-op chain — fake Progs, no device. A deadlock shows up as the
    watchdog firing; wrong dependency wiring shows up as mismatched
    products, layer1, or exec counts."""
    import threading
    import time

    import numpy as np

    rows, layers, rounds = 300, 3, 2
    fams = session_prefill.envelope_blocks(rows)
    assert len(fams) > 1  # the stream only runs for multi-block rows

    def fold(arr):                    # fake gu: (fam,2048) -> (fam,1024)
        return (arr[:, :1024].astype(np.float32)
                + arr[:, 1024:].astype(np.float32)).astype("<f2")

    def tile(arr):                    # fake dn: (fam,512) -> (fam,2048)
        return np.concatenate([arr] * 4, axis=1).astype("<f2")

    fake_span = 0.0002                # seconds, like exec_only's unit
    made = []

    class FakeProg:
        def __init__(self, path):
            self.kind = "gu" if "guN" in path else "dn"
            self._in = []
            self.execs = 0
            made.append(self)

        def send(self, ins):
            self._in = [a.copy() for a in ins]

        def exec_only(self):
            self.execs += 1
            time.sleep(fake_span)
            return fake_span

        def read(self, outs):
            np.copyto(outs[0], fold(self._in[0]) if self.kind == "gu"
                      else tile(self._in[0]))

        def exec(self, ins, outs):
            self.send(ins)
            span = self.exec_only()
            self.read(outs)
            return span

        def free(self):
            pass

    rng = np.random.default_rng(7)
    xs = (rng.standard_normal((rows, 2048)) * 0.05).astype("<f2")
    packs = {fam: (f"/fake/envpack_guN{fam}", f"/fake/envpack_downK{fam}")
             for fam in fams}

    result = {}

    def call():
        old_prog, old_bridge = (session_prefill.Prog,
                                session_prefill._load_swiglu_bridge)
        try:
            session_prefill.Prog = FakeProg
            session_prefill._load_swiglu_bridge = lambda: None
            result["r"] = session_prefill.envelope_run(
                packs, xs, rows, rounds, layers)
        finally:
            session_prefill.Prog = old_prog
            session_prefill._load_swiglu_bridge = old_bridge

    watcher = threading.Thread(target=call, daemon=True)
    watcher.start()
    watcher.join(timeout=30)
    assert not watcher.is_alive(), "pipelined scheduler deadlocked"
    products, stamps, layer1 = result["r"]

    # Replicate the expected dataflow: per block, per layer,
    # y = tile(silu(g)*u) from the fake gu fold, renorm between layers.
    xin, meta = {}, []
    row0 = 0
    for fam in fams:
        real = min(fam, rows - row0)
        x = np.zeros((fam, 2048), "<f2")
        np.copyto(x[:real], xs[row0:row0 + real])
        xin[fam] = x
        meta.append((fam, row0, real))
        row0 += real

    def block_y(x):
        gu_out = fold(x)
        g = gu_out[:, :512].astype(np.float32)
        u = gu_out[:, 512:].astype(np.float32)
        xp = (g / (1.0 + np.exp(-g)) * u).astype("<f2")
        return tile(xp)

    expect_l1 = np.zeros((rows, 2048), "<f2")
    expect_y = np.zeros((rows, 2048), "<f2")
    for ly in range(layers):
        for fam, r0, real in meta:
            y = block_y(xin[fam])
            if ly == 0:
                np.copyto(expect_l1[r0:r0 + real], y[:real])
            if ly != layers - 1:
                np.copyto(xin[fam][:real],
                          session_prefill.rms_norm(y[:real]))
            else:
                np.copyto(expect_y[r0:r0 + real], y[:real])

    assert np.array_equal(layer1, expect_l1)
    assert np.array_equal(products, expect_y)
    assert len(stamps) == rounds * layers
    # every layer runs gu+dn execs for each block at the fake span
    want_dev = round(len(fams) * 2 * fake_span * 1000, 3)
    for wall, dev in stamps:
        assert abs(dev - want_dev) < 0.001
    # Per-layer wall can dip below its own dev sum (layer L execs start
    # during L-1's drain), but total wall must cover total device time.
    assert (sum(w for w, _ in stamps)
            >= sum(d for _, d in stamps) - 0.05)
    # one warm exec + rounds*layers timed execs per program
    for prog in made:
        assert prog.execs == 1 + rounds * layers


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        for fn in (test_matching_pair_accepted,
                   test_two_program_pack_is_slicer_fallback,
                   test_missing_manifest_falls_back,
                   test_missing_program_file_falls_back,
                   test_pack_row_mismatch_falls_back):
            fn(tp / fn.__name__)
            print(f"{fn.__name__}: ok")
    for fn in (test_pack_rows_helper, test_layers_zero_rejected,
               test_layers_negative_rejected, test_rounds_zero_rejected,
               test_envelope_blocks_partition,
               test_envelope_blocks_minimal_padding,
               test_rms_norm_unit_rms, test_swiglu_bridge_off_disables,
               test_swiglu_bridge_bad_path_falls_back,
               test_swiglu_bridge_numeric_parity,
               test_pipelined_scheduler_products):
        fn()
        print(f"{fn.__name__}: ok")
    print("session-prefill host checks: all ok")
