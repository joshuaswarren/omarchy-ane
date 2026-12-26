#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""ABBA x3 host benchmark for the MIL-eval parse/resolve fast path.

Arm A (base): tools/mil_eval.py from origin/main — parse_mil re-reads
model.mil and re-materializes every fp16 BLOBFILE constant to float64 on
each call, and run_mil re-parses every op's argument literals (regex,
split_top, int/float conversions) on each call.
Arm B (new): the worktree tools/mil_eval.py — parse_mil compiles each op's
arguments into resolver tuples once, and run_mil resolves a name against
env or returns the parsed literal, no per-call parsing.

Both arms drive the qwen_precision chain loop shape: N synthetic programs
x S steps x R runs. Arm A calls parse_mil per program per step (the
retired call pattern); arm B parses each program once up front (the new
call pattern in qwen_precision.py) and reuses it. Inputs per (step, prog,
run) are drawn from one seeded stream so both arms evaluate identical
data; a post hook (the runs' rounding model shape) observes every op and
its const-arg names on both arms.

Bit-exactness: before any timing, a full untimed pass asserts every
(step, prog, run) output port is np.array_equal across arms and the
post-hook observation sequences — (op name, sorted const_args) — match.
Only then do the interleaved A B B A | B A A B | A B B A runs time.

Usage: mil_eval_abba.py [--progs N] [--steps N] [--runs N] [--reps N]
"""

import argparse
import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("ANE_REPO", HERE.parent))
sys.path.insert(0, str(HERE))

import mil_eval  # noqa: E402


def load_base():
    """origin/main's tools/mil_eval.py as a separate module."""
    src = subprocess.check_output(
        ["git", "-C", str(REPO), "show", "origin/main:tools/mil_eval.py"])
    path = Path(tempfile.mkdtemp(prefix="mil-eval-base-")) / "mil_eval_base.py"
    path.write_bytes(src)
    spec = importlib.util.spec_from_file_location("mil_eval_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def gen_prog(root, idx, rng):
    """One staged-style program: BLOBFILE fp16 constants, then a chain of
    ops exercising every argument form MIL uses — bare names, scalar
    literals, int/bool flags, and tuples mixing names with literals."""
    prog = root / f"prog_{idx:03d}"
    prog.mkdir()
    w0 = rng.randrange(2)  # vary layouts a little without changing shape
    mats = [(8, 16), (16, 16), (16, 8)] if w0 == 0 else [(8, 8), (8, 16), (16, 8)]
    off = 0
    consts, wbytes = [], []
    for c, (r, cols) in enumerate(mats):
        n = r * cols
        blob = np.arange(n, dtype=np.float64).astype(np.float16)
        wbytes.append(blob.tobytes())
        consts.append(f'    tensor<fp16, [{r}, {cols}]> w{c} = const()'
                      f'[val = tensor<fp16, [{r}, {cols}]>(BLOBFILE[offset = uint64({off})])];\n')
        off += blob.nbytes
    (prog / "weights.bin").write_bytes(b"\0" * 64 + b"".join(wbytes))
    body = [f'    tensor<fp32, [1]> k{c} = const()[val = tensor<fp32, [1]>([{0.25 * (c + 1)})]];\n'
            for c in range(3)]
    # Chain dims: x[1,Xin] @ w0[Xin,C0] -> +s[1,C0] -> @ w1[C0,C1] ->
    # shape ops -> @ w2[C1,C2] -> reduce -> out. Inputs: x and s.
    xin, c0, c1, c2 = mats[0][0], mats[0][1], mats[1][1], mats[2][1]
    lines = [
        f'func main<ios17>(tensor<fp32, [1, {xin}]> x, tensor<fp32, [1, {c0}]> s) {{\n',
        *consts, *body,
        f'    tensor<fp32, [1, {c0}]> y0 = matmul(x = x, y = w0, '
        'transpose_x = bool(false), transpose_y = bool(false))[];\n',
        f'    tensor<fp32, [1, {c0}]> y1 = add(x = y0, y = s)[];\n',
        f'    tensor<fp32, [{c0}]> y2 = squeeze(x = y1, axes = (int32(0)))[];\n',
        f'    tensor<fp32, [1, {c0}]> y2b = expand_dims(x = y2, axes = (int32(0)))[];\n',
        f'    tensor<fp32, [1, {c1}]> y3 = matmul('
        'x = y2b, y = w1, transpose_x = bool(false), '
        'transpose_y = bool(false))[];\n',
        f'    tensor<fp32, [1, {c1}]> y4 = reshape(x = y3, shape = (int32(1), int32({c1})))[];\n',
        f'    tensor<fp32, [1, {c1}]> y5 = mul(x = y4, y = k0)[];\n',
        f'    tensor<fp32, [1, {c1}]> y6 = transpose(x = y5, perm = (int32(0), int32(1)))[];\n',
        f'    tensor<fp32, [2, {c1}]> y7 = concat('
        'values = (y6, y6), axis = int32(0), interleave = bool(false))[];\n',
        f'    tensor<fp32, [1, {c1}]> y8 = slice_by_size('
        f'x = y7, begin = (int32(0), int32(0)), size = (int32(1), int32({c1})))[];\n',
        f'    tensor<fp32, [1, {c1}]> y9 = rsqrt(x = y8, epsilon = fp32(1e-12))[];\n',
        f'    tensor<fp32, [1, {c2}]> ya = matmul(x = y9, y = w2, '
        'transpose_x = bool(false), transpose_y = bool(false))[];\n',
        f'    tensor<fp32, [1, {c2}]> yb = mul(x = ya, y = k1)[];\n',
        f'    tensor<fp32, [1]> yc = reduce_sum(x = yb, axes = (int32(1)), keep_dims = bool(false))[];\n',
        f'    tensor<fp32, [1]> yd = add(x = yc, y = k2)[];\n',
        '    tensor<fp32, [1]> out0 = softmax(x = yd, axis = int32(0))[];\n',
        '    tensor<fp16, [1]> out1 = cast(x = yc, dtype = string("fp16"))[];\n',
        '} -> (out0, out1)\n',
    ]
    (prog / "model.mil").write_text("".join(lines))
    return prog / "model.mil", {"x": [1, xin], "s": [1, c0]}


def fp16(v):
    return np.asarray(v).astype(np.float16).astype(np.float64)


def drive(mod, mils, steps, runs, cache):
    """The chain loop shape: per step, per program, per run — parse (or
    reuse, when cache is on) then run_mil with a rounding post. Returns the
    (outputs, post observations) transcript for the parity gate."""
    programs, outs, seen = {}, [], []

    def post(op, v, cargs):
        seen.append((op, tuple(sorted(cargs))))
        return fp16(v)

    for step in range(steps):
        rng = random.Random(10_000 + step)
        for i, (mil, shapes) in enumerate(mils):
            if cache:
                if i not in programs:
                    programs[i] = mod.parse_mil(mil)
                program = programs[i]
            else:
                program = mod.parse_mil(mil)
            for r in range(runs):
                ins = {n: np.array([rng.random() for _ in range(int(np.prod(s)))],
                                   dtype=np.float64).reshape(s)
                       for n, s in shapes.items()}
                outs.append(mod.run_mil(program, ins, post))
    return outs, seen


def transcript_equal(a, b):
    outs_a, seen_a = a
    outs_b, seen_b = b
    if len(outs_a) != len(outs_b) or seen_a != seen_b:
        return False
    for oa, ob in zip(outs_a, outs_b):
        if oa.keys() != ob.keys():
            return False
        for k in oa:
            if not np.array_equal(oa[k], ob[k]):
                return False
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--progs", type=int, default=4)
    p.add_argument("--steps", type=int, default=6)
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--reps", type=int, default=3)
    a = p.parse_args()

    base = load_base()
    rng = random.Random(7)
    with tempfile.TemporaryDirectory(prefix="mil-eval-abba-") as tmp:
        mils = [gen_prog(Path(tmp), i, rng) for i in range(a.progs)]

        def arm_a():
            return drive(base, mils, a.steps, a.runs, cache=False)

        def arm_b():
            return drive(mil_eval, mils, a.steps, a.runs, cache=True)

        # Parity gate first: identical transcripts before any timing.
        ta, tb = arm_a(), arm_b()
        if not transcript_equal(ta, tb):
            print("PARITY FAILURE: arms produced different outputs or "
                  "post observations", file=sys.stderr)
            raise SystemExit(2)

        times = {"A": [], "B": []}
        for arm in "ABBA" * a.reps:
            t0 = time.perf_counter()
            arm_a() if arm == "A" else arm_b()
            times[arm].append(time.perf_counter() - t0)
        for arm in "AB":
            times[arm].sort()
        ma, mb = (times[arm][len(times[arm]) // 2] for arm in "AB")
        per_a = ma / (a.progs * a.steps * a.runs)
        per_b = mb / (a.progs * a.steps * a.runs)
        print(f"arm A (re-parse + literal-per-call): {per_a * 1e3:.3f} ms/step-run")
        print(f"arm B (cached parse + arg specs):    {per_b * 1e3:.3f} ms/step-run")
        print(f"speedup {ma / mb if mb else float('inf'):.1f}x "
              f"({a.progs} progs x {a.steps} steps x {a.runs} runs)")
        print(json.dumps({"ms_per_step_run": {"before": per_a * 1e3, "after": per_b * 1e3},
                          "speedup": ma / mb if mb else None}))


if __name__ == "__main__":
    main()
