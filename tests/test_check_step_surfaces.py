#!/usr/bin/env python3
"""Host checks for tools/staged-qwen/check_step_surfaces.py over a fully
fabricated capture dir, io_layout plan and export manifest.

Geometry: nchw = [N, C, H, W, plane, row]. Surface files carry the fp16
payload at the ane_tile offsets; padding is what the tool reports (not
gates). prog_000 has one state pair (out so0 -> in s0 at eval_001).
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/staged-qwen/check_step_surfaces.py"

G_DENSE = [1, 1, 1, 2, 4, 4]     # w=2 -> data bytes 0-3, span 4
G_STATE = [1, 1, 1, 1, 8, 8]     # w=1 -> data bytes 0-1, pad 4-7, span 8


def surf(geom, vals, pad=b""):
    span = geom[0] * geom[1] * geom[4]
    buf = bytearray(b"\x00" * span)
    raw = np.asarray(vals, np.float16).tobytes()
    buf[:len(raw)] = raw
    if pad:
        off = span - len(pad)
        buf[off:] = pad
    return bytes(buf)


def attrs(port, geom):
    return {"Symbol": port + "_ane@0", "Batches": geom[0], "Channels": geom[1],
            "Height": geom[2], "Width": geom[3], "PlaneStride": geom[4],
            "RowStride": geom[5]}


def stage(tmp_path):
    cap = tmp_path / "step0"
    sdir, ddir = cap / "surfaces", cap / "dense"
    sdir.mkdir(parents=True); ddir.mkdir()

    files = {"x": surf(G_DENSE, [1.0, 2.0]),
             "s0": surf(G_STATE, [7.0], pad=b"\xbb" * 3),
             "o": surf(G_DENSE, [9.0, 10.0]),
             "so0": surf(G_STATE, [3.0], pad=b"\xaa" * 2),
             "s0_1": surf(G_STATE, [3.0])}
    for name, raw in files.items():
        (sdir / name).write_bytes(raw)

    (sdir / "eval_000.json").write_text(json.dumps({
        "model_attributes": {"NetworkStatusList": [{
            "LiveInputList": [attrs("x", G_DENSE), attrs("s0", G_STATE)],
            "LiveOutputList": [attrs("o", G_DENSE), attrs("so0", G_STATE)]}]},
        "input_indices": [0, 1], "inputs": [{"file": "x"}, {"file": "s0"}],
        "output_indices": [0, 1], "outputs": [{"file": "o"}, {"file": "so0"}]}))
    (sdir / "eval_001.json").write_text(json.dumps({
        "model_attributes": {"NetworkStatusList": [{
            "LiveInputList": [attrs("s0", G_STATE)],
            "LiveOutputList": []}]},
        "input_indices": [0], "inputs": [{"file": "s0_1"}],
        "output_indices": [], "outputs": []}))

    np.save(ddir / "prog_000_in_x.npy", np.array([1.0, 2.0], np.float32))
    np.save(ddir / "prog_000_in_s0.npy", np.array([7.0], np.float32))
    np.save(ddir / "prog_000_out_o.npy", np.array([9.0, 10.0], np.float32))

    plan = {"programs": [{"surfaces": [
        {"port": "x", "nchw": G_DENSE}, {"port": "s0", "nchw": G_STATE},
        {"port": "o", "nchw": G_DENSE}, {"port": "so0", "nchw": G_STATE}]}]}
    pf = tmp_path / "io-layout.json"; pf.write_text(json.dumps(plan))

    exp = tmp_path / "export"; exp.mkdir()
    (exp / "manifest.json").write_text(json.dumps({"programs": [
        {"states": [{"in_port": "s0", "out_port": "so0"}]}]}))
    return cap, pf, exp


def run(cap, pf, exp):
    return subprocess.run(
        [sys.executable, str(TOOL), "--capture", str(cap), "--plan", str(pf),
         "--export", str(exp)], capture_output=True, text=True)


class TestCheckStepSurfaces:
    def test_consistent_capture_passes(self, tmp_path):
        cap, pf, exp = stage(tmp_path)
        r = run(cap, pf, exp)
        assert "STEP0-SURFACES PASS" in r.stdout, r.stdout
        assert r.returncode == 0
        assert '"surfaces_checked": 4' in r.stdout
        assert '"nonzero_padding_bytes": 5' in r.stdout   # reported, not gated

    def test_runtime_layout_mismatch_flagged(self, tmp_path):
        cap, pf, exp = stage(tmp_path)
        rec = json.loads((cap / "surfaces/eval_000.json").read_text())
        rec["model_attributes"]["NetworkStatusList"][0]["LiveInputList"][0]["RowStride"] = 8
        (cap / "surfaces/eval_000.json").write_text(json.dumps(rec))
        r = run(cap, pf, exp)
        assert r.returncode == 1
        assert "runtime layout" in r.stdout

    def test_data_byte_mismatch_flagged(self, tmp_path):
        cap, pf, exp = stage(tmp_path)
        (cap / "dense/prog_000_out_o.npy").unlink()
        np.save(cap / "dense/prog_000_out_o.npy", np.array([9.0, 9.0], np.float32))
        r = run(cap, pf, exp)
        assert r.returncode == 1
        assert "data bytes differ" in r.stdout

    def test_state_divergence_flagged(self, tmp_path):
        cap, pf, exp = stage(tmp_path)
        (cap / "surfaces/s0_1").write_bytes(surf(G_STATE, [4.0]))
        r = run(cap, pf, exp)
        assert r.returncode == 1
        assert "so0" in r.stdout

    def test_all_zero_state_flagged_vacuous(self, tmp_path):
        cap, pf, exp = stage(tmp_path)
        (cap / "surfaces/s0_1").write_bytes(surf(G_STATE, [0.0]))
        (cap / "surfaces/so0").write_bytes(surf(G_STATE, [0.0]))
        r = run(cap, pf, exp)
        assert r.returncode == 1
        assert "all zero at step 1" in r.stdout
