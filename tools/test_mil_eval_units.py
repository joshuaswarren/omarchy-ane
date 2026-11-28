#!/usr/bin/env python3
"""Self-test for tools/mil_eval.py — the fp64 MIL reference evaluator.

Covers split_top's bracket-aware split, every literal form (bool,
int, fp hex/decimal, string, tuple, inline tensor, BLOBFILE tensor
with its +64 header skip), every run_op op, and a parse_mil+run_mil
round-trip over a synthetic prog dir (model.mil + weights.bin),
including the post() rounding hook and const_args set.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mil_eval", REPO / "tools/mil_eval.py")
me = importlib.util.module_from_spec(spec)
spec.loader.exec_module(me)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def raises(name, fn, frag=""):
        try:
            fn()
            fails.append(f"{name}: no exception")
        except Exception as e:
            if frag and frag not in str(e):
                fails.append(f"{name}: {e!r} lacks {frag!r}")

    # split_top: depth-aware commas only
    check("split plain", me.split_top("a, b ,c") == ["a", "b", "c"])
    check("split nested", me.split_top("a(b,c), d") == ["a(b,c)", "d"])
    check("split angle", me.split_top("tensor<fp32, [2]> x, y") ==
          ["tensor<fp32, [2]> x", "y"])
    check("split empty", me.split_top("") == [])

    # literal scalars
    check("bool", me.literal("bool(true)", {}, None) is True)
    check("bool false", me.literal("bool(false)", {}, None) is False)
    check("int32", me.literal("int32(-7)", {}, None) == -7)
    check("uint64", me.literal("uint64(9)", {}, None) == 9)
    check("fp32", me.literal("fp32(0.5)", {}, None) == 0.5)
    check("fp32 hex", me.literal("fp32(0x1.0p0)", {}, None) == 1.0)
    check("string", me.literal('string("hi")', {}, None) == "hi")
    check("env ref", me.literal("x", {"x": 4}, None) == 4)
    check("tuple", me.literal("(a, int32(3))", {"a": 1}, None) == [1, 3])
    raises("unknown literal", lambda: me.literal("???", {}, None),
           "unknown MIL literal")

    # inline tensor literal
    t = me.literal("tensor<fp32, [2, 2]>([[1, 2], [3, 4]])", {}, None)
    check("inline tensor", t.shape == (2, 2) and t[1, 0] == 3.0)
    t = me.literal("tensor<int32, [2]>([5, 6])", {}, None)
    check("inline int tensor", list(t) == [5, 6])

    # BLOBFILE: skips the 64-byte file header, fp16 -> fp64, reshaped
    weights = b"\0" * 64 + np.array([1.5, -2.0, 3.25, 4.0],
                                    dtype=np.float16).tobytes()
    t = me.literal(
        "tensor<fp16, [2, 2]>(BLOBFILE[offset = uint64(0)])",
        {}, weights)
    check("blob values", np.allclose(t, [[1.5, -2.0], [3.25, 4.0]]))
    raises("blob non-fp16", lambda: me.literal(
        "tensor<fp32, [1]>(BLOBFILE[offset = uint64(0)])", {}, weights),
        "BLOBFILE of fp32")

    # run_op: unary/binary
    check("relu", list(me.run_op("relu", {"x": np.array([-1.0, 2.0])})) ==
          [0.0, 2.0])
    check("sigmoid", abs(me.run_op("sigmoid", {"x": np.array(0.0)}) - 0.5) < 1e-12)
    check("silu", np.allclose(me.run_op("silu", {"x": np.array([1.0])}),
                              [1.0 / (1 + np.exp(-1))]))
    check("softplus", np.allclose(me.run_op("softplus",
                                            {"x": np.array([0.0])}),
                                  [np.log(2)]))
    check("exp", np.allclose(me.run_op("exp", {"x": np.array([1.0])}),
                             [np.e]))
    x, y = np.array([1.0, 2.0]), np.array([3.0, 4.0])
    for op, want in [("add", [4, 6]), ("sub", [-2, -2]), ("mul", [3, 8]),
                     ("real_div", [1 / 3, 0.5]), ("maximum", [3, 4]),
                     ("minimum", [1, 2])]:
        check(f"op {op}", np.allclose(me.run_op(op, {"x": x, "y": y}), want))

    # run_op: shape/linear ops
    m = np.arange(6.0).reshape(2, 3)
    check("reshape", me.run_op("reshape", {"x": m, "shape": [3, 2]}).shape ==
          (3, 2))
    check("transpose", np.array_equal(
        me.run_op("transpose", {"x": m, "perm": [1, 0]}), m.T))
    a2, b2 = np.array([[1.0, 2.0]]), np.array([[3.0], [4.0]])
    check("matmul", me.run_op("matmul", {"x": a2, "y": b2,
                                         "transpose_x": False,
                                         "transpose_y": False})[0, 0] == 11)
    check("matmul txy", me.run_op(
        "matmul", {"x": b2, "y": a2, "transpose_x": True,
                   "transpose_y": True})[0, 0] == 11)
    r = np.array([[3.0, 4.0]])
    check("reduce_l2", np.allclose(me.run_op(
        "reduce_l2_norm", {"x": r, "axes": [1], "keep_dims": True}), [[5.0]]))
    check("reduce_sum", np.allclose(me.run_op(
        "reduce_sum", {"x": m, "axes": [0], "keep_dims": False}), [3, 5, 7]))
    check("slice", np.array_equal(me.run_op(
        "slice_by_size", {"x": m, "begin": [1, 0], "size": [1, -1]}),
        m[1:, :]))
    check("concat", np.array_equal(me.run_op(
        "concat", {"values": [x, y], "axis": 0, "interleave": False}),
        [1, 2, 3, 4]))
    raises("concat interleave", lambda: me.run_op(
        "concat", {"values": [x, y], "axis": 0, "interleave": True}),
        "interleave")
    sm = me.run_op("softmax", {"x": np.array([[1.0, 2.0]]), "axis": 1})
    check("softmax", np.allclose(sm.sum(), 1) and sm[0, 1] > sm[0, 0])
    raises("bad op", lambda: me.run_op("nope", {}), "unsupported MIL op")

    # parse_mil + run_mil round-trip on a synthetic prog dir
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        np.array([0.5], dtype=np.float16).tofile(d / "weights.bin")
        weights_hdr = b"\0" * 64 + np.array([0.5], dtype=np.float16).tobytes()
        (d / "weights.bin").write_bytes(weights_hdr)
        (d / "model.mil").write_text(
            'func main<ios17>(tensor<fp32, [2, 2]> a, '
            'tensor<fp32, [2, 2]> b) {\n'
            '    tensor<fp32, [1]> k = const()'
            '[val = tensor<fp32, [1]>([2.0])];\n'
            '    tensor<fp16, [1]> w = const()'
            '[val = tensor<fp16, [1]>(BLOBFILE[offset = uint64(0)])];\n'
            '    tensor<fp32, [2, 2]> s = add(x = a, y = b)[];\n'
            '    tensor<fp32, [2, 2]> out = mul(x = s, y = s)[];\n'
            '} -> (out)\n')
        shapes, consts, ops, returns = me.parse_mil(d / "model.mil")
        check("sig shapes", shapes == {"a": [2, 2], "b": [2, 2]})
        check("const k", consts["k"].item() == 2.0)
        check("const w blob", consts["w"].item() == 0.5)
        check("returns", returns == ["out"])
        ins = {"a": np.ones((2, 2)), "b": np.ones((2, 2))}
        got = me.run_mil((shapes, consts, ops, returns), ins)
        check("run out", np.allclose(got["out"], np.full((2, 2), 4.0)))

        # post hook: receives const arg names, may replace the result
        seen = []

        def post(op, out, cargs):
            seen.append((op, frozenset(cargs)))
            return out * 0 if op == "mul" else out

        got = me.run_mil((shapes, consts, ops, returns), ins, post=post)
        check("post replaced", np.allclose(got["out"], 0.0))
        check("post saw ops", [s[0] for s in seen] == ["add", "mul"])
        check("const_args", seen[0][1] == frozenset({"x", "y"}) or
              seen[0][1] == frozenset())

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
