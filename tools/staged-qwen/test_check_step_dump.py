#!/usr/bin/env python3
"""Self-test for tools/staged-qwen/check_step_dump.py.

Builds a synthetic two-program, two-step dump (index.json + fp16 files +
manifest + goldens.json) that satisfies every check the tool runs:
size/sha256 of each file, goldens hashes at the goldens step (state
inputs at step 0), ctx host tables (oh/inv/mask), the lane chain
(producer output -> consumer input), step-0 zero state, and the
step-to-step state chain. Then mutates the fixture and expects a FAIL
for each broken invariant. Host-run (stdlib + numpy).
"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "tools/staged-qwen/check_step_dump.py"

M = 4


def f16(vals):
    return np.array(vals, np.float16).tobytes()


def make_fixture(root, mutate=None):
    dump = Path(root) / "dump"
    dump.mkdir()
    files = {}

    def put(name, raw):
        p = dump / name
        p.write_bytes(raw)
        files[name] = raw

    # values per step: prog0 x_in (host embed), y (lane x), s_out (state);
    # prog1 x2_in (= y), z (lane h); prog0 s_in (state chain)
    X = {0: f16([1, 2, 3, 4]), 1: f16([5, 6, 7, 8])}
    Y = {0: f16([9, 9, 9, 9]), 1: f16([8, 8, 8, 8])}
    Z = {0: f16([0.5] * 4), 1: f16([0.25] * 4)}
    SO = {0: f16([1, 0, 0, 1]), 1: f16([0, 1, 1, 0])}
    SI = {0: bytes(8), 1: SO[0]}

    def ctx_tables(step):
        oh = np.zeros((1, M, 1), np.float16); oh[0, step, 0] = 1.0
        inv = np.ones((1, M, 1), np.float16); inv[0, step, 0] = 0.0
        mask = np.full((1, 1, M), -1e4, np.float16); mask[..., :step + 1] = 0.0
        return {"oh": oh.tobytes(), "inv": inv.tobytes(), "mask": mask.tobytes()}

    executions = []
    goldens = {"0": {"srcs": [], "dsts": []}, "1": {"srcs": [], "dsts": []}}

    for step in (0, 1):
        t = ctx_tables(step)
        ins0, outs0 = [], []
        for port, raw in (("x_in", X[step]), ("oh", t["oh"]),
                          ("s_in", SI[step])):
            name = f"s{step}_p0_{port}.f16"
            put(name, raw)
            ins0.append({"file": name, "bytes": len(raw), "shape": [1, 4],
                         "sha256": hashlib.sha256(raw).hexdigest(), "port": port})
        for port, raw in (("y", Y[step]), ("s_out", SO[step])):
            name = f"s{step}_p0_{port}.f16"
            put(name, raw)
            outs0.append({"file": name, "bytes": len(raw), "shape": [1, 4],
                          "sha256": hashlib.sha256(raw).hexdigest(), "port": port})
        executions.append({"step": step, "program": 0,
                           "inputs": ins0, "outputs": outs0})

        ins1, outs1 = [], []
        for port, raw in (("x2_in", Y[step]), ("inv", t["inv"])):
            name = f"s{step}_p1_{port}.f16"
            put(name, raw)
            ins1.append({"file": name, "bytes": len(raw), "shape": [1, 4] if port != "inv" else [1, M, 1],
                         "sha256": hashlib.sha256(raw).hexdigest(), "port": port})
        name = f"s{step}_p1_z.f16"
        put(name, Z[step])
        outs1.append({"file": name, "bytes": len(Z[step]), "shape": [1, 4],
                      "sha256": hashlib.sha256(Z[step]).hexdigest(), "port": "z"})
        executions.append({"step": step, "program": 1,
                           "inputs": ins1, "outputs": outs1})

    G = 1
    def sha(raw):
        return hashlib.sha256(raw).hexdigest()
    t1 = ctx_tables(G)
    goldens["0"] = {"srcs": [sha(X[G]), sha(t1["oh"]), sha(SI[0])],
                    "dsts": [sha(Y[G]), sha(SO[G])]}
    goldens["1"] = {"srcs": [sha(Y[G]), sha(t1["inv"])], "dsts": [sha(Z[G])]}

    manifest = {"programs": [
        {"srcs": [{"port": "x_in", "kind": "lane", "lane": "x"},
                  {"port": "oh", "kind": "ctx", "lane": "oh"},
                  {"port": "s_in", "kind": "state_in", "lane": "s"}],
         "dsts": [{"port": "y", "lane": "x"}, {"port": "s_out", "lane": "s"}],
         "states": [{"in_port": "s_in", "out_port": "s_out"}]},
        {"srcs": [{"port": "x2_in", "kind": "lane", "lane": "x"},
                  {"port": "inv", "kind": "ctx", "lane": "inv"}],
         "dsts": [{"port": "z", "lane": "h"}],
         "states": []},
    ]}

    index = {"max_len": M, "steps": [0, 1], "executions": executions,
             "generated_ids": [11, 22], "reference_generated_ids": [11, 22]}

    def rewrite(fname, raw):
        """Mutate content while keeping file/index sha consistent, so the
        semantic checks (not the size/sha check) catch the change."""
        (dump / fname).write_bytes(raw)
        for ex in index["executions"]:
            for e in ex["inputs"] + ex["outputs"]:
                if e["file"] == fname:
                    e["sha256"] = hashlib.sha256(raw).hexdigest()
                    e["bytes"] = len(raw)

    if mutate == "bad_sha":
        # file corrupted but index not updated -> caught at size/sha
        (dump / "s1_p1_z.f16").write_bytes(b"\x00" * 8)
    elif mutate == "bad_ctx":
        rewrite("s1_p0_oh.f16", bytes(8))
    elif mutate == "bad_lane":
        rewrite("s1_p1_x2_in.f16", f16([7, 7, 7, 7]))
    elif mutate == "bad_state0":
        rewrite("s0_p0_s_in.f16", f16([1] * 4))
    elif mutate == "bad_state_chain":
        rewrite("s1_p0_s_in.f16", f16([3] * 4))
    elif mutate == "bad_ids":
        index["reference_generated_ids"] = [99]

    (dump / "index.json").write_text(json.dumps(index))
    Path(root, "manifest.json").write_text(json.dumps(manifest))
    Path(root, "goldens.json").write_text(json.dumps(goldens))
    return dump


def run(root, extra=()):
    return subprocess.run(
        [sys.executable, str(TOOL), "--dump", str(Path(root) / "dump"),
         "--manifest", str(Path(root) / "manifest.json"),
         "--goldens", str(Path(root) / "goldens.json"),
         "--goldens-step", "1", *extra],
        capture_output=True, text=True)


def main():
    fails = []

    def check(name, cond, detail=""):
        if not cond:
            fails.append(f"{name}: {detail}")

    with tempfile.TemporaryDirectory() as tmp:
        make_fixture(tmp)
        r = run(tmp)
        check("clean passes", r.returncode == 0, f"rc={r.returncode} out={r.stdout[-300:]} {r.stderr[-200:]}")
        check("counts", "problems=0" in r.stdout, r.stdout[-200:])

    for mut, want in (("bad_sha", "s1_p1_z.f16"),
                      ("bad_ctx", "ctx oh"),
                      ("bad_lane", "lane x"),
                      ("bad_state0", "state input not zeros"),
                      ("bad_state_chain", "in != step"),
                      ("bad_ids", "generated ids")):
        with tempfile.TemporaryDirectory() as tmp:
            make_fixture(tmp, mutate=mut)
            r = run(tmp)
            check(f"{mut} fails", r.returncode == 1, f"rc={r.returncode}")
            check(f"{mut} names", want in r.stdout, r.stdout[-300:])

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
