#!/usr/bin/env python3
"""Self-test for tools/mil_eval.py: MIL literal parsing and float64 eval.

Builds a small staged-style program plus a weights.bin in a temp dir and
checks parse_mil/run_mil against hand-computed numpy results. Covers the
invariants the tool relies on: BLOBFILE data starts 64 bytes after the
recorded offset, inline typed literals (bool/int32/uint64/string) and
tensor<dtype,[dims]>([...]) constants parse, every op in run_op evaluates
in float64, and the post hook sees which op arguments were constants.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mil_eval", REPO / "tools/mil_eval.py")
mil_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mil_eval)


def write_program(tmp):
    """A program exercising const kinds, unary/binary ops, matmul with
    transpose flags, reshape, transpose, reduce, slice_by_size, concat,
    softmax and the BLOBFILE offset+64 convention."""
    blob = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float16)
    (tmp / "weights.bin").write_bytes(bytes(64) + blob.tobytes())
    (tmp / "model.mil").write_text("""program(1.3)
{
    func main<ios18>(tensor<fp16, [2, 2]> a, tensor<fp16, [2, 2]> b) {
        tensor<fp16, [2, 2]> w = const()[name = string("w"), val = tensor<fp16, [2, 2]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(0)))];
        tensor<int32, [2]> p = const()[name = string("p"), val = tensor<int32, [2]>([1, 0])];
        tensor<int32, [1]> ax = const()[name = string("ax"), val = tensor<int32, [1]>([1])];
        tensor<int32, [2]> bg = const()[name = string("bg"), val = tensor<int32, [2]>([0, 0])];
        tensor<int32, [2]> sz = const()[name = string("sz"), val = tensor<int32, [2]>([1, -1])];
        tensor<int32, [2]> sh = const()[name = string("sh"), val = tensor<int32, [2]>([4, 1])];
        tensor<fp16, [2, 2]> m = mul(x = a, y = w)[name = string("m")];
        tensor<fp16, [2, 2]> mm = matmul(transpose_x = bool(false), transpose_y = bool(true), x = m, y = b)[name = string("mm")];
        tensor<fp16, [2, 2]> tr = transpose(perm = p, x = mm)[name = string("tr")];
        tensor<fp16, [1, 2]> sl = slice_by_size(begin = bg, size = sz, x = tr)[name = string("sl")];
        tensor<fp16, [2, 2]> cc = concat(axis = int32(0), interleave = bool(false), values = (sl, sl))[name = string("cc")];
        tensor<fp16, [4, 1]> rsh = reshape(shape = sh, x = cc)[name = string("rsh")];
        tensor<fp16, [1, 2]> sm = softmax(axis = ax, x = sl)[name = string("sm")];
        tensor<fp16, [1]> rs = reduce_sum(axes = ax, keep_dims = bool(false), x = sm)[name = string("rs")];
        tensor<fp16, [1, 1]> rl = reduce_l2_norm(axes = ax, keep_dims = bool(true), x = sm)[name = string("rl")];
        tensor<fp16, [2, 2]> act = silu(x = m)[name = string("act")];
    } -> (rsh, sm, rs, rl, act);
}
""")
    return (tmp / "model.mil"), blob.astype(np.float64).reshape(2, 2)


MIL_PURE = """program(1.0)
{
    func main<ios16>(tensor<fp16, [2, 2]> x, tensor<fp16, [2]> b) {
        fp16 c = const()[val = tensor<fp16, [2, 2]>([[1.0, 2.0], [3.0, 4.0]])];
        fp16 w = const()[val = tensor<fp16, [2]>(BLOBFILE(path = string("weights.bin"), offset = uint64(0)))];
        fp16 y = add(x = x, y = c)[];
        fp16 z = mul(x = y, y = w)[];
        fp16 t = matmul(x = y, y = z, transpose_x = bool(true), transpose_y = bool(false))[];
        fp16 r = reshape(x = z, shape = (int32(4)))[];
        fp16 s = sigmoid(x = r)[];
        fp16 sm = softmax(x = y, axis = int32(-1))[];
        fp16 cs = concat(values = (y, z), axis = int32(0), interleave = bool(false))[];
        fp16 rs = reduce_sum(x = cs, axes = (int32(0)), keep_dims = bool(true))[];
        fp16 rn = reduce_l2_norm(x = y, axes = (int32(1)), keep_dims = bool(false))[];
        fp16 sl = slice_by_size(x = y, begin = (int32(0), int32(0)), size = (int32(1), int32(-1)))[];
    } -> (z, t, sm, rs, rn, sl)
}
"""


def main():
    fails = []

    def check(name, got, want):
        ok = np.allclose(got, want) if isinstance(want, np.ndarray) else got == want
        if not ok:
            fails.append(f"{name}: wanted {want}, got {got}")
            return
        print(f"ok   {name}")

    with tempfile.TemporaryDirectory() as d:
        mil_path, w = write_program(Path(d))
        program = mil_eval.parse_mil(mil_path)
        shapes, consts, ops, returns = program
        check("shapes", shapes, {"a": [2, 2], "b": [2, 2]})
        check("returns", returns, ["rsh", "sm", "rs", "rl", "act"])
        check("blob const (+64)", consts["w"], w)

        a = np.array([[0.5, -1.0], [2.0, 0.25]])
        b = np.array([[1.0, 3.0], [-2.0, 0.5]])
        out = mil_eval.run_mil(program, {"a": a, "b": b})

        m = a * w
        mm = m @ b.T
        tr = mm.T
        sl = tr[0:1, :]
        cc = np.concatenate([sl, sl], axis=0)
        sm_in = sl - sl.max(axis=1, keepdims=True)
        sm = np.exp(sm_in) / np.exp(sm_in).sum(axis=1, keepdims=True)
        check("mul/matmulT/transpose/slice/concat/reshape",
              out["rsh"], cc.reshape(4, 1))
        check("softmax", out["sm"], sm)
        check("reduce_sum", out["rs"], sm.sum(axis=1))
        check("reduce_l2_norm", out["rl"], np.sqrt((sm ** 2).sum(axis=1, keepdims=True)))
        check("silu", out["act"], m / (1 + np.exp(-m)))

        # post hook: sees const argument names and replaces op results
        seen = {}

        def post(op, value, const_args):
            seen[op] = const_args
            return np.where(op == "mul", np.round(value), value)

        posted = mil_eval.run_mil(program, {"a": a, "b": b}, post=post)
        check("post rounds mul", posted["act"], np.round(m) / (1 + np.exp(-np.round(m))))
        check("post sees const args", "y" in seen["mul"] and "perm" in seen["transpose"], True)
        check("post sees no const args on inputs", seen["concat"] & {"x"}, set())

        # BLOBFILE of a non-fp16 dtype is refused
        bad = Path(d) / "bad.mil"
        bad.write_text((mil_path.read_text().replace(
            'val = tensor<fp16, [2, 2]>(BLOBFILE',
            'val = tensor<int32, [2, 2]>(BLOBFILE')))
        try:
            mil_eval.parse_mil(bad)
            fails.append("non-fp16 BLOBFILE: no error")
        except ValueError:
            print("ok   non-fp16 BLOBFILE refused")

        # an op outside run_op's table raises ValueError
        try:
            mil_eval.run_op("definitely_not_an_op", {"x": np.zeros(1)})
            fails.append("unknown op: no error")
        except ValueError:
            print("ok   unknown op refused")

        # missing weights.bin fails at parse (memmap), not mid-eval
        (Path(d) / "weights.bin").unlink()
        try:
            mil_eval.parse_mil(mil_path)
            fails.append("missing weights.bin: no error")
        except OSError:
            print("ok   missing weights.bin refused")


        # pure functions: split_top, literal scalars/tensors, run_op table
        check("split_top flat", mil_eval.split_top("a, b, c"), ["a", "b", "c"])
        check("split_top nested", mil_eval.split_top("a, (b, c), [d, e], f"), ["a", "(b, c)", "[d, e]", "f"])
        check("split_top tensor", mil_eval.split_top("tensor<fp16, [2, 2]> x, tensor<fp16, [1]> y"),
              ["tensor<fp16, [2, 2]> x", "tensor<fp16, [1]> y"])

        env = {"n": 42.0}
        check("literal env", mil_eval.literal("n", env, None), 42.0)
        check("literal bool", mil_eval.literal("bool(true)", env, None) is True
              and mil_eval.literal("bool(false)", env, None) is False, True)
        check("literal fp32", mil_eval.literal("fp32(1.5)", env, None), 1.5)
        check("literal fp16 hex", mil_eval.literal("fp16(0x1.0p-1)", env, None), 0.5)
        check("literal int32", mil_eval.literal("int32(-7)", env, None), -7)
        check("literal string", mil_eval.literal('string("hi")', env, None), "hi")
        check("literal tuple", mil_eval.literal("(int32(1), int32(2))", env, None), [1, 2])
        check("literal tensor", np.array_equal(mil_eval.literal("tensor<fp16, [2]>([1.0, 0.5])", env, None), np.array([1.0, 0.5])), True)
        check("literal int tensor", np.array_equal(mil_eval.literal("tensor<int32, [2]>([3, 4])", env, None), np.array([3, 4])), True)
        try:
            mil_eval.literal("???", env, None)
            fails.append("literal unknown refuse")
        except ValueError:
            print("ok   literal unknown refused")

        check("run_op unary silu", abs(mil_eval.run_op("silu", {"x": np.array([0.0])})[0]) < 1e-9, True)
        check("run_op sigmoid", abs(mil_eval.run_op("sigmoid", {"x": np.array([0.0])})[0] - 0.5) < 1e-9, True)
        check("run_op relu", mil_eval.run_op("relu", {"x": np.array([-1.0, 2.0])}).tolist(), [0.0, 2.0])
        check("run_op add", mil_eval.run_op("add", {"x": np.array([1]), "y": np.array([2])})[0], 3)
        check("run_op real_div", mil_eval.run_op("real_div", {"x": np.array([1.0]), "y": np.array([4.0])})[0], 0.25)
        check("run_op matmul", np.array_equal(
            mil_eval.run_op("matmul", {"x": np.eye(2), "y": np.array([[1, 2], [3, 4]]),
                                 "transpose_x": False, "transpose_y": False}),
            np.array([[1, 2], [3, 4]])), True)
        check("run_op matmul transpose", np.array_equal(
            mil_eval.run_op("matmul", {"x": np.array([[1, 3], [2, 4]]), "y": np.eye(2),
                                 "transpose_x": True, "transpose_y": False}),
            np.array([[1, 2], [3, 4]])), True)
        check("run_op reshape", mil_eval.run_op("reshape", {"x": np.arange(4), "shape": [2, 2]}).shape, (2, 2))
        check("run_op transpose", np.array_equal(
            mil_eval.run_op("transpose", {"x": np.array([[1, 2], [3, 4]]), "perm": [1, 0]}),
            np.array([[1, 3], [2, 4]])), True)
        check("run_op reduce_sum", mil_eval.run_op("reduce_sum", {"x": np.array([[1, 2], [3, 4]]),
              "axes": [0], "keep_dims": True}).tolist(), [[4, 6]])
        check("run_op reduce_l2", mil_eval.run_op("reduce_l2_norm", {"x": np.array([[3.0, 4.0]]),
              "axes": [1], "keep_dims": False}).tolist(), [5.0])
        check("run_op slice -1", np.array_equal(
            mil_eval.run_op("slice_by_size", {"x": np.array([[1, 2], [3, 4]]), "begin": [0, 0], "size": [1, -1]}),
            np.array([[1, 2]])), True)
        check("run_op concat", mil_eval.run_op("concat", {"values": [np.array([1]), np.array([2])],
              "axis": 0, "interleave": False}).tolist(), [1, 2])
        check("run_op softmax", np.allclose(mil_eval.run_op("softmax", {"x": np.array([[1.0, 1.0]]), "axis": -1}), [[0.5, 0.5]]), True)
        try:
            mil_eval.run_op("fft", {"x": np.array([1])})
            fails.append("run_op unknown refuse")
        except ValueError:
            print("ok   run_op unknown refused")

    with tempfile.TemporaryDirectory() as tmp2:
        d2 = Path(tmp2)
        (d2 / "weights.bin").write_bytes(b"\0" * 64 + np.array([0.5, 2.0], np.float16).tobytes())
        (d2 / "model.mil").write_text(MIL_PURE)
        shapes, consts, ops, returns = mil_eval.parse_mil(d2 / "model.mil")
        check("pure parse shapes", shapes, {"x": [2, 2], "b": [2]})
        check("pure parse const tensor", np.array_equal(consts["c"], np.array([[1, 2], [3, 4]])), True)
        check("pure parse blobfile", np.array_equal(consts["w"], np.array([0.5, 2.0])), True)
        check("pure parse ops", len(ops) == 10 and ops[0][1] == "add", True)
        check("pure parse returns", returns, ["z", "t", "sm", "rs", "rn", "sl"])

        program2 = (shapes, consts, ops, returns)
        out2 = mil_eval.run_mil(program2, {"x": np.ones((2, 2)), "b": np.zeros(2)})
        y2 = np.array([[2, 3], [4, 5]])
        z2 = y2 * np.array([0.5, 2.0])
        check("pure run_mil z", np.allclose(out2["z"], z2), True)
        check("pure run_mil t", np.allclose(out2["t"], y2.T @ z2), True)
        check("pure run_mil softmax", np.allclose(out2["sm"].sum(-1), 1.0), True)
        check("pure run_mil reduce", out2["rs"].shape == (1, 2)
              and out2["rn"].tolist() == list(np.sqrt((y2 ** 2).sum(1))), True)
        check("pure run_mil slice", np.array_equal(out2["sl"], y2[:1, :]), True)

        posts = []
        out3 = mil_eval.run_mil(program2, {"x": np.ones((2, 2)), "b": np.zeros(2)},
                          post=lambda op, v, consts: posts.append((op, consts)) or v)
        check("pure post hook fires", len(posts), 10)
        check("pure post const args", posts[0], ("add", {"y"}))
        check("pure post const arg mul", posts[1], ("mul", {"y"}))
        check("pure post passthrough", np.allclose(out3["z"], out2["z"]), True)
    if fails:
        print("---")
        for fail in fails:
            print(f"FAIL {fail}")
        print(f"test_mil_eval: {len(fails)} failed")
        return 1
    print("test_mil_eval: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
