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


def test_missing_positional_args_rejected():
    for argv in (["session_prefill.py"], ["session_prefill.py", "bin"],
                 ["session_prefill.py", "bin", "base"]):
        old = sys.argv
        sys.argv = argv
        try:
            session_prefill.main()
        except SystemExit:
            continue
        finally:
            sys.argv = old
        raise AssertionError(f"expected SystemExit for {argv}")


def test_rows_zero_rejected():
    _main_rejects(["--rows", "0"])


def test_rows_negative_rejected():
    _main_rejects(["--rows", "-3"])


def test_rows_nonint_rejected():
    _main_rejects(["--rows", "abc"])


def test_trailing_rows_flag_rejected():
    _main_rejects(["--rows"])


def test_trailing_stamps_flag_rejected():
    _main_rejects(["--stamps"])


def test_max_progs_zero_rejected():
    _main_rejects(["--max-progs", "0"])


def test_envelope_partition_wall_aware():
    """Wall-aware partition: device time dominates the model, so the
    dev-cheapest cover wins; a lone block pays its exposed host tail
    on every real row, so multi-block covers beat one large block of
    comparable device time; coverage invariants hold for any rows."""
    part = session_prefill.envelope_partition
    # One 2048 block beats two pipelined 1024s and four 512s --
    # measured m1max device 2.90ms vs 3.28 for [1024,1024]
    # (2026-12-21 re-sweep; the megatile table no longer carries
    # the degraded-pack costs).
    assert part(2048, [512, 1024, 2048]) == [2048]
    # Two pipelined 512s hide the tail a lone 1024 pays in full.
    assert part(1024, [512, 1024]) == [512, 512]
    assert part(1024, [512]) == [512, 512]     # single available fam
    assert part(300, [512]) == [512]           # padded, not chained
    assert part(600, []) == []
    # These tails start between reachable prefix sizes, including a
    # non-power-of-two stride when only 96- and 144-row packs exist.
    assert part(145, [144, 96]) == [96, 96]
    assert part(240, [96, 144]) == [144, 96]
    assert part(129, [64]) == [64, 64, 64]
    # A lone 2048 wins: the 2026-12-21 re-sweep showed a prefix
    # block hides little of a big trailer's host tail, so [144,2048]
    # just pays for an extra block.
    assert part(2048, [144, 2048]) == [2048]
    fams = sorted(session_prefill.ENVELOPE_ROWS)
    for n in (1, 8, 100, 143, 300, 513, 530, 600, 700, 1500, 2048):
        blocks = part(n, fams)
        assert blocks and all(r in fams for r in blocks)
        rem, cov = n, 0
        for fam in blocks:
            cov += min(fam, rem)
            rem -= min(fam, rem)
        assert cov == n and rem <= 0


def test_envelope_plan_falls_back_to_available_sizes(tmp_path):
    """A host with only envpack_*512 packs still gets the envelope
    path for larger batches as [512, ...] blocks, never the per-row
    chain; a dir with both sizes runs 1024 rows as two pipelined
    512s -- their hidden host tail beats the lone-1024 exposure."""
    _pair(tmp_path, 512)
    env, blocks = session_prefill.envelope_plan(
        1024, str(tmp_path), "none")
    assert blocks == [512, 512] and set(env) == {512}
    env, blocks = session_prefill.envelope_plan(
        2048, str(tmp_path), "none")
    assert blocks == [512] * 4
    env, blocks = session_prefill.envelope_plan(
        300, str(tmp_path), "none")
    assert blocks == [512]          # padded, not chained
    _pair(tmp_path, 1024)
    env, blocks = session_prefill.envelope_plan(
        1024, str(tmp_path), "none")
    assert blocks == [512, 512]


def test_envelope_plan_sparse_big_last(tmp_path):
    """A dir whose only big pack covers rows whole runs it solo --
    the re-swept tail model no longer buys a cheap prefix block to
    hide a big trailer's host tail, so [2048] beats [144, 2048]."""
    _pair(tmp_path, 144)
    _pair(tmp_path, 2048)
    env, blocks = session_prefill.envelope_plan(
        2048, str(tmp_path), "none")
    assert blocks == [2048] and set(env) == {2048}


def test_envelope_plan_empty_dir_chains(tmp_path):
    env, blocks = session_prefill.envelope_plan(
        512, str(tmp_path), "none")
    assert env is None and blocks is None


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


def _assert_within_fp16_ulp(got, ref, diff):
    """Per-element fp16 ulp bound: |got - ref| must not exceed the
    spacing of the larger-magnitude element. A NEON lane-wise fp32
    reduction orders additions differently than numpy's pairwise sum,
    so honest parity is <= 1 fp16 ulp per element — a fixed absolute
    bound both fails legitimate diffs (1 ulp at |x| >= 1 is >= 0.001)
    and misses real ones at small magnitudes."""
    import numpy as np
    bigger = np.maximum(np.abs(got.astype(np.float32)),
                        np.abs(ref.astype(np.float32))).astype("<f2")
    ulp = np.abs(np.spacing(bigger)).astype(np.float32)
    assert bool((diff <= ulp).all()), \
        "maxdiff %r exceeds 1 fp16 ulp" % diff.max()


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
    _assert_within_fp16_ulp(xp, ref, diff)


def test_rmsnorm_bridge_off_disables():
    import os
    os.environ["RMSNORM_BRIDGE_SO"] = "off"
    try:
        assert session_prefill._load_rmsnorm_bridge() is None
    finally:
        del os.environ["RMSNORM_BRIDGE_SO"]


def test_rmsnorm_bridge_bad_path_falls_back():
    import os
    os.environ["RMSNORM_BRIDGE_SO"] = "/nonexistent/rmsnorm_bridge.so"
    try:
        assert session_prefill._load_rmsnorm_bridge() is None
    finally:
        del os.environ["RMSNORM_BRIDGE_SO"]


def test_rmsnorm_bridge_numeric_parity():
    """When the .so builds on this host, its output must equal the
    numpy fp32 renorm within fp16 rounding (skip otherwise)."""
    import os
    import numpy as np
    os.environ.pop("RMSNORM_BRIDGE_SO", None)
    lib = session_prefill._load_rmsnorm_bridge()
    if lib is None:
        print("rmsnorm_bridge .so unavailable; parity check skipped")
        return
    rng = np.random.default_rng(4)
    y = (rng.standard_normal((65, 2048)) * 4).astype("<f2")
    out = np.zeros((65, 2048), "<f2")
    lib.rmsnorm_bridge_fp16(y.ctypes.data, out.ctypes.data, 65)
    ref = session_prefill.rms_norm(y)
    diff = np.abs(out.astype(np.float32) - ref.astype(np.float32))
    _assert_within_fp16_ulp(out, ref, diff)


def _run_pipelined(prog_cls, rows=300, layers=3, rounds=2, link=None):
    """Run envelope_run against fake Progs. Returns
    (products, stamps, layer1, made) or raises the watchdog error.
    link replaces link_resident, which needs real libane handles."""
    import threading

    import numpy as np

    fams = session_prefill.envelope_partition(
        rows, sorted(session_prefill.ENVELOPE_ROWS))
    assert len(fams) > 1  # the stream only runs for multi-block rows

    fake_span = 0.0002                # seconds, like exec_only's unit
    made = []

    def fold(arr):                    # fake gu: (fam,2048) -> (fam,1024)
        return (arr[:, :1024].astype(np.float32)
                + arr[:, 1024:].astype(np.float32)).astype("<f2")

    def tile(arr):                    # fake dn: (fam,512) -> (fam,2048)
        return np.concatenate([arr] * 4, axis=1).astype("<f2")

    cls = prog_cls(fold, tile, fake_span, made)
    rng = np.random.default_rng(7)
    xs = (rng.standard_normal((rows, 2048)) * 0.05).astype("<f2")
    packs = {fam: (f"/fake/envpack_guN{fam}", f"/fake/envpack_downK{fam}")
             for fam in fams}

    result = {}

    def call():
        old = (session_prefill.Prog, session_prefill.link_resident,
               session_prefill._load_swiglu_bridge,
               session_prefill._load_rmsnorm_bridge)
        try:
            session_prefill.Prog = cls
            session_prefill.link_resident = link or (lambda progs: 0)
            session_prefill._load_swiglu_bridge = lambda: None
            session_prefill._load_rmsnorm_bridge = lambda: None
            result["r"] = session_prefill.envelope_run(
                packs, xs, rows, rounds, layers)
        finally:
            (session_prefill.Prog, session_prefill.link_resident,
             session_prefill._load_swiglu_bridge,
             session_prefill._load_rmsnorm_bridge) = old

    watcher = threading.Thread(target=call, daemon=True)
    watcher.start()
    watcher.join(timeout=30)
    assert not watcher.is_alive(), "pipelined scheduler deadlocked"
    products, stamps, layer1 = result["r"]
    return products, stamps, layer1, made, xs, fams


def _staged_prog_cls(fold, tile, fake_span, made):
    """FakeProg with no surface views: envelope_run must stage every
    input/output through send/read."""
    import time

    import numpy as np

    class FakeProg:
        def __init__(self, path, share=None):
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

    return FakeProg


def _direct_prog_cls(fold, tile, fake_span, made):
    """FakeProg exposing src_view/dst_view channels: exec computes
    from the input channel into the output channel, like the device."""
    import time

    import numpy as np

    class FakeProg:
        def __init__(self, path, share=None):
            self.kind = "gu" if "guN" in path else "dn"
            self._src = None
            self._dst = None
            self._in = []
            self.execs = 0
            made.append(self)

        def src_view(self, pos, shape):
            if self._src is None:
                self._src = np.zeros(shape, "<f2")
            return self._src

        def dst_view(self, pos, shape):
            if self._dst is None:
                self._dst = np.zeros(shape, "<f2")
            return self._dst

        def send(self, ins):
            self._in = [a.copy() for a in ins]

        def exec_only(self):
            self.execs += 1
            src = self._src if self._src is not None else self._in[0]
            out = fold(src) if self.kind == "gu" else tile(src)
            if self._dst is not None:
                np.copyto(self._dst, out)
            self._out = out
            time.sleep(fake_span)
            return fake_span

        def read(self, outs):
            np.copyto(outs[0], self._out)

        def free(self):
            pass

    return FakeProg


def _expect_products(xs, fams, layers):
    """Replicate the expected dataflow: per block, per layer,
    y = tile(silu(g)*u) from the fake gu fold, renorm between layers."""
    import numpy as np
    rows = xs.shape[0]

    def fold(arr):
        return (arr[:, :1024].astype(np.float32)
                + arr[:, 1024:].astype(np.float32)).astype("<f2")

    def tile(arr):
        return np.concatenate([arr] * 4, axis=1).astype("<f2")

    def block_y(x):
        gu_out = fold(x)
        g = gu_out[:, :512].astype(np.float32)
        u = gu_out[:, 512:].astype(np.float32)
        xp = (g / (1.0 + np.exp(-g)) * u).astype("<f2")
        return tile(xp)

    xin, meta = {}, []
    row0 = 0
    for fam in fams:
        real = min(fam, rows - row0)
        x = np.zeros((fam, 2048), "<f2")
        np.copyto(x[:real], xs[row0:row0 + real])
        xin[fam] = x
        meta.append((fam, row0, real))
        row0 += real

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
    return expect_y, expect_l1


def _check_pipelined(prog_cls, layers=3, rounds=2):
    """Shared assertions for both staging modes: products, layer1,
    stamp count, per-exec device span and exec counts."""
    rows = 300
    products, stamps, layer1, made, xs, fams = \
        _run_pipelined(prog_cls, rows, layers, rounds)
    expect_y, expect_l1 = _expect_products(xs, fams, layers)
    assert layer1.tobytes() == expect_l1.tobytes()
    assert products.tobytes() == expect_y.tobytes()
    assert len(stamps) == rounds * layers
    # every layer runs gu+dn execs for each block at the fake span
    want_dev = round(len(fams) * 2 * 0.0002 * 1000, 3)
    for wall, dev in stamps:
        assert abs(dev - want_dev) < 0.001
    # Per-layer wall can dip below its own dev sum (layer L execs start
    # during L-1's drain), but total wall must cover total device time.
    assert (sum(w for w, _ in stamps)
            >= sum(d for _, d in stamps) - 0.05)
    # one warm exec + rounds*layers timed execs per program
    for prog in made:
        assert prog.execs == 1 + rounds * layers
    return products, layer1


def test_pipelined_scheduler_products():
    """The multi-block op stream must realize the same dataflow as the
    per-op chain — fake Progs, no device. A deadlock shows up as the
    watchdog firing; wrong dependency wiring shows up as mismatched
    products, layer1, or exec counts."""
    _check_pipelined(_staged_prog_cls)


def test_pipelined_scheduler_direct_products():
    """On surface views no staging nodes are needed; the dataflow is unchanged."""
    _check_pipelined(_direct_prog_cls)


def test_pipelined_reuses_the_steady_direct_plan(monkeypatch):
    original = session_prefill._plan_prefill
    compiled = []

    def capture(*args, **kwargs):
        plan = original(*args, **kwargs)
        compiled.append(plan)
        return plan

    monkeypatch.setattr(session_prefill, "_plan_prefill", capture)
    _check_pipelined(_direct_prog_cls, layers=1, rounds=4)
    first, steady = compiled       # one snapshot plan, one plan for all later rounds
    blocks = len(steady.roots)
    assert blocks > 1
    assert len(first.fns) == 4 * blocks + 1      # gu, bridge, dn, snapshot + barrier
    assert len(steady.fns) == 3 * blocks + 1     # gu, bridge, dn + barrier
    assert sum(ly is not None for ly in steady.dev_layer) == 2 * blocks


def test_pipelined_direct_staged_parity():
    """Direct views and staged send/read must produce byte-identical
    products and layer1 for the same inputs. Byte-equality holds
    because both modes run the same renorm path in a run (the NEON
    bridge where the .so builds, else the numpy fallback) — it does
    not claim the bridge and numpy renorms are bit-identical (they
    differ by <= 1 fp16 ulp; see test_rmsnorm_bridge_numeric_parity)."""
    import numpy as np
    a_p, a_l = _check_pipelined(_direct_prog_cls)
    b_p, b_l = _check_pipelined(_staged_prog_cls)
    assert np.array_equal(a_p, b_p)
    assert np.array_equal(a_l, b_l)


def test_envelope_programs_share_one_fd_and_link():
    """Every program rides the first one's fd, all are linked once before
    any exec, and the fd's owner is freed last: a peer freed while the
    owner's fd is gone, or a link after the first exec, breaks libane's
    ane_resident_link contract."""
    shares, linked, freed = [], [], []

    def prog_cls(fold, tile, fake_span, made):
        base = _direct_prog_cls(fold, tile, fake_span, made)

        class SharedProg(base):
            def __init__(self, path, share=None):
                super().__init__(path)
                shares.append(share)

            def free(self):
                freed.append(self)

        return SharedProg

    def link(progs):
        linked.append((list(progs), [p.execs for p in progs]))
        return 0

    *_, made, _xs, fams = _run_pipelined(prog_cls, link=link)
    assert len(made) == 2 * len(fams)
    assert shares == [None] + [made[0]] * (len(made) - 1)
    assert linked == [(made, [0] * len(made))]
    assert freed == made[::-1]


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        for fn in (test_matching_pair_accepted,
                   test_two_program_pack_is_slicer_fallback,
                   test_missing_manifest_falls_back,
                   test_missing_program_file_falls_back,
                   test_pack_row_mismatch_falls_back,
                   test_envelope_plan_falls_back_to_available_sizes,
                   test_envelope_plan_sparse_big_last,
                   test_envelope_plan_empty_dir_chains):
            fn(tp / fn.__name__)
            print(f"{fn.__name__}: ok")
    for fn in (test_pack_rows_helper, test_layers_zero_rejected,
               test_layers_negative_rejected, test_rounds_zero_rejected,
               test_envelope_partition_wall_aware,
               test_rms_norm_unit_rms, test_swiglu_bridge_off_disables,
               test_swiglu_bridge_bad_path_falls_back,
               test_swiglu_bridge_numeric_parity,
               test_rmsnorm_bridge_off_disables,
               test_rmsnorm_bridge_bad_path_falls_back,
               test_rmsnorm_bridge_numeric_parity,
               test_pipelined_scheduler_products,
               test_pipelined_scheduler_direct_products,
               test_pipelined_direct_staged_parity,
               test_envelope_programs_share_one_fd_and_link):
        fn()
        print(f"{fn.__name__}: ok")
    print("session-prefill host checks: all ok")
