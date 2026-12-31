#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Evaluate a staged Qwen MIL program in float64 and measure the M1 band.

run_mil() evaluates the ops the 38 staged programs use, with the fp16
constants from weights.bin (BLOBFILE data starts 64 bytes after the recorded
offset) and no intermediate rounding. The command line feeds each program
the M1 inputs of the per-step dump and prints, per output port, the M1
output's distance from that float64 result: the M1's own error band, which
bounds the M2-vs-M1 pass threshold per output class.
"""

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np

def _gelu(a):
    mode = str(a.get("mode", "EXACT")).upper()
    x = a["x"]
    if mode == "TANH_APPROXIMATION":
        return 0.5 * x * (1 + np.tanh(np.sqrt(2 / np.pi) * (x + 0.044715 * x ** 3)))
    if mode == "SIGMOID_APPROXIMATION":
        return x / (1 + np.exp(-1.702 * x))
    if mode == "EXACT":
        return x * (1 + _erf(x / np.sqrt(2))) / 2
    raise ValueError(f"unknown gelu mode {mode}")


def _erf(x):
    return np.vectorize(math.erf)(x)


UNARY = {
    "silu": lambda x: x / (1 + np.exp(-x)),
    "sigmoid": lambda x: 1 / (1 + np.exp(-x)),
    "softplus": lambda x: np.logaddexp(0, x),
    "relu": lambda x: np.maximum(x, 0),
    "relu6": lambda x: np.minimum(np.maximum(x, 0), 6),
    "exp": np.exp,
    "sqrt": np.sqrt,
    "tanh": np.tanh,
    "sin": np.sin,
    "cos": np.cos,
    "floor": np.floor,
    "ceil": np.ceil,
    "round": np.round,
    "abs": np.abs,
}
BINARY = {"add": np.add, "sub": np.subtract, "mul": np.multiply, "real_div": np.divide,
          "maximum": np.maximum, "minimum": np.minimum}
LINE = re.compile(r"^\s*\S.*?\s(\w+)\s*=\s*(\w+)\((.*)\)\[(.*)\];\s*$")
_NAME = re.compile(r"\w+")


def split_top(text):
    """Split on commas outside brackets."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def literal(text, env, weights):
    if _NAME.fullmatch(text):
        return env[text]
    if text.startswith("("):
        return [literal(t, env, weights) for t in split_top(text[1:-1])]
    m = re.fullmatch(r"(bool|fp16|fp32|int32|uint64|string)\((.*)\)", text)
    if m:
        kind, inner = m.groups()
        if kind == "bool":
            return inner == "true"
        if kind.startswith("fp"):
            return float.fromhex(inner) if "0x" in inner else float(inner)
        return int(inner) if kind != "string" else inner.strip('"')
    m = re.fullmatch(r"tensor<(\w+),\s*\[([^\]]*)\]>\((.*)\)", text)
    if not m:
        raise ValueError(f"unknown MIL literal {text[:80]}")
    dtype, dims, inner = m.groups()
    shape = [int(d) for d in dims.split(",") if d.strip()]
    blob = re.search(r"offset\s*=\s*uint64\((\d+)\)", inner)
    if blob:
        if dtype != "fp16":
            raise ValueError(f"BLOBFILE of {dtype}")
        count = int(np.prod(shape))
        return np.frombuffer(weights, np.float16, count, int(blob.group(1)) + 64).astype(np.float64).reshape(shape)
    return np.array(json.loads(inner), dtype=np.float64 if dtype.startswith("fp") else np.int64).reshape(shape)


# numpy computes each op in the type of its arrays, so a real fp16 array would
# round every op after the cast. Float casts stay in float64, like every other
# fp16 value here; a rounding model belongs in run_mil's post hook.
_DTYPE = {"fp16": np.float64, "fp32": np.float64, "int32": np.int32,
          "uint16": np.uint16, "uint32": np.uint32, "int16": np.int16,
          "int8": np.int8, "uint8": np.uint8, "bool": np.bool_}


def run_op(op, a):
    if op in UNARY:
        return UNARY[op](a["x"])
    # epsilon defaults match coremltools' MIL reference semantics
    # (coremltools.converters.mil.mil.ops.defs.*): rsqrt/log clamp the input
    # by an op-level epsilon before the transform; the defaults below are the
    # op-spec values (rsqrt 1e-12, log 1e-45), not a shared constant.
    if op == "log":
        return np.log(a["x"] + float(a.get("epsilon", 1e-45)))
    if op == "rsqrt":
        return 1 / np.sqrt(a["x"] + float(a.get("epsilon", 1e-12)))
    if op == "cast":
        dtype = str(a["dtype"]).lower()
        if dtype not in _DTYPE:
            raise ValueError(f"unknown cast dtype {dtype}")
        return a["x"].astype(_DTYPE[dtype])
    if op in BINARY:
        return BINARY[op](a["x"], a["y"])
    if op == "reshape":
        return a["x"].reshape([int(d) for d in a["shape"]])
    if op == "transpose":
        return np.transpose(a["x"], [int(d) for d in a["perm"]])
    if op == "pow":
        return np.power(a["x"], a["y"])
    if op == "square":
        return a["x"] ** 2
    if op in ("reduce_mean", "reduce_max", "reduce_min", "reduce_prod",
              "reduce_l1_norm", "reduce_sum_square"):
        axes = a["axes"]
        axes = None if axes is None else tuple(int(d) for d in np.atleast_1d(axes))
        keep = bool(a["keep_dims"])
        x = a["x"]
        if op == "reduce_mean":
            return x.mean(axis=axes, keepdims=keep)
        if op == "reduce_max":
            return x.max(axis=axes, keepdims=keep)
        if op == "reduce_min":
            return x.min(axis=axes, keepdims=keep)
        if op == "reduce_prod":
            return x.prod(axis=axes, keepdims=keep)
        if op == "reduce_l1_norm":
            return np.abs(x).sum(axis=axes, keepdims=keep)
        return (x ** 2).sum(axis=axes, keepdims=keep)
    if op == "clip":
        return np.clip(a["x"], float(a["alpha"]), float(a["beta"]))
    if op == "gelu":
        return _gelu(a)
    if op == "gather":
        x = a["x"]
        indices = np.asarray(a["indices"], dtype=np.int64)
        axis = int(np.asarray(a.get("axis", 0)).item())
        batch = int(np.asarray(a.get("batch_dims", 0)).item())
        if batch == 0:
            return np.take(x, indices, axis=axis)
        if axis < 0:
            axis += x.ndim
        if not 0 < batch <= axis < x.ndim or batch > indices.ndim:
            raise ValueError("gather needs batch_dims <= axis and indices rank")
        if x.shape[:batch] != indices.shape[:batch]:
            raise ValueError("gather batch dimensions must match")
        # Keep batch coordinates paired. Broadcast the index list over the
        # other x axes, then restore just the non-batch index dimensions.
        tail = indices.shape[batch:]
        shape = (indices.shape[:batch] + (1,) * (axis - batch)
                 + (math.prod(tail),) + (1,) * (x.ndim - axis - 1))
        selected = np.take_along_axis(x, indices.reshape(shape), axis=axis)
        return selected.reshape(x.shape[:axis] + tail + x.shape[axis + 1:])
    if op == "squeeze":
        axes = a.get("axes")
        return np.squeeze(a["x"], axis=None if axes is None else
                          tuple(int(d) for d in np.atleast_1d(axes)))
    if op == "expand_dims":
        return np.expand_dims(a["x"], tuple(int(d) for d in np.atleast_1d(a["axes"])))
    if op == "matmul":
        x, y = a["x"], a["y"]
        return np.matmul(x.swapaxes(-1, -2) if a.get("transpose_x", False) else x,
                         y.swapaxes(-1, -2) if a.get("transpose_y", False) else y)
    if op in ("reduce_sum", "reduce_l2_norm"):
        axes = tuple(int(d) for d in a["axes"])
        if op == "reduce_sum":
            return a["x"].sum(axis=axes, keepdims=a["keep_dims"])
        return np.sqrt((a["x"] ** 2).sum(axis=axes, keepdims=a["keep_dims"]))
    if op == "slice_by_size":
        x = a["x"]
        begin, size = np.asarray(a["begin"]), np.asarray(a["size"])
        if begin.shape != (x.ndim,) or size.shape != (x.ndim,):
            raise ValueError("slice_by_size needs one begin and size per input axis")
        slices = []
        for axis, (extent, b, s) in enumerate(zip(x.shape, begin, size)):
            start, count = int(b), int(s)
            # MIL counts a negative begin from the end before adding size.
            # Passing [-1:0] to NumPy would normalize only the start.
            if start < 0:
                start += extent
                if start < 0:
                    raise ValueError(f"slice_by_size begin {b} precedes axis {axis} of length {extent}")
            slices.append(slice(start, None if count == -1 else start + count))
        return x[tuple(slices)]
    if op == "concat":
        if a["interleave"]:
            raise ValueError("concat interleave")
        return np.concatenate(a["values"], axis=int(np.asarray(a["axis"]).item()))
    if op == "pad":
        # MIL's pad takes 2*N values for the LAST N dims (N <= rank); prepend
        # zero-pairs for the untouched leading axes.
        x = a["x"]
        pairs = np.asarray(a["pad"], dtype=np.int64).reshape(-1, 2)
        if len(pairs) > x.ndim:
            raise ValueError(f"pad has {len(pairs)} pairs > rank {x.ndim}")
        pad = [(0, 0)] * (x.ndim - len(pairs)) + list(map(tuple, pairs))
        mode = str(a["mode"]).lower()
        if mode == "constant":
            return np.pad(x, pad, mode="constant",
                          constant_values=float(a["constant_val"]))
        if mode == "reflect":
            return np.pad(x, pad, mode="reflect")
        if mode == "replicate":
            return np.pad(x, pad, mode="edge")
        raise ValueError(f"pad mode {mode}")
    if op == "tile":
        return np.tile(a["x"], [int(d) for d in np.atleast_1d(a["reps"])])
    if op == "broadcast_to":
        return np.broadcast_to(a["x"], [int(d) for d in a["shape"]])
    if op == "where":
        return np.where(np.asarray(a["cond"], dtype=bool), a["x"], a["y"])
    if op == "softmax":
        axis = int(np.asarray(a["axis"]).item())
        x = a["x"] - a["x"].max(axis=axis, keepdims=True)
        return np.exp(x) / np.exp(x).sum(axis=axis, keepdims=True)
    raise ValueError(f"unsupported MIL op {op}")


def _arg_spec(text):
    """Compile one op argument to a resolver tuple for run_mil: (0, name)
    reads env at run time, (1, value) is an already-parsed literal, and
    (2, specs) is a tuple of resolvers — exactly literal()'s three cases,
    decided once at parse instead of per call."""
    if _NAME.fullmatch(text):
        return (0, text)
    if text.startswith("("):
        return (2, tuple(_arg_spec(t) for t in split_top(text[1:-1])))
    return (1, literal(text, {}, None))


def _resolve(spec, env):
    kind = spec[0]
    if kind == 0:
        return env[spec[1]]
    if kind == 1:
        return spec[1]
    return [_resolve(s, env) for s in spec[1]]


def parse_mil(mil_path):
    """One MIL program as (input shapes, float64 constants, ops, returned
    names), for run_mil. weights.bin is memory-mapped. Each op's argument
    strings are compiled once into _arg_spec resolvers, so run_mil pays a
    dict lookup per argument, not a literal() parse."""
    mil_path = Path(mil_path)
    weights = np.memmap(mil_path.parent / "weights.bin", np.uint8, "r")
    text = mil_path.read_text()
    sig = re.search(r"func main<\w+>\((.*?)\)\s*\{", text, re.S).group(1)
    shapes = {}
    for decl in split_top(sig):
        m = re.fullmatch(r"tensor<\w+,\s*\[([^\]]*)\]>\s+(\w+)", decl)
        shapes[m.group(2)] = [int(d) for d in m.group(1).split(",")]
    consts, raw_ops = {}, []
    for line in text.splitlines():
        m = LINE.match(line)
        if not m:
            continue
        name, op, args, attrs = m.groups()
        if op == "const":
            consts[name] = literal(re.search(r"\bval\s*=\s*(.*)$", attrs).group(1), consts, weights)
        else:
            raw_ops.append((name, op, args))
    returns = re.search(r"\}\s*->\s*\(([^)]*)\)", text).group(1)
    # consts is complete only after the whole body is scanned, so compile
    # op arguments in a second pass: const_args must see consts defined
    # after the op that names them, matching run_mil's env = dict(consts).
    ops = []
    for name, op, args in raw_ops:
        raw = {k.strip(): v.strip() for k, v in (p.split("=", 1) for p in split_top(args))}
        spec = tuple((k, _arg_spec(v)) for k, v in raw.items())
        cargs = frozenset(k for k, s in spec if s[0] == 0 and s[1] in consts)
        ops.append((name, op, spec, cargs))
    return shapes, consts, ops, [n.strip() for n in returns.split(",")]


def run_mil(program, inputs, post=None):
    """Run a parsed program or one with raw (name, op, args) entries.
    inputs: name -> array (any float dtype). Returns name -> float64 array
    for every returned tensor. post(op, value, const_args), if given,
    replaces each op result (a rounding model); const_args holds the names
    of the op's arguments that are constants."""
    shapes, consts, ops, returns = program
    env = dict(consts)
    env.update({n: np.asarray(inputs[n], dtype=np.float64).reshape(s) for n, s in shapes.items()})
    for entry in ops:
        if len(entry) == 4:
            name, op, spec, cargs = entry
            args = {k: _resolve(s, env) for k, s in spec}
        else:
            # Rewrite parity tools assemble raw op dictionaries without parse_mil.
            name, op, raw = entry
            args = {k: literal(v, env, None) for k, v in raw.items()}
            cargs = {k for k, v in raw.items() if v in consts} if post else None
        out = run_op(op, args)
        env[name] = post(op, out, cargs) if post else out
    return {n: env[n] for n in returns}


def main(argv=None):
    from qwen_m2_conform import compare, m1_io, parse_list

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dump", default="/var/tmp/qwen38-step-goldens")
    ap.add_argument("--mil-dir", required=True, help="dir with prog_NNN/model.mil and weights.bin")
    ap.add_argument("--steps", default="0,1,2,11,12,13")
    ap.add_argument("--progs", default="0-37")
    args = ap.parse_args(argv)
    dump = Path(args.dump)
    index = json.loads((dump / "index.json").read_text())
    executions = {(e["step"], e["program"]): e for e in index["executions"]}
    for prog in parse_list(args.progs):
        program = parse_mil(Path(args.mil_dir) / f"prog_{prog:03d}" / "model.mil")
        for step in parse_list(args.steps):
            execution = executions[step, prog]
            ins = {n: a for n, (a, _) in m1_io(dump, execution, "inputs").items()}
            ref = run_mil(program, ins)
            for name, (m1, entry) in m1_io(dump, execution, "outputs").items():
                exact = ref[name].ravel()
                c = compare(m1, exact)
                print(json.dumps({"prog": prog, "step": step, "port": name, "kind": entry["kind"],
                                  "lane": entry["lane"], "m1_vs_fp64_rel_l2": c["rel_l2"],
                                  "m1_vs_fp64_max_abs": c["max_abs"],
                                  "fp64_rms": float(np.sqrt(np.mean(exact ** 2)))}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
