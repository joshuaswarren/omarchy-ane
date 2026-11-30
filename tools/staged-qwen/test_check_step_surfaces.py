#!/usr/bin/env python3
"""Self-test for tools/staged-qwen/check_step_surfaces.py.

Synthetic capture dir (surfaces/eval_NNN.json + raw IOSurfaces +
dense .npy) plus plan and export manifest drive main() end-to-end:
good fixture passes with padding bytes counted; mutants hit each
refusal path (layout mismatch, short surface, data-byte diff,
all-zero paired state). Host-run (numpy only).
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "css", REPO / "tools/staged-qwen/check_step_surfaces.py")
css = importlib.util.module_from_spec(spec)
spec.loader.exec_module(css)

# n=1, c=2, h=4, w=4, plane=48 (16B channel gap), row=8
GEOM = [1, 2, 4, 4, 48, 8]
SPAN = 1 * 2 * 48


def dense_arr(seed):
    rng = np.random.default_rng(seed)
    return rng.random((1, 2, 4, 4), dtype=np.float64).astype(np.float16)


def surface_for(dense, geom=GEOM):
    raw = bytearray(b"\xff" * SPAN)  # nonzero pad -> counted
    offs = css.data_offsets(geom)
    b = dense.tobytes()
    for i, off in enumerate(offs):
        raw[off:off + 2] = b[2 * i:2 * i + 2]
    return bytes(raw)


def live_attrs(port, geom=GEOM, row=None):
    n, c, h, w, plane, r = geom
    return {"Symbol": port + "@x", "Batches": n, "Channels": c,
            "Height": h, "Width": w, "PlaneStride": plane,
            "RowStride": r if row is not None else r}


def eval_rec(ins, outs):
    return {"model_attributes": {"NetworkStatusList": [{
                "LiveInputList": [live_attrs(p) for p in ins],
                "LiveOutputList": [live_attrs(p) for p in outs]}]},
            "input_indices": list(range(len(ins))),
            "output_indices": list(range(len(outs))),
            "inputs": [{"file": f"{p}.raw"} for p in ins],
            "outputs": [{"file": f"{p}.raw"} for p in outs]}


def build(tmp, mutate=None):
    root = Path(tmp)
    sdir, ddir = root / "cap/surfaces", root / "cap/dense"
    sdir.mkdir(parents=True)
    ddir.mkdir(parents=True)

    din, dout = dense_arr(1), dense_arr(2)
    np.save(ddir / "prog_000_in_in0.npy", din)
    np.save(ddir / "prog_000_out_out0.npy", dout)

    in_raw = surface_for(din)
    out_for_raw = dout.copy()
    if mutate == "data":
        out_for_raw[0, 0, 0, 0] += 1  # surface differs from npy
    out_raw = surface_for(out_for_raw)
    if mutate == "short":
        out_raw = out_raw[:SPAN - 4]
    (sdir / "in0.raw").write_bytes(in_raw)
    (sdir / "out0.raw").write_bytes(out_raw)

    # resident state: step-0 "s0" output bytes equal step-1 "s0i" input
    state = dense_arr(3)
    if mutate == "zero-state":
        state = np.zeros((1, 2, 4, 4), np.float16)
    (sdir / "s0.raw").write_bytes(surface_for(state))
    (sdir / "s0i.raw").write_bytes(surface_for(state))

    e0 = eval_rec(["in0"], ["out0", "s0"])
    if mutate == "layout":
        e0["model_attributes"]["NetworkStatusList"][0]["LiveInputList"][0]["RowStride"] = 4
    (sdir / "eval_000.json").write_text(json.dumps(e0))
    (sdir / "eval_001.json").write_text(json.dumps(eval_rec(["in0", "s0i"], ["out0"])))

    plan = {"programs": [{"surfaces": [{"port": p, "nchw": GEOM}
                                       for p in ("in0", "out0", "s0", "s0i")]}]}
    (root / "plan.json").write_text(json.dumps(plan))
    (root / "exp").mkdir()
    (root / "exp/manifest.json").write_text(json.dumps(
        {"programs": [{"states": [{"out_port": "s0", "in_port": "s0i"}]}]}))
    return root


def run(root):
    argv = sys.argv
    sys.argv = ["check_step_surfaces.py", "--capture", str(root / "cap"),
                "--plan", str(root / "plan.json"), "--export", str(root / "exp")]
    import io, contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = css.main()
    finally:
        sys.argv = argv
    return rc, buf.getvalue()


def main():
    fails = []

    # helpers
    offs = css.data_offsets(GEOM)
    if list(offs[:4]) != [0, 2, 4, 6] or list(offs[16:20]) != [48, 50, 52, 54]:
        fails.append(f"data_offsets wrong: {offs[:4]} {offs[16:20]}")
    if len(offs) != 32:
        fails.append(f"offs count {len(offs)}")
    raw = bytearray(SPAN)
    for i, off in enumerate(offs):
        raw[off:off + 2] = i.to_bytes(2, "little")
    if css.as_bytes_at(bytes(raw), offs) != b"".join(
            i.to_bytes(2, "little") for i in range(32)):
        fails.append("as_bytes_at mismatch")

    # good fixture: passes; padding bytes counted, surfaces checked
    with tempfile.TemporaryDirectory() as tmp:
        rc, out = run(build(tmp))
        if rc != 0 or "PASS" not in out:
            fails.append(f"good fixture refused: {out}")
        rec = json.loads(out.splitlines()[0])
        if rec["surfaces_checked"] != 3:
            fails.append(f"checked {rec['surfaces_checked']} != 3")
        if rec["nonzero_padding_bytes"] == 0:
            fails.append("expected nonzero padding count")

    for name, frag in [
        ("layout", "runtime layout"),
        ("short", "< packed span"),
        ("data", "data bytes differ"),
        ("zero-state", "all zero at step 1"),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            rc, out = run(build(tmp, mutate=name))
            if rc == 0 or frag not in out:
                fails.append(f"{name} not refused: {out}")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
