#!/usr/bin/env python3
"""Host checks for tools/staged-qwen/check_step_dump.py. The dump dir,
manifest and goldens are fabricated so every check passes by construction;
mutations then prove each gate fires.

Two programs over steps 0,1 (max_len=2), goldens at step 1:
  prog0: in x(lane, host embedding), oh(ctx)   -> out o(lane h)
  prog1: in i(lane h), m(ctx mask), s0(state) -> out o(lane h), so0(state)
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/staged-qwen/check_step_dump.py"

M, G = 2, 1


def f16(vals):
    return np.asarray(vals, np.float16).tobytes()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def ctx_tables(step):
    oh = np.zeros((1, M, 1), np.float16); oh[0, step, 0] = 1.0
    inv = np.ones((1, M, 1), np.float16); inv[0, step, 0] = 0.0
    mask = np.full((1, 1, M), -1e4, np.float16); mask[..., :step + 1] = 0.0
    return {"oh": oh.tobytes(), "inv": inv.tobytes(), "mask": mask.tobytes()}


def stage(tmp_path):
    dump = tmp_path / "dump"
    dump.mkdir()
    # named buffers per (step, program, direction, port)
    bufs = {}
    def put(step, ci, d, port, raw):
        name = f"s{step}-p{ci}-{d}-{port}.f16"
        (dump / name).write_bytes(raw)
        shape = [len(raw) // 2]
        bufs[(step, ci, d, port)] = {"file": name, "bytes": len(raw),
                                     "shape": shape, "sha256": sha(raw), "port": port}
        return bufs[(step, ci, d, port)]

    executions = []
    for step in (0, 1):
        t = ctx_tables(step)
        put(step, 0, "in", "x", f16([9.0 + step, 8.0]))           # host embedding
        put(step, 0, "in", "oh", t["oh"])
        h_out = f16([1.0 + step, 2.0])
        put(step, 0, "out", "o", h_out)
        put(step, 1, "in", "i", h_out)                           # lane h: prog0 out
        put(step, 1, "in", "m", t["mask"])
        s0 = bytes(4) if step == 0 else f16([7.0, 7.0])
        put(step, 1, "in", "s0", s0)
        put(step, 1, "out", "o", f16([5.0 + step, 6.0]))
        put(step, 1, "out", "so0", f16([7.0, 7.0]))
        for ci in (0, 1):
            executions.append({"step": step, "program": ci,
                               "inputs": [v for (s, c, d, p), v in bufs.items()
                                          if s == step and c == ci and d == "in"],
                               "outputs": [v for (s, c, d, p), v in bufs.items()
                                           if s == step and c == ci and d == "out"]})
    index = {"max_len": M, "steps": [0, 1], "executions": executions,
             "generated_ids": [42, 43], "reference_generated_ids": [42, 43]}
    (dump / "index.json").write_text(json.dumps(index))

    manifest = {"programs": [
        {"srcs": [{"port": "x", "kind": "lane", "lane": "x"},
                  {"port": "oh", "kind": "ctx", "lane": "oh"}],
         "dsts": [{"port": "o", "kind": "lane", "lane": "h"}],
         "states": []},
        {"srcs": [{"port": "i", "kind": "lane", "lane": "h"},
                  {"port": "m", "kind": "ctx", "lane": "mask"},
                  {"port": "s0", "kind": "state_in", "lane": "state0"}],
         "dsts": [{"port": "o", "kind": "lane", "lane": "h"},
                  {"port": "so0", "kind": "lane", "lane": "state0o"}],
         "states": [{"in_port": "s0", "out_port": "so0"}]}]}
    man = tmp_path / "manifest.json"
    man.write_text(json.dumps(manifest))

    goldens = {
        "0": {"srcs": [bufs[(G, 0, "in", "x")]["sha256"],
                      bufs[(G, 0, "in", "oh")]["sha256"]],
              "dsts": [bufs[(G, 0, "out", "o")]["sha256"]]},
        "1": {"srcs": [bufs[(G, 1, "in", "i")]["sha256"],
                      bufs[(G, 1, "in", "m")]["sha256"],
                      bufs[(0, 1, "in", "s0")]["sha256"]],
              "dsts": [bufs[(G, 1, "out", "o")]["sha256"],
                      bufs[(G, 1, "out", "so0")]["sha256"]]}}
    gold = tmp_path / "goldens.json"
    gold.write_text(json.dumps(goldens))
    return dump, man, gold, bufs


def run(dump, man, gold, *extra):
    return subprocess.run(
        [sys.executable, str(TOOL), "--dump", str(dump), "--manifest", str(man),
         "--goldens", str(gold), "--goldens-step", str(G), *extra],
        capture_output=True, text=True)


class TestCheckStepDump:
    def test_consistent_dump_passes(self, tmp_path):
        dump, man, gold, _ = stage(tmp_path)
        r = run(dump, man, gold)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "problems=0" in r.stdout

    def test_corrupted_file_flagged(self, tmp_path):
        dump, man, gold, bufs = stage(tmp_path)
        f = dump / bufs[(1, 0, "out", "o")]["file"]
        f.write_bytes(b"\xff" * f.stat().st_size)
        r = run(dump, man, gold)
        assert r.returncode == 1
        assert "size/sha256 differs" in r.stdout

    def test_lane_break_flagged(self, tmp_path):
        dump, man, gold, bufs = stage(tmp_path)
        e = bufs[(1, 1, "in", "i")]
        raw = f16([0.0, 0.0])
        (dump / e["file"]).write_bytes(raw)
        idx = json.loads((dump / "index.json").read_text())
        for ex in idx["executions"]:
            if ex["step"] == 1 and ex["program"] == 1:
                for i in ex["inputs"]:
                    if i["port"] == "i":
                        i["sha256"] = sha(raw)   # index self-consistent, lane link broken
        (dump / "index.json").write_text(json.dumps(idx))
        r = run(dump, man, gold)
        assert r.returncode == 1
        assert "!= producer" in r.stdout or "!= goldens" in r.stdout

    def test_state_chain_break_flagged(self, tmp_path):
        dump, man, gold, bufs = stage(tmp_path)
        e = bufs[(1, 1, "in", "s0")]
        raw = f16([1.0, 1.0])   # not zeros (breaks state_zero? no: step 1, but chain vs step0 out)
        (dump / e["file"]).write_bytes(raw)
        idx = json.loads((dump / "index.json").read_text())
        for ex in idx["executions"]:
            if ex["step"] == 1 and ex["program"] == 1:
                for i in ex["inputs"]:
                    if i["port"] == "s0":
                        i["sha256"] = sha(raw)
        (dump / "index.json").write_text(json.dumps(idx))
        r = run(dump, man, gold)
        assert r.returncode == 1
        assert "step 1 in != step 0 out" in r.stdout

    def test_step0_state_not_zeros_flagged(self, tmp_path):
        dump, man, gold, bufs = stage(tmp_path)
        e = bufs[(0, 1, "in", "s0")]
        raw = f16([3.0, 3.0])
        (dump / e["file"]).write_bytes(raw)
        idx = json.loads((dump / "index.json").read_text())
        for ex in idx["executions"]:
            if ex["step"] == 0 and ex["program"] == 1:
                for i in ex["inputs"]:
                    if i["port"] == "s0":
                        i["sha256"] = sha(raw)
        (dump / "index.json").write_text(json.dumps(idx))
        r = run(dump, man, gold)
        assert r.returncode == 1
        assert "not zeros" in r.stdout

    def test_generated_mismatch_flagged(self, tmp_path):
        dump, man, gold, _ = stage(tmp_path)
        idx = json.loads((dump / "index.json").read_text())
        idx["generated_ids"] = [1, 2]
        (dump / "index.json").write_text(json.dumps(idx))
        r = run(dump, man, gold)
        assert r.returncode == 1
        assert "generated ids" in r.stdout
