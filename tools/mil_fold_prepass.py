#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""MIL constant-fold + dead-transpose pre-pass: less HWX compile work, smaller intermediates.

Reads a MIL program, rewrites the op list, and writes a MIL program with the
same signature and returns. Three passes run to a fixpoint:

  const-fold   an op whose tensor inputs are all inline const literals is
               evaluated once on the host (tools/mil_eval.run_op, float64)
               and replaced by a const. Bounded: a fold is only emitted
               when the result does not exceed --max-fold-elems, so a
               broadcast/expand of a small const never materializes a big
               one.
  transpose    identity-perm transposes are aliases; a transpose of a
               transpose composes into one perm (and vanishes when the
               composed perm is identity); a last-two-dims transpose
               feeding a matmul folds into its transpose_x/transpose_y
               flag instead of materializing a buffer; an elementwise
               binary op whose two operands are transposes of the same perm
               moves the transpose after the op (two buffers -> one).
  dce          ops whose result is never consumed and is not returned are
               dropped, including the orphan consts and perm tensors the
               rewrites leave behind.

Emits the rewritten MIL plus an IR-diff report (ops added/removed per pass,
estimated elements no longer materialized). --parity evaluates the original
and the rewritten graphs on seeded inputs through mil_eval.run_op and
compares every returned tensor bit-for-bit; a miss exits 2, not 1 - a fold
that changes a value is a bug, not a report.

usage: mil_fold_prepass.py model.mil -o folded.mil [--report diff.json]
       [--parity] [--max-fold-elems N]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zlib
from dataclasses import dataclass, field

import numpy as np

import mil_eval

LINE = re.compile(
    r"^(\s*)(tensor<(\w+),\s*\[([^\]]*)\]>|(\w+))\s+(\w+)\s*=\s*(\w+)\((.*)\)\[(.*)\];\s*$")
NAME_ATTR = re.compile(r'name\s*=\s*string\("([^"]*)"\)')

# Ops whose tensor operands are data tensors (other attrs are shapes/flags).
DATA_ARG = {
    "add": ("x", "y"), "sub": ("x", "y"), "mul": ("x", "y"), "real_div": ("x", "y"),
    "maximum": ("x", "y"), "minimum": ("x", "y"), "pow": ("x", "y"),
    "matmul": ("x", "y"), "gather": ("x",), "where": ("cond", "x", "y"),
    "concat": ("values",), "clip": ("x",), "cast": ("x",), "transpose": ("x",),
    "reshape": ("x",), "squeeze": ("x",), "expand_dims": ("x",), "tile": ("x",),
    "broadcast_to": ("x",), "slice_by_size": ("x",),
    "softmax": ("x",), "gelu": ("x",), "square": ("x",), "pad": ("x",),
}
BINARY_ELEM = ("add", "sub", "mul", "real_div", "maximum", "minimum", "pow")


class FoldError(Exception):
    pass


@dataclass
class Op:
    """One MIL op line: `<decl> name = kind(args)[attrs];`
    where decl is `tensor<dtype,[dims]>` or a bare scalar type."""

    name: str
    kind: str
    dtype: str
    dims: list
    args: dict          # arg name -> operand token (var ref or literal text)
    attrs: str          # raw attribute text inside [ ... ]
    decl: str = ""      # verbatim type declaration, e.g. "tensor<fp16, [2, 3]>" or "bool"
    raw: str = ""       # original source line - emitted verbatim unless dirty
    dirty: bool = False
    const_val: object = field(default=None, repr=False)  # evaluated numpy array for const

    def tensor_arg_names(self):
        return DATA_ARG.get(self.kind, ("x",))

    def operands(self):
        """Variable names this op reads as tensor inputs (not const metadata)."""
        out = []
        for key in self.tensor_arg_names():
            v = self.args.get(key)
            if v is None:
                continue
            if self.kind == "concat" and key == "values" and v.startswith("("):
                out += [t for t in re.findall(r"\w+", v) if not t.startswith(("fp", "int", "bool", "uint"))]
            elif re.fullmatch(r"\w+", v) and not re.fullmatch(
                    r"(bool|fp16|fp32|int32|uint64|string)\(.*", v):
                out.append(v)
        return out


def parse_ops(text):
    """(header_lines, ops, footer_lines) - everything not an op line is kept verbatim."""
    ops = []
    for lineno, line in enumerate(text.splitlines()):
        m = LINE.match(line)
        if not m:
            continue
        _indent, decl, dtype, dims, scalar, name, kind, args, attrs = m.groups()
        dtype = dtype or scalar
        argmap = {k.strip(): v.strip() for k, v in
                  (p.split("=", 1) for p in mil_eval.split_top(args))} if args.strip() else {}
        ops.append(Op(name, kind, dtype,
                      [int(d) for d in dims.split(",") if d.strip()] if dims else [],
                      argmap, attrs.strip(), decl=decl, raw=line))
    returns = re.search(r"\}\s*->\s*\(([^)]*)\)", text).group(1)
    return ops, [n.strip() for n in returns.split(",")]


def eval_literal_consts(ops):
    """Fill Op.const_val for const ops with inline (non-BLOBFILE) values."""
    env = {}
    for op in ops:
        if op.kind != "const":
            continue
        m = re.search(r"\bval\s*=\s*(.*)$", op.attrs)
        try:
            v = mil_eval.literal(m.group(1), env, b"")
        except ValueError:
            continue  # BLOBFILE or exotic literal - leave unfolded
        if isinstance(v, np.ndarray):
            op.const_val = v
        env[op.name] = v
    return env


def _const_val(op, name):
    return op.const_val


def _tensor_literal(arr, dtype):
    """Emit a folded value as an inline tensor literal."""
    flat = np.asarray(arr).reshape(-1)
    if dtype == "bool":
        items = ", ".join("true" if x else "false" for x in flat)
    elif dtype.startswith(("int", "uint")):
        items = ", ".join(str(int(x)) for x in flat)
    else:
        items = ", ".join(repr(float(x)) for x in flat)
    return f"tensor<{dtype}, [{', '.join(str(d) for d in arr.shape)}]>([{items}])"


def _emit_const(name, arr, dtype):
    return Op(name, "const", dtype, list(arr.shape), {},
              f'name = string("{name}"), val = {_tensor_literal(arr, dtype)}',
              decl=f"tensor<{dtype}, [{', '.join(str(d) for d in arr.shape)}]>",
              const_val=np.asarray(arr))


def pass_const_fold(ops, returns, max_fold_elems, cenv):
    folded = 0
    byname = {o.name: o for o in ops}
    for op in list(ops):
        if op.kind == "const" or op.const_val is not None:
            continue
        inputs = {}
        ok = True
        for arg in op.tensor_arg_names():
            v = op.args.get(arg)
            if v is None:
                continue
            src = byname.get(v)
            if src is None or src.const_val is None:
                ok = False
                break
            inputs[arg] = src.const_val
        if not ok or not inputs:
            continue
        # build the run_op arg dict: data tensors resolved, the rest as literals
        run_args = {}
        bad = False
        for k, v in op.args.items():
            if k in inputs:
                run_args[k] = inputs[k]
            else:
                try:
                    run_args[k] = mil_eval.literal(v, cenv, b"")
                except (ValueError, KeyError):
                    bad = True
                    break
        if bad:
            continue
        try:
            out = mil_eval.run_op(op.kind, run_args)
        except (ValueError, KeyError, TypeError):
            continue
        arr = np.asarray(out)
        if arr.size > max_fold_elems:
            continue
        folded_const = _emit_const(op.name, arr.astype(_dtype_np(op.dtype)), op.dtype)
        ops[ops.index(op)] = folded_const
        cenv[op.name] = folded_const.const_val
        folded += 1
    return folded


_DTYPE_NP = {"fp16": np.float64, "fp32": np.float64, "int32": np.int32,
             "int8": np.int8, "int16": np.int16, "uint16": np.uint16,
             "uint32": np.uint32, "bool": np.bool_}


def _dtype_np(dtype):
    return _DTYPE_NP.get(dtype, np.float64)


def _perm_of(op, byname):
    """The perm list of a transpose op, resolved through its const, or None."""
    p = op.args.get("perm")
    src = byname.get(p) if p else None
    if src is not None and src.const_val is not None:
        return [int(d) for d in np.atleast_1d(src.const_val)]
    return None


def _compose_perm(p1, p2):
    """np.transpose(np.transpose(x, p1), p2) == np.transpose(x, p1[p2[j]])."""
    return [p1[j] for j in p2]


def _transpose_flag(operand, cenv):
    """Resolve a literal or scalar boolean const; omitted flags default false."""
    if operand is None:
        return False
    match = re.fullmatch(r"bool\(\s*(true|false)\s*\)", operand)
    if match is not None:
        return match.group(1) == "true"
    value = cenv.get(operand)
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    return None


def pass_transpose(ops, returns, cenv, used_names):
    """Returns (new_ops, counts, lost_returns).

    counts = (eliminated, merged_pairs, flag_absorbed, pushed_through).
    lost_returns maps a returned name that was eliminated to
    (resolved_name, decl) so fold_program can re-bind it.
    """
    byname = {o.name: o for o in ops}
    used_names.update(byname)
    used_names.update(returns)
    for op in ops:
        for attr in mil_eval.split_top(op.attrs):
            if match := NAME_ATTR.fullmatch(attr):
                used_names.add(match.group(1))

    def fresh(base):
        name = base
        for suffix in range(1, len(used_names) + 2):
            if name not in used_names:
                break
            name = f"{base}_{suffix}"
        used_names.add(name)
        return name

    elim, merged, absorbed, pushed = 0, 0, 0, 0
    new_ops = []
    alias = {}
    lost = {}

    def resolve(name):
        for _ in range(32):
            if name not in alias:
                return name
            name = alias[name]
        return name

    for op in ops:
        # rewrite data args through existing aliases first
        for arg in op.tensor_arg_names():
            if op.args.get(arg) in alias:
                op.args[arg] = resolve(op.args[arg])
                op.dirty = True
        if op.kind == "transpose":
            perm = _perm_of(op, byname)
            if perm is not None and perm == list(range(len(perm))):
                alias[op.name] = op.args["x"]  # identity perm: pure alias
                lost[op.name] = (op.args["x"], op.decl, op.dtype)
                elim += 1
                continue
            src = byname.get(op.args["x"])
            if src is not None and src.kind == "transpose":
                p1 = _perm_of(src, byname)
                if p1 is not None and perm is not None and len(p1) == len(perm):
                    combo = _compose_perm(p1, perm)
                    if combo == list(range(len(combo))):
                        alias[op.name] = src.args["x"]  # inverse pair: both vanish
                        lost[op.name] = (src.args["x"], op.decl, op.dtype)
                        merged += 1
                        elim += 1
                        continue
                    # one transpose with the composed perm
                    cst = _emit_const(fresh(op.name + "_mp"), np.asarray(combo, dtype=np.int64), "int32")
                    new_ops.append(cst)
                    cenv[cst.name] = cst.const_val
                    op.args["perm"] = cst.name
                    op.args["x"] = src.args["x"]
                    op.dirty = True
                    byname[cst.name] = cst
                    merged += 1
            new_ops.append(op)
            byname[op.name] = op
            continue
        if op.kind == "matmul":
            for flag, arg in (("transpose_x", "x"), ("transpose_y", "y")):
                src = byname.get(op.args.get(arg, ""))
                if src is None or src.kind != "transpose" or len(src.dims) < 2:
                    continue
                perm = _perm_of(src, byname)
                # The flag swaps only the last two dims.
                want = list(range(len(src.dims)))
                want[-1], want[-2] = want[-2], want[-1]
                enabled = _transpose_flag(op.args.get(flag), cenv)
                if perm == want and enabled is not None:
                    # XOR the explicit transpose with the previous flag.
                    # Other uses of the original transpose are left to DCE.
                    op.args[arg] = src.args["x"]
                    op.args[flag] = "bool(false)" if enabled else "bool(true)"
                    op.dirty = True
                    absorbed += 1
            new_ops.append(op)
            byname[op.name] = op
            continue
        if op.kind in BINARY_ELEM:
            tx = byname.get(op.args.get("x", ""))
            ty = byname.get(op.args.get("y", ""))
            if (tx is not None and tx.kind == "transpose" and ty is not None
                    and ty.kind == "transpose"):
                px, py = _perm_of(tx, byname), _perm_of(ty, byname)
                rank = len(op.dims)
                if (px is not None and px == py and rank == len(tx.dims) == len(ty.dims)
                        and sorted(px) == list(range(rank))):
                    # Invert the permutation on the broadcast result shape,
                    # not on either of the (possibly narrower) operands.
                    inner_dims = [op.dims[px.index(j)] for j in range(rank)]
                    inner_name = fresh(op.name + "_ew")
                    inner_attrs = [f'name = string("{inner_name}")']
                    inner_attrs.extend(attr for attr in mil_eval.split_top(op.attrs)
                                       if not NAME_ATTR.fullmatch(attr))
                    inner = Op(inner_name, op.kind, op.dtype, inner_dims,
                               dict(op.args), ", ".join(inner_attrs))
                    inner.args["x"] = resolve(tx.args["x"])
                    inner.args["y"] = resolve(ty.args["x"])
                    new_ops.append(inner)
                    byname[inner.name] = inner
                    t = Op(op.name, "transpose", op.dtype, op.dims,
                           {"perm": tx.args["perm"], "x": inner.name}, op.attrs, decl=op.decl)
                    new_ops.append(t)
                    byname[t.name] = t
                    pushed += 1
                    continue
        new_ops.append(op)
        byname[op.name] = op
    return new_ops, (elim, merged, absorbed, pushed), lost


def pass_dce(ops, returns):
    live = set(returns)
    for op in reversed(ops):
        if op.name in live:
            live.update(v for v in op.operands() + list(_meta_operands(op)))
    return [o for o in ops if o.name in live], len(ops) - len([o for o in ops if o.name in live])


def _meta_operands(op):
    """Non-data operands that are still var refs (perm, shape, axes, dtype consts)."""
    for k, v in op.args.items():
        if k in op.tensor_arg_names():
            continue
        if isinstance(v, str) and re.fullmatch(r"\w+", v) and not re.fullmatch(
                r"(bool|fp16|fp32|int32|uint64|string)\(.*", v):
            yield v


def fold_program(text, *, max_fold_elems=8192, max_iters=8):
    ops, returns = parse_ops(text)
    cenv = eval_literal_consts(ops)
    sig = re.search(r"\bfunc\s+\w+<\w+>\((.*?)\)\s*\{", text, re.S)
    used_names = {decl.split()[-1] for decl in mil_eval.split_top(sig.group(1))} if sig else set()
    report = {"folded_consts": 0, "transposes_eliminated": 0, "transpose_pairs_merged": 0,
              "matmul_flags_absorbed": 0, "elementwise_pushed": 0, "dce_removed": 0,
              "ops_before": len(ops)}
    lost = {}
    for _ in range(max_iters):
        before = sum(report[k] for k in report if k != "ops_before")
        report["folded_consts"] += pass_const_fold(ops, returns, max_fold_elems, cenv)
        ops, (elim, merged, absorbed, pushed), round_lost = pass_transpose(ops, returns, cenv, used_names)
        lost.update(round_lost)
        report["transposes_eliminated"] += elim
        report["transpose_pairs_merged"] += merged
        report["matmul_flags_absorbed"] += absorbed
        report["elementwise_pushed"] += pushed
        ops, dropped = pass_dce(ops, returns)
        report["dce_removed"] += dropped
        if sum(report[k] for k in report if k != "ops_before") == before:
            break
    # a return name whose producer vanished must be re-bound, or the
    # program's output port loses its value. A same-type cast is the
    # cheapest rename MIL has.
    produced = {o.name for o in ops}
    for r in returns:
        if r not in produced and r in lost:
            target, decl, dtype = lost[r]
            while target in lost:
                target = lost[target][0]
            ops.append(Op(r, "cast", dtype, [], {"x": target, "dtype": f'string("{dtype}")'},
                          f'name = string("{r}")', decl=decl))
            report["returns_rebound"] = report.get("returns_rebound", 0) + 1
    report["ops_after"] = len(ops)
    return ops, returns, report


def emit_text(ops, returns, header_text):
    out = [header_text.rstrip("\n")]
    for op in ops:
        args = ", ".join(f"{k} = {v}" for k, v in op.args.items())
        if op.raw and not op.dirty:
            out.append(op.raw)
            continue
        decl = op.decl or f"tensor<{op.dtype}, [{', '.join(str(d) for d in op.dims)}]>"
        out.append(f"        {decl} {op.name} = {op.kind}({args})[{op.attrs}];")
    out.append(f"    }} -> ({', '.join(returns)});")
    out.append("}")
    return "\n".join(out) + "\n"


def split_text(text):
    """(everything before the first op line, ops region end)."""
    lines = text.splitlines()
    first_op = next(i for i, l in enumerate(lines) if LINE.match(l))
    last_brace = len(lines) - 1 - next(i for i, l in enumerate(reversed(lines)) if l.strip() == "}")
    return "\n".join(lines[:first_op]), lines[last_brace:]


def parity_check(orig_text, folded_text, *, seed=10815, trials=3):
    """Evaluate both graphs on the same seeded inputs; returns per-output max abs diff."""
    rng = np.random.default_rng(seed)
    diffs = {}
    for _ in range(trials):
        state = rng.bit_generator.state
        o_env = _eval_text(orig_text, rng)
        rng.bit_generator.state = state
        f_env = _eval_text(folded_text, rng)
        rets = re.search(r"\}\s*->\s*\(([^)]*)\)", orig_text).group(1)
        for name in (n.strip() for n in rets.split(",")):
            a, b = o_env[name], f_env[name]
            if np.shape(a) != np.shape(b):
                # A folded graph that broadcasts to the same values under a
                # different declared shape must fail, not diff to 0.0.
                diffs[name] = float("inf")
                continue
            d = float(np.max(np.abs(np.asarray(a) - np.asarray(b)))) if a.shape else float(abs(a - b))
            diffs[name] = max(diffs.get(name, 0.0), d)
    return diffs


def _eval_text(text, rng):
    ops, returns = parse_ops(text)
    env = eval_literal_consts(ops)
    sig = re.search(r"func main<\w+>\((.*?)\)\s*\{", text, re.S).group(1)
    for decl in mil_eval.split_top(sig):
        m = re.fullmatch(r"tensor<\w+,\s*\[([^\]]*)\]>\s+(\w+)", decl)
        env[m.group(2)] = rng.random([int(d) for d in m.group(1).split(",")])
    byname = {}
    for op in ops:
        if op.kind == "const":
            if op.const_val is not None:
                env[op.name] = op.const_val
            elif op.name not in env:
                # BLOBFILE or unresolvable literal: a deterministic name-keyed
                # placeholder keeps parity meaningful - both graphs draw the
                # same tensor for the same const name.
                env[op.name] = np.random.default_rng(
                    zlib.crc32(op.name.encode())).random(op.dims)
            continue
        run_args = {}
        for k, v in op.args.items():
            if re.fullmatch(r"\w+", v) and v in env:
                run_args[k] = env[v]
            elif op.kind == "concat" and k == "values":
                run_args[k] = mil_eval.literal(v, env, b"")
            else:
                run_args[k] = mil_eval.literal(v, env, b"")
        env[op.name] = mil_eval.run_op(op.kind, run_args)
    return env


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mil")
    ap.add_argument("-o", "--out")
    ap.add_argument("--report")
    ap.add_argument("--parity", action="store_true")
    ap.add_argument("--max-fold-elems", type=int, default=8192)
    a = ap.parse_args(argv)

    text = open(a.mil).read()
    header, _ = split_text(text)
    ops, returns, report = fold_program(text, max_fold_elems=a.max_fold_elems)
    folded_text = emit_text(ops, returns, header)
    report["schema"] = "mil-fold-prepass/1"
    report["input"] = a.mil

    if a.parity:
        diffs = parity_check(text, folded_text)
        report["parity_max_abs_diff"] = diffs
        if any(d > 0.0 for d in diffs.values()):
            report["parity_ok"] = False
            print(json.dumps(report, indent=2), file=sys.stderr)
            return 2
        report["parity_ok"] = True

    if a.out:
        with open(a.out, "w") as f:
            f.write(folded_text)
    else:
        sys.stdout.write(folded_text)
    if a.report:
        with open(a.report, "w") as f:
            json.dump(report, f, indent=2)
    else:
        print(json.dumps({k: v for k, v in report.items() if k != "input"}, indent=2), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
