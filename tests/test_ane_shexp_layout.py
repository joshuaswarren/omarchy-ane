"""Exercise the pack default, tiled FP16 I/O, and ABBA evidence gate without ANE."""

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_shexp_build as build
import ane_shexp_layer as layer
import ane_shexp_layout_abba as abba


@pytest.fixture(scope="module")
def npy(tmp_path_factory):
    root = tmp_path_factory.mktemp("shexp-weights")
    rng = np.random.default_rng(270)
    for role, p in build.weight_paths(root, 0).items():
        w = rng.standard_normal(build.MEASURED_SHAPES[role]) * 0.025
        np.save(p, w.astype(np.float16))
    return root


def test_single_pass_packing_matches_cli_bytes_and_retain_addresses(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "h18-clip-low"
    work = tmp_path / "work"
    shutil.copytree(fixture, work / "out")
    external = tmp_path / "external_hwx2anep.py"
    shutil.copyfile(build.PACKER, external)
    for base in (0x30000000, 0x37000000):
        old, new = tmp_path / "cli.anep", tmp_path / "single.anep"
        opts = build.pack_tile(build.PACKER, work, base, new)
        assert opts == build.pack_tile(external, work, base, old)
        assert opts[-1] == "0x140"  # The capture's offset, not the matmul default.
        assert old.read_bytes() == new.read_bytes()


def test_default_is_only_the_measured_cell():
    assert build.select_tiles(8, build.MEASURED_SHAPES) == build.FUSED_TILES
    for rows in (1, 2, 64):
        assert build.select_tiles(rows, build.MEASURED_SHAPES) == build.DEFAULT_TILES
    for role in build.MEASURED_SHAPES:
        shapes = {**build.MEASURED_SHAPES, role: (256, 256)}
        assert build.select_tiles(8, shapes) == build.DEFAULT_TILES
    assert build.select_tiles(8, build.MEASURED_SHAPES, legacy=True) == build.DEFAULT_TILES
    custom = {"gate": (1, 2, 512, 1024), "up": (1, 2, 512, 1024), "down": build.FUSED_TILES["down"]}
    assert build.select_tiles(8, build.MEASURED_SHAPES, custom=custom) == custom
    assert build.select_tiles(8, {}, fused=True, custom=custom) == build.FUSED_TILES
    assert layer.topo_of({"rows": 8}) == build.DEFAULT_TILES  # old spec, not a new mint


@pytest.fixture(scope="module")
def packs(tmp_path_factory, npy):
    tmp_path = tmp_path_factory.mktemp("shexp-packs")
    milc = tmp_path / "mil-hwxc"
    milc.write_bytes(b"mock milc")
    converter = tmp_path / "hwx2anep.py"
    converter.write_bytes(b"mock hwx2anep")
    paths = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build, "plan_opts", lambda *a: ("0x30000000", "0x30040000", "0x30080000", "1", "0x280"))
        mp.setattr(build.subprocess, "run", lambda *args, **kwargs: None)
        for arm, flag, prefix in (("A", ["--legacy-tiles"], "q4sx8"), ("B", [], "q4sx8-fused")):
            out = tmp_path / arm
            mp.setattr(sys, "argv", ["ane_shexp_build.py", "--rows", "8", "--npy", str(npy),
                                    "--out", str(out), "--milc", str(milc),
                                    "--hwx2anep", str(converter), *flag])
            build.main()
            paths[arm] = out / f"spec-{prefix}.json"
    return paths


def test_minted_packs_match_dense_fp64_on_both_engines(packs, npy):
    abba.check_specs(packs, npy, 0)
    rng = np.random.default_rng(11)
    x8 = (rng.standard_normal((8, 2048)) * 0.5).astype(np.float16)
    expected = layer.reference(npy, 0, x8.astype(np.float64))
    ref_norm = np.linalg.norm(expected)
    outputs = {}

    class Node:
        def __init__(self, root):
            self.root = root
            self.calls = []

        def retain(self, entry):
            assert entry["text_const"] == "0x280"
            name = entry["file"].split("-l00-", 1)[1].removesuffix(".anep")
            return name, (self.root / f"work-{name}" / "weights.bin").read_bytes()[128:]

        def call(self, handle, x, output_bytes):
            name, payload = handle
            self.calls.append(name)
            weight = np.frombuffer(payload, dtype=np.float16).reshape(-1, x.shape[1])
            y = (x.astype(np.float32) @ weight.astype(np.float32).T).astype(np.float16).tobytes()
            assert len(y) == output_bytes
            return y

    for arm, path in packs.items():
        nodes = [Node(path.parent), Node(path.parent)]
        spec = json.loads(path.read_text())
        n = 24 if arm == "A" else 2
        outputs[arm] = layer.Layer(nodes, spec, 8).run(x8)
        assert [len(node.calls) for node in nodes] == [n, n]
        assert np.linalg.norm(outputs[arm] - expected) / ref_norm < 0.005
        if arm == "B":
            assert nodes[0].calls == ["gu-n0-k0", "down-n0-k0"]
            assert nodes[1].calls == ["gu-n0-k1", "down-n1-k0"]
            assert sum(p.read_text().count(" = matmul(") for p in path.parent.glob("*/model.mil")) == 4
    assert np.linalg.norm(outputs["A"] - outputs["B"]) / ref_norm < 0.005


@pytest.mark.parametrize("field", ["weights_sha256", "milc_sha256", "hwx2anep_sha256", "layer"])
def test_abba_rejects_unmatched_builds(packs, npy, field, tmp_path):
    spec = json.loads(packs["B"].read_text())
    spec["provenance"][field] = "different"
    mismatched = tmp_path / "fused.json"
    mismatched.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="identical layer, NPY weights and tools"):
        abba.check_specs({**packs, "B": mismatched}, npy, 0)


def test_abba_verifies_first_then_interleaves_finite_matched_legs(monkeypatch):
    paths = {"A": "A", "B": "B"}
    args = SimpleNamespace(blocks=2, max_rel_l2=0.01)
    calls = []
    bad = set()

    def leg(arm, args, fd, *, verify):
        assert fd == 17
        calls.append((arm, verify))
        return {"engines": ["accel0", "accel1"], "rows": 8, "layers": 1,
                "programs": {"A": 48, "B": 4}[arm],
                "rel_l2": 0.02 if arm in bad else 0.002,
                "p50_ms_per_layer": {"A": 7.5, "B": 1.5}[arm]}

    monkeypatch.setattr(abba, "run_leg", leg)
    report = abba.compare(paths, args, 17)
    assert calls == [("A", True), ("B", True)] + [(arm, False) for arm in "ABBAABBA"]
    assert report["calls_per_layer"] == {"A": 48, "B": 4}
    assert report["speedup"] == 5
    calls.clear()
    bad.add("B")
    with pytest.raises(ValueError, match="arm B failed FP64 parity"):
        abba.compare(paths, args, 17)
    assert calls == [("A", True), ("B", True)]
