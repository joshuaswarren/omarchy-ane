#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""MIL routing, crop/pad, constant-fold and transpose pre-pass for HWX compilation.

Reads a MIL program, rewrites the op list, and writes a MIL program with the
same signature and returns. Identity views, static routing and constant-pad
cropping run before constant-fold, transpose and dead-code passes iterate to
a fixpoint.

  views        bypass same-type float casts and static same-shape reshapes
               so a following matmul can absorb an exposed transpose.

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
from collections import Counter
from dataclasses import dataclass, field, replace
from math import prod

import numpy as np

import mil_eval

LINE = re.compile(
    r"^(\s*)(tensor<(\w+),\s*\[([^\]]*)\]>|(\w+))\s+(\w+)\s*=\s*(\w+)\((.*)\)\[(.*)\];\s*$")
NAME_ATTR = re.compile(r'name\s*=\s*string\("([^"]*)"\)')
_VAL_ATTR = re.compile(r"\bval\s*=\s*(.*)$")
_IDENT_RE = re.compile(r"\w+")
_RETURNS_RE = re.compile(r"\}\s*->\s*\(([^)]*)\)")
_FUNC_SIG_RE = re.compile(r"\bfunc\s+\w+<\w+>\((.*?)\)\s*\{", re.S)
_TRANSPOSE_BOOL_RE = re.compile(r"bool\(\s*(true|false)\s*\)")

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
BINARY_ELEM = frozenset(("add", "sub", "mul", "real_div", "maximum", "minimum", "pow"))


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


def parse_ops(text):
    """(header_lines, ops, footer_lines) - everything not an op line is kept verbatim."""
    ops = []
    line_match = LINE.match
    split_top = mil_eval.split_top
    for line in text.splitlines():
        if "=" not in line:
            continue
        m = line_match(line)
        if not m:
            continue
        _indent, decl, dtype, dims, scalar, name, kind, args, attrs = m.groups()
        dtype = dtype or scalar
        args_s = args.strip()
        if not args_s:
            argmap = {}
        elif "(" not in args_s and "[" not in args_s and '"' not in args_s:
            argmap = {}
            for part in args_s.split(","):
                if part:
                    k, v = part.split("=", 1)
                    argmap[k.strip()] = v.strip()
        else:
            argmap = {}
            for part in split_top(args_s):
                k, v = part.split("=", 1)
                argmap[k.strip()] = v.strip()
        dim_list = [int(d) for d in dims.split(",") if d.strip()] if dims else []
        ops.append(Op(name, kind, dtype, dim_list, argmap, attrs.strip(), decl=decl, raw=line))
    returns = _RETURNS_RE.search(text).group(1)
    return ops, [n.strip() for n in returns.split(",")]


def eval_literal_consts(ops):
    """Fill Op.const_val for const ops with inline (non-BLOBFILE) values."""
    env = {}
    val_search = _VAL_ATTR.search
    literal = mil_eval.literal
    for op in ops:
        if op.kind != "const":
            continue
        m = val_search(op.attrs)
        if m is None:
            continue
        raw_val = m.group(1)
        if raw_val.startswith("BLOBFILE"):
            continue
        try:
            v = literal(raw_val, env, b"")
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
        items = ", ".join("true" if x else "false" for x in flat.tolist())
    elif dtype.startswith(("int", "uint")):
        items = ", ".join(map(str, flat.tolist()))
    else:
        items = ", ".join(map(repr, flat.astype(np.float64, copy=False).tolist()))
    return f"tensor<{dtype}, [{', '.join(str(d) for d in arr.shape)}]>([{items}])"


def _emit_const(name, arr, dtype):
    return Op(name, "const", dtype, list(arr.shape), {},
              f'name = string("{name}"), val = {_tensor_literal(arr, dtype)}',
              decl=f"tensor<{dtype}, [{', '.join(str(d) for d in arr.shape)}]>",
              const_val=np.asarray(arr))


def _fold_inputs(op, byname, max_fold_elems):
    if op.kind == "const" or op.const_val is not None:
        return None
    inputs = {}
    for arg in op.tensor_arg_names():
        if arg not in op.args:
            continue
        src = byname.get(op.args[arg])
        if src is None or src.const_val is None:
            return None
        inputs[arg] = src.const_val
    # Avoid materializing oversized broadcasts; unknown shapes still get the runtime check.
    if prod(op.dims) > max_fold_elems and min(op.dims, default=0) >= 0:
        return None
    return inputs


def pass_const_fold(ops, returns, max_fold_elems, cenv):
    if not cenv:
        return 0
    folded = 0
    byname = {o.name: o for o in ops}
    literal = mil_eval.literal
    run_op = mil_eval.run_op
    for idx, op in enumerate(ops):
        run_args = _fold_inputs(op, byname, max_fold_elems)
        if not run_args:
            continue
        try:
            for k, v in op.args.items():
                if k not in run_args:
                    run_args[k] = literal(v, cenv, b"")
        except (ValueError, KeyError):
            continue
        try:
            out = run_op(op.kind, run_args)
        except (ValueError, KeyError, TypeError):
            continue
        arr = np.asarray(out)
        if arr.size > max_fold_elems:
            continue
        folded_const = _emit_const(op.name, arr.astype(_dtype_np(op.dtype)), op.dtype)
        ops[idx] = folded_const
        byname[op.name] = folded_const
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
    match = _TRANSPOSE_BOOL_RE.fullmatch(operand)
    if match is not None:
        return match.group(1) == "true"
    value = cenv.get(operand)
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    return None


def _static_index(token, cenv, shape):
    if token in cenv:
        value = cenv[token]
    else:
        try:
            value = mil_eval.literal(token, cenv, b"")
        except (KeyError, ValueError):
            return None
    if isinstance(value, np.ndarray) and value.shape == shape and value.dtype.kind in "iu":
        return value.tolist()
    return value if not shape and type(value) is int else None


def _slice_window(op, source_shape, cenv):
    """Canonical positive begin and explicit size for a fully static window."""
    rank = len(source_shape)
    begin = _static_index(op.args["begin"], cenv, (rank,))
    size = _static_index(op.args["size"], cenv, (rank,))
    if begin is None or size is None:
        return None
    for i, extent in enumerate(source_shape):
        if begin[i] < 0:
            begin[i] += extent
        if size[i] == -1:
            size[i] = extent - begin[i]
        if not (0 <= begin[i] < extent and 0 < size[i] <= extent - begin[i]):
            return None
    return (begin, size) if size == op.dims else None


def _concat_layout(op, shapes, cenv):
    rank = len(op.dims)
    axis = _static_index(op.args.get("axis", ""), cenv, ())
    if axis is None or not -rank <= axis < rank:
        return None
    if _transpose_flag(op.args.get("interleave"), cenv) is not False:
        return None
    axis %= rank
    token = op.args["values"]
    if not token.startswith("(") or not token.endswith(")"):
        return None
    # This rewrite only accepts SSA operands, not inline literals.
    lanes = [name.strip() for name in token[1:-1].split(",")]
    if len(lanes) < 2:
        return None
    width = 0
    for name in lanes:
        if name not in shapes:
            return None
        dtype, dims = shapes[name]
        if (dtype != op.dtype or len(dims) != rank or dims[axis] <= 0
                or any(d != want for i, (d, want) in enumerate(zip(dims, op.dims)) if i != axis)):
            return None
        width += dims[axis]
    return (axis, lanes) if width == op.dims[axis] else None


def _tensor_shapes(ops, signature):
    shapes = {o.name: (o.dtype, o.dims) for o in ops}
    for decl in signature:
        match = re.fullmatch(r"tensor<(\w+),\s*\[([\d,\s]+)\]>\s+(\w+)", decl)
        if match:
            dtype, dims, name = match.groups()
            shapes[name] = dtype, [int(d) for d in dims.split(",")]
    return shapes


def _identity_view(op, shapes, cenv):
    if not op.dims or min(op.dims) <= 0:
        return False
    if shapes.get(op.args.get("x")) != (op.dtype, op.dims):
        return False
    if op.kind == "reshape":
        return _static_index(op.args.get("shape", ""), cenv, (len(op.dims),)) == op.dims
    token = op.args.get("dtype")
    dtype = cenv.get(token)
    return op.dtype in ("fp16", "fp32") and (
        token == f'string("{op.dtype}")' or isinstance(dtype, str) and dtype == op.dtype)


def _forward_args(op, aliases):
    bypassed = 0
    for arg, value in op.args.items():
        if value in aliases:
            op.args[arg] = aliases[value]
            op.dirty = True
            bypassed += 1
    return bypassed


def pass_identity_views(ops, cenv, signature):
    """Forward direct SSA uses. DCE retains views needed by returns or tuple operands."""
    if not any(o.kind in ("cast", "reshape") for o in ops):
        return 0
    shapes = _tensor_shapes(ops, signature)
    aliases = {}
    bypassed = 0
    for op in ops:
        if aliases:
            bypassed += _forward_args(op, aliases)
        if op.kind in ("cast", "reshape") and _identity_view(op, shapes, cenv):
            aliases[op.name] = op.args["x"]
    return bypassed


def pass_slice_concat(ops, cenv, signature, used_names):
    """Route static slices around concat, and join adjacent windows without concat.

    Forward whole windows to direct consumers. DCE retains the named slice
    when an output port or tuple still needs it.
    """
    if not any(o.kind == "concat" for o in ops):
        return ops, 0, 0
    shapes = _tensor_shapes(ops, signature)
    byname = {}
    layouts = {}
    out = []
    vectors = {}
    reserved = None

    def index_operand(op, key, value):
        nonlocal reserved
        raw = op.args.get(key)
        if raw in cenv and _static_index(raw, cenv, (len(value),)) == value:
            return raw
        frozen = tuple(value)
        if frozen not in vectors:
            if reserved is None:
                reserved = used_names | shapes.keys()
                reserved.update(m.group(1) for o in ops if (m := NAME_ATTR.search(o.attrs)))
            base = name = f"{op.name}_route_{key}"
            for suffix in range(1, len(reserved) + 2):
                if name not in reserved:
                    break
                name = f"{base}_{suffix}"
            reserved.add(name)
            cst = _emit_const(name, np.asarray(value, dtype=np.int64), "int32")
            out.append(cst)
            cenv[name] = cst.const_val
            vectors[frozen] = name
        return vectors[frozen]

    whole = {}

    def make_slice(op, source, begin, size):
        # A validated in-bounds window with the full source shape starts at zero.
        if shapes[source] == (op.dtype, size):
            whole[op.name] = whole.get(source, source)
        args = {"begin": index_operand(op, "begin", begin),
                "size": index_operand(op, "size", size), "x": source}
        return replace(op, kind="slice_by_size", args=args, dirty=True)

    sliced, joined = 0, 0
    for op in ops:
        if whole:
            for key, value in op.args.items():
                if value in whole:
                    op.args[key] = whole[value]
                    op.dirty = True
        if op.kind == "slice_by_size" and op.args["x"] in layouts:
            source = op.args["x"]
            axis, lanes = layouts[source]
            window = _slice_window(op, shapes[source][1], cenv)
            if window is not None:
                begin, size = window
                offset = 0
                for lane in lanes:
                    end = offset + shapes[lane][1][axis]
                    if offset <= begin[axis] and begin[axis] + size[axis] <= end:
                        begin[axis] -= offset
                        op = make_slice(op, lane, begin, size)
                        sliced += 1
                        break
                    offset = end
        elif op.kind == "concat":
            layout = _concat_layout(op, shapes, cenv)
            if layout is not None:
                axis, lanes = layout
                parts = [byname.get(lane) for lane in lanes]
                source = parts[0].args["x"] if parts[0] and parts[0].kind == "slice_by_size" else None
                if (source in shapes and shapes[source][0] == op.dtype
                        and all(p and p.kind == "slice_by_size" and p.args["x"] == source for p in parts)):
                    windows = [_slice_window(p, shapes[source][1], cenv) for p in parts]
                    if all(windows):
                        begin, size = windows[0]
                        end = begin[axis] + size[axis]
                        for b, s in windows[1:]:
                            if (b[axis] != end
                                    or b[:axis] + b[axis + 1:] != begin[:axis] + begin[axis + 1:]
                                    or s[:axis] + s[axis + 1:] != size[:axis] + size[axis + 1:]):
                                break
                            end += s[axis]
                        else:
                            size[axis] = end - begin[axis]
                            # The common source can itself be a routed slice.
                            # Compose the coordinate offsets before DCE.
                            parent = byname.get(source)
                            if parent is not None and parent.kind == "slice_by_size":
                                orig = parent.args["x"]
                                if orig in shapes and shapes[orig][0] == op.dtype:
                                    window = _slice_window(parent, shapes[orig][1], cenv)
                                    if window is not None:
                                        begin = [a + b for a, b in zip(begin, window[0])]
                                        source = orig
                            op = make_slice(op, source, begin, size)
                            joined += 1
                if op.kind == "concat":
                    layouts[op.name] = layout
        out.append(op)
        byname[op.name] = op
    return out, sliced, joined


def _constant_pad_pairs(op, source_shape, cenv):
    """Resolve constant-mode widths on the trailing axes, as MIL defines them."""
    if set(op.args) != {"x", "pad", "mode", "constant_val"}:
        return None
    try:
        mode = mil_eval.literal(op.args["mode"], cenv, b"")
        v = mil_eval.literal(op.args["pad"], cenv, b"")
    except (KeyError, ValueError):
        return None
    rank = len(source_shape)
    if (not isinstance(mode, str) or mode != "constant"
            or not isinstance(v, np.ndarray) or v.ndim != 1 or v.dtype.kind not in "iu"
            or not 0 < v.size <= 2 * rank or v.size % 2 or np.any(v < 0)):
        return None
    pairs = [(0, 0)] * (rank - v.size // 2) + [tuple(p) for p in v.reshape(-1, 2).tolist()]
    if op.dims != [d + lo + hi for d, (lo, hi) in zip(source_shape, pairs)]:
        return None
    return pairs


def pass_crop_pad(ops, returns, cenv, signature):
    """Move a static crop through a private constant pad before materializing it."""
    pads = {o.name: o for o in ops if o.kind == "pad"}
    if not pads or not any(o.kind == "slice_by_size" for o in ops):
        return ops, 0, 0, 0

    uses = Counter(returns)
    for op in ops:
        for token in op.args.values():
            refs = re.findall(r"\w+", token) if token.startswith(("(", "[")) else (token,)
            uses.update(ref for ref in refs if ref in pads)

    shapes = _tensor_shapes(ops, signature)
    used = set(shapes) | set(returns)
    used.update(m.group(1) for o in ops if (m := NAME_ATTR.search(o.attrs)))
    vectors = {}
    out = []

    def fresh(stem):
        name = stem
        for ordinal in range(1, len(used) + 2):
            if name not in used:
                break
            name = f"{stem}_{ordinal}"
        used.add(name)
        return name

    def operand(stem, values):
        key = tuple(values)
        if key not in vectors:
            name = fresh(stem)
            op = _emit_const(name, np.asarray(values, dtype=np.int32), "int32")
            out.append(op)
            cenv[name] = op.const_val
            vectors[key] = name
        return vectors[key]

    removed = trimmed = elements = 0
    for op in ops:
        source = op.args.get("x")
        pad = pads.get(source) if op.kind == "slice_by_size" else None
        if pad is None or uses[source] != 1 or set(op.args) != {"x", "begin", "size"}:
            out.append(op)
            continue
        orig = pad.args.get("x")
        dtype, dims = shapes.get(orig, (None, []))
        pairs = _constant_pad_pairs(pad, dims, cenv)
        window = _slice_window(op, pad.dims, cenv) if pairs is not None and op.dtype == pad.dtype == dtype else None
        if window is None:
            out.append(op)
            continue

        begin, size = window
        lo = [max(b, left) for b, (left, _) in zip(begin, pairs)]
        hi = [min(b + n, left + d) for b, n, d, (left, _) in zip(begin, size, dims, pairs)]
        start = [a - left for a, (left, _) in zip(lo, pairs)]
        inner = [b - a for a, b in zip(lo, hi)]
        halo = [width for a, b, beg, n in zip(lo, hi, begin, size) for width in (a - beg, beg + n - b)]
        has_halo = any(halo)
        if (min(inner) <= 0 or max(start + inner + halo) >= 1 << 31
                or (has_halo and prod(size) >= prod(pad.dims))):
            out.append(op)
            continue  # no interior to reuse, or no reduction

        slice_args = None
        if not has_halo or inner != dims:
            slice_args = {"x": orig, "begin": operand(f"{op.name}_crop_begin", start),
                          "size": operand(f"{op.name}_crop_size", inner)}
        if not has_halo:
            out.append(replace(op, args=slice_args, dirty=True))
            removed += 1
            elements += prod(pad.dims)
            continue

        # Keep only the halo intersecting the requested result. If the crop
        # covers all of x we can repad x directly without adding a slice.
        if inner != dims:
            tmp = fresh(f"{op.name}_interior")
            out.append(Op(tmp, "slice_by_size", op.dtype, inner, slice_args,
                          f'name = string("{tmp}")', dirty=True))
            orig = tmp
        args = {**pad.args, "x": orig, "pad": operand(f"{op.name}_crop_pad", halo)}
        out.append(replace(op, kind="pad", args=args, dirty=True))
        trimmed += 1
        elements += prod(pad.dims) - prod(size)
    return out, removed, trimmed, elements


def _reserve_names(ops, used_names):
    name_search = NAME_ATTR.search
    for op in ops:
        used_names.add(op.name)
        if m := name_search(op.attrs):
            used_names.add(m.group(1))


def pass_transpose(ops, returns, cenv, used_names, *, _names_seeded=False):
    """Returns (new_ops, (eliminated, merged_pairs, flag_absorbed, pushed_through), returns_rebound)."""
    if not any(o.kind == "transpose" for o in ops):
        return ops, (0, 0, 0, 0), 0
    byname = {o.name: o for o in ops}
    if not _names_seeded:
        used_names.update(returns)
        _reserve_names(ops, used_names)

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
    perm_cache = {}
    id_perms = {}
    lasttwo_perms = {}
    pinned = set(returns)
    for op in ops:
        for value in op.args.values():
            if value.startswith(("(", "[")):
                pinned.update(_IDENT_RE.findall(value))

    def bind_alias(op, target):
        alias[op.name] = target
        # Keep the source live before DCE for uses that _forward_args cannot rewrite.
        if op.name in pinned:
            new_ops.append(Op(op.name, "cast", op.dtype, op.dims,
                              {"x": target, "dtype": f'string("{op.dtype}")'}, op.attrs, decl=op.decl))

    def get_perm(op):
        p = op.args.get("perm")
        if not p:
            return None
        if p in perm_cache:
            return perm_cache[p]
        src = byname.get(p)
        if src is not None and src.const_val is not None:
            val = [int(d) for d in np.atleast_1d(src.const_val).tolist()]
        else:
            val = None
        perm_cache[p] = val
        return val

    for op in ops:
        # SSA order ensures each alias already points at its final source.
        if alias:
            _forward_args(op, alias)
        kind = op.kind
        if kind == "transpose":
            perm = get_perm(op)
            if perm is not None:
                plen = len(perm)
                idp = id_perms.get(plen)
                if idp is None:
                    idp = list(range(plen))
                    id_perms[plen] = idp
                if perm == idp:
                    bind_alias(op, op.args["x"])
                    elim += 1
                    continue
            src = byname.get(op.args["x"])
            if src is not None and src.kind == "transpose":
                p1 = get_perm(src)
                if p1 is not None and perm is not None and len(p1) == len(perm):
                    combo = [p1[j] for j in perm]
                    clen = len(combo)
                    idp = id_perms.get(clen)
                    if idp is None:
                        idp = list(range(clen))
                        id_perms[clen] = idp
                    if combo == idp:
                        bind_alias(op, src.args["x"])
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
                    perm_cache[cst.name] = combo
                    merged += 1
            new_ops.append(op)
            byname[op.name] = op
            continue
        if kind == "matmul":
            for flag, arg in (("transpose_x", "x"), ("transpose_y", "y")):
                src = byname.get(op.args.get(arg, ""))
                if src is None or src.kind != "transpose" or len(src.dims) < 2:
                    continue
                perm = get_perm(src)
                # The flag swaps only the last two dims.
                rank = len(src.dims)
                want = lasttwo_perms.get(rank)
                if want is None:
                    want = list(range(rank))
                    want[-1], want[-2] = want[-2], want[-1]
                    lasttwo_perms[rank] = want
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
        if kind in BINARY_ELEM:
            tx = byname.get(op.args.get("x", ""))
            ty = byname.get(op.args.get("y", ""))
            if (tx is not None and tx.kind == "transpose" and ty is not None
                    and ty.kind == "transpose"):
                px, py = get_perm(tx), get_perm(ty)
                rank = len(op.dims)
                idp = id_perms.get(rank)
                if idp is None:
                    idp = list(range(rank))
                    id_perms[rank] = idp
                if (px is not None and px == py and rank == len(tx.dims) == len(ty.dims)
                        and sorted(px) == idp):
                    # Invert the permutation on the broadcast result shape,
                    # not on either of the (possibly narrower) operands.
                    inner_dims = [op.dims[px.index(j)] for j in range(rank)]
                    inner_name = fresh(op.name + "_ew")
                    inner_attrs = [f'name = string("{inner_name}")']
                    inner_attrs.extend(attr for attr in mil_eval.split_top(op.attrs)
                                       if not NAME_ATTR.fullmatch(attr))
                    inner = Op(inner_name, kind, op.dtype, inner_dims,
                               dict(op.args), ", ".join(inner_attrs))
                    inner.args["x"] = tx.args["x"]
                    inner.args["y"] = ty.args["x"]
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
    return new_ops, (elim, merged, absorbed, pushed), len(alias.keys() & set(returns))


def pass_dce(ops, returns):
    live = set(returns)
    live_add = live.add
    live_update = live.update
    ident_findall = _IDENT_RE.findall
    kept = []
    kept_append = kept.append
    for op in reversed(ops):
        if op.name not in live:
            continue
        kept_append(op)
        for value in op.args.values():
            if value and value[0] in ("(", "["):
                # Tuple/list operands also carry SSA uses, including names
                # starting with dtype prefixes (e.g. fp16_tile).
                live_update(ident_findall(value))
            else:
                live_add(value)
    kept.reverse()
    return kept, len(ops) - len(kept)


def _fold_static_routes(ops, returns, cenv, signature, used_names, report):
    bypassed = pass_identity_views(ops, cenv, signature)
    if bypassed:
        report["identity_view_uses_bypassed"] = bypassed
    ops, sliced, joined = pass_slice_concat(ops, cenv, signature, used_names)
    report.update(slices_routed=sliced, adjacent_slices_joined=joined)
    if bypassed or sliced or joined:
        ops, report["dce_removed"] = pass_dce(ops, returns)
    ops, removed, trimmed, elements = pass_crop_pad(ops, returns, cenv, signature)
    report.update(pads_bypassed=removed, pads_trimmed=trimmed, pad_elements_elided=elements)
    if removed or trimmed:
        # Do not evaluate the dead pad in constant-fold's next pass.
        ops, dropped = pass_dce(ops, returns)
        report["dce_removed"] += dropped
    return ops


def fold_program(text, *, max_fold_elems=8192, max_iters=8):
    ops, returns = parse_ops(text)
    cenv = eval_literal_consts(ops)
    sig = _FUNC_SIG_RE.search(text)
    signature = mil_eval.split_top(sig.group(1)) if sig else []
    used_names = {decl.split()[-1] for decl in signature} | set(returns)
    report = {"folded_consts": 0, "transposes_eliminated": 0, "transpose_pairs_merged": 0,
              "matmul_flags_absorbed": 0, "elementwise_pushed": 0, "dce_removed": 0,
              "ops_before": len(ops)}
    if max_iters > 0:
        ops = _fold_static_routes(ops, returns, cenv, signature, used_names, report)
    _reserve_names(ops, used_names)
    for it in range(max_iters):
        folded = pass_const_fold(ops, returns, max_fold_elems, cenv)
        ops, (elim, merged, absorbed, pushed), rebound = pass_transpose(
            ops, returns, cenv, used_names, _names_seeded=True)
        if rebound:
            report["returns_rebound"] = report.get("returns_rebound", 0) + rebound
        report["folded_consts"] += folded
        report["transposes_eliminated"] += elim
        report["transpose_pairs_merged"] += merged
        report["matmul_flags_absorbed"] += absorbed
        report["elementwise_pushed"] += pushed
        changed = folded + elim + merged + absorbed + pushed
        if it > 0 and changed == 0:
            break
        ops, dropped = pass_dce(ops, returns)
        report["dce_removed"] += dropped
        if changed + dropped == 0:
            break
    report["ops_after"] = len(ops)
    return ops, returns, report


def emit_text(ops, returns, header_text):
    out = [header_text.rstrip("\n")]
    append = out.append
    for op in ops:
        if op.raw and not op.dirty:
            append(op.raw)
            continue
        args = ", ".join(f"{k} = {v}" for k, v in op.args.items())
        decl = op.decl or f"tensor<{op.dtype}, [{', '.join(str(d) for d in op.dims)}]>"
        append(f"        {decl} {op.name} = {op.kind}({args})[{op.attrs}];")
    append(f"    }} -> ({', '.join(returns)});")
    append("}")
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
