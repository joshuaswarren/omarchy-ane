#!/usr/bin/env python3
"""Host checks for tools/mil_eval.py. MIL programs and weights.bin are
fabricated under tmp_path — no staged package needed."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import mil_eval as me  # noqa: E402


class TestSplitTop:
    def test_commas_inside_brackets_kept(self):
        assert me.split_top("a, tensor<fp16, [1,2]> b, c") == \
            ["a", "tensor<fp16, [1,2]> b", "c"]

    def test_parens(self):
        assert me.split_top("x=(1,(2,3)), y=4") == ["x=(1,(2,3))", "y=4"]

    def test_empty_tail_dropped(self):
        assert me.split_top("a,") == ["a"]


class TestLiteral:
    def test_scalars(self):
        assert me.literal("int32(7)", {}, None) == 7
        assert me.literal("bool(true)", {}, None) is True
        assert me.literal("fp16(0x1.5p+2)", {}, None) == 5.25
        assert me.literal("fp32(1.25)", {}, None) == 1.25
        assert me.literal('string("hi")', {}, None) == "hi"

    def test_env_lookup_and_tuple(self):
        assert me.literal("x", {"x": 3}, None) == 3
        assert me.literal("(int32(1), x)", {"x": 2}, None) == [1, 2]

    def test_inline_tensor(self):
        a = me.literal('tensor<fp32, [2]>([1.0, 2.0])', {}, None)
        np.testing.assert_array_equal(a, [1.0, 2.0])
        assert a.dtype == np.float64

    def test_blobfile_offset64(self):
        w = np.zeros(128, np.uint8)
        blob = np.array([1, 2, 3, 4], np.float16)
        w[64:64 + blob.nbytes] = np.frombuffer(blob.tobytes(), np.uint8)
        a = me.literal(
            'tensor<fp16, [2,2]>(BLOBFILE(path=string("weights.bin"), offset=uint64(0)))',
            {}, w)
        np.testing.assert_array_equal(a, [[1, 2], [3, 4]])

    def test_blobfile_non_fp16_refused(self):
        with pytest.raises(ValueError, match="BLOBFILE"):
            me.literal(
                'tensor<int32, [1]>(BLOBFILE(path=string("w"), offset=uint64(0)))',
                {}, np.zeros(128, np.uint8))

    def test_unknown_refused(self):
        with pytest.raises(ValueError, match="unknown MIL literal"):
            me.literal("whatisthis()", {}, None)


class TestRunOp:
    def test_unary_binary(self):
        np.testing.assert_allclose(me.run_op("relu", {"x": np.array([-1., 2.])}), [0, 2])
        np.testing.assert_allclose(
            me.run_op("silu", {"x": np.array([0.0])}), [0.0])
        np.testing.assert_allclose(
            me.run_op("mul", {"x": np.array([2.]), "y": np.array([3.])}), [6.])

    def test_matmul_transpose_flags(self):
        x = np.array([[1., 2.], [3., 4.]])
        y = np.array([[5., 6.], [7., 8.]])
        np.testing.assert_allclose(
            me.run_op("matmul", {"x": x, "y": y,
                                 "transpose_x": False, "transpose_y": False}),
            x @ y)
        np.testing.assert_allclose(
            me.run_op("matmul", {"x": x, "y": y,
                                 "transpose_x": False, "transpose_y": True}),
            x @ y.T)

    def test_reduce_and_slice(self):
        x = np.arange(8., dtype=np.float64).reshape(2, 4)
        np.testing.assert_allclose(
            me.run_op("reduce_sum", {"x": x, "axes": [1], "keep_dims": True}),
            x.sum(axis=1, keepdims=True))
        np.testing.assert_allclose(
            me.run_op("slice_by_size", {"x": x, "begin": [1, 1], "size": [1, -1]}),
            x[1:2, 1:])

    def test_softmax_sums_to_one(self):
        out = me.run_op("softmax", {"x": np.array([[1., 2., 3.]]), "axis": -1})
        np.testing.assert_allclose(out.sum(), 1.0)

    def test_concat_interleave_refused(self):
        with pytest.raises(ValueError, match="interleave"):
            me.run_op("concat", {"values": [np.ones(2)], "axis": 0,
                                 "interleave": True})

    def test_rsqrt_and_pow_norm_ops(self):
        np.testing.assert_allclose(me.run_op("rsqrt", {"x": np.array([4.])}), [0.5])
        np.testing.assert_allclose(me.run_op("pow", {"x": np.array([2.]), "y": 0.5}),
                                   [np.sqrt(2)])
        np.testing.assert_allclose(me.run_op("square", {"x": np.array([3.])}), [9.])

    def test_rmsnorm_composes(self):
        # RMSNorm built from square + reduce_mean + rsqrt + mul stays bit-exact.
        x = np.array([[1., 2.], [3., 4.]])
        g = np.array([1.5, 0.5])
        ms = me.run_op("reduce_mean", {"x": me.run_op("square", {"x": x}),
                                       "axes": [1], "keep_dims": True})
        n = me.run_op("rsqrt", {"x": me.run_op("add", {"x": ms, "y": np.array(1e-5)})})
        out = me.run_op("mul", {"x": me.run_op("mul", {"x": x, "y": n}), "y": g})
        expect = x / np.sqrt((x * x).mean(1, keepdims=True) + 1e-5) * g
        np.testing.assert_allclose(out, expect)

    def test_cast_gather_index_ops(self):
        np.testing.assert_array_equal(
            me.run_op("cast", {"x": np.array([1.7]), "dtype": "int32"}), [1])
        np.testing.assert_array_equal(
            me.run_op("gather", {"x": np.array([[1, 2], [3, 4]]),
                                 "indices": np.array([1, 0]), "axis": 0}),
            [[3, 4], [1, 2]])

    def test_gather_batch_prefix_and_index_shape(self):
        x = np.arange(2 * 3 * 4 * 5 * 2).reshape(2, 3, 4, 5, 2)
        indices = np.arange(24).reshape(2, 3, 2, 2) % 5
        got = me.run_op("gather", {"x": x, "indices": indices, "axis": -2, "batch_dims": 2})
        expected = np.empty((2, 3, 4, 2, 2, 2), dtype=x.dtype)
        for batch in np.ndindex(2, 3):
            expected[batch] = np.take(x[batch], indices[batch], axis=1)
        np.testing.assert_array_equal(got, expected)

    def test_gather_one_index_per_batch(self):
        x = np.array([[10, 11, 12], [20, 21, 22]])
        np.testing.assert_array_equal(
            me.run_op("gather", {"x": x, "indices": [-1, 0], "axis": 1, "batch_dims": 1}),
            [12, 20])
        np.testing.assert_array_equal(me.run_op("gather", {"x": x, "indices": 1}), x[1])

    @pytest.mark.parametrize("batch_dims,axis,shape", [
        (1, 1, (1, 2)),  # not a shared prefix, even though broadcastable
        (1, 0, (2, 1)),  # gather inside the batch prefix
        (2, 2, (2,)),    # too few index dimensions
        (-1, 1, (2, 2)),
    ])
    def test_gather_invalid_batch_dims(self, batch_dims, axis, shape):
        with pytest.raises(ValueError, match="batch"):
            me.run_op("gather", {"x": np.zeros((2, 3, 4)), "indices": np.zeros(shape, int),
                                 "axis": axis, "batch_dims": batch_dims})

    def test_gelu_exact_and_tanh(self):
        x = np.array([0., 1.])
        exact = me.run_op("gelu", {"x": x, "mode": "EXACT"})
        tanh = me.run_op("gelu", {"x": x, "mode": "TANH_APPROXIMATION"})
        np.testing.assert_allclose(exact, [0., 0.8413447], rtol=1e-6)
        np.testing.assert_allclose(tanh, [0., 0.8411920], rtol=1e-6)
        assert not np.allclose(exact[1], tanh[1], atol=1e-6)

    def test_reduce_family(self):
        x = np.array([[1., 3.], [-5., 2.]])
        np.testing.assert_allclose(
            me.run_op("reduce_mean", {"x": x, "axes": [1], "keep_dims": True}),
            [[2.], [-1.5]])
        np.testing.assert_allclose(
            me.run_op("reduce_max", {"x": x, "axes": None, "keep_dims": True}), [[3.]])
        np.testing.assert_allclose(
            me.run_op("reduce_l1_norm", {"x": x, "axes": [0], "keep_dims": True}),
            [[6., 5.]])
        np.testing.assert_allclose(
            me.run_op("reduce_sum_square", {"x": x, "axes": [1], "keep_dims": True}),
            [[10.], [29.]])

    def test_shape_ops(self):
        np.testing.assert_array_equal(
            me.run_op("tile", {"x": np.array([1, 2]), "reps": [2]}), [1, 2, 1, 2])
        np.testing.assert_array_equal(
            me.run_op("broadcast_to", {"x": np.array([[1], [2]]), "shape": [2, 3]}),
            [[1, 1, 1], [2, 2, 2]])
        np.testing.assert_array_equal(
            me.run_op("squeeze", {"x": np.array([[1], [2]]).reshape(2, 1), "axes": [1]}),
            [1, 2])
        np.testing.assert_array_equal(
            me.run_op("expand_dims", {"x": np.array([1, 2]), "axes": [0]}), [[1, 2]])

    def test_pad_and_where_clip(self):
        np.testing.assert_array_equal(
            me.run_op("pad", {"x": np.array([1, 2]), "pad": np.array([1, 1]),
                              "mode": "constant", "constant_val": 0}), [0, 1, 2, 0])
        np.testing.assert_array_equal(
            me.run_op("where", {"cond": np.array([True, False]),
                                "x": np.array([1, 1]), "y": np.array([0, 0])}), [1, 0])
        np.testing.assert_allclose(
            me.run_op("clip", {"x": np.array([-3., 1., 5.]), "alpha": -2, "beta": 4}),
            [-2., 1., 4.])
        np.testing.assert_allclose(me.run_op("relu6", {"x": np.array([-1., 3., 9.])}),
                                   [0., 3., 6.])

    def test_pad_last_n_dims_only(self):
        # 2*N pad values apply to the LAST N dims; leading axes untouched.
        x = np.zeros((2, 3, 4))
        out = me.run_op("pad", {"x": x, "pad": np.array([1, 1]),
                                "mode": "constant", "constant_val": 0})
        assert out.shape == (2, 3, 6)
        out = me.run_op("pad", {"x": x, "pad": np.array([1, 1, 2, 0]),
                                "mode": "constant", "constant_val": 0})
        assert out.shape == (2, 5, 6)
        with pytest.raises(ValueError, match="rank"):
            me.run_op("pad", {"x": np.zeros((2, 3)), "pad": np.array([0] * 6),
                              "mode": "constant", "constant_val": 0})

    def test_gelu_sigmoid_and_unknown_mode(self):
        x = np.array([-3., 3.])
        sig = me.run_op("gelu", {"x": x, "mode": "SIGMOID_APPROXIMATION"})
        np.testing.assert_allclose(sig, x / (1 + np.exp(-1.702 * x)), rtol=1e-6)
        with pytest.raises(ValueError, match="gelu mode"):
            me.run_op("gelu", {"x": x, "mode": "BOGUS"})

    def test_rsqrt_epsilon_and_zero(self):
        # rsqrt(0) must be finite: 1/sqrt(0 + eps), not inf/NaN.
        np.testing.assert_allclose(me.run_op("rsqrt", {"x": np.array([0.])}),
                                   [1e6], rtol=1e-6)
        np.testing.assert_allclose(
            me.run_op("rsqrt", {"x": np.array([4.]), "epsilon": 0.0}), [0.5])
        np.testing.assert_allclose(
            me.run_op("rsqrt", {"x": np.array([4.]), "epsilon": 4.}), [1 / np.sqrt(8)])
        # the op-spec defaults differ per op (rsqrt 1e-12, log 1e-45):
        np.testing.assert_allclose(me.run_op("log", {"x": np.array([0.])}),
                                   [np.log(1e-45)], rtol=1e-6)

    def test_cast_unknown_dtype_refused(self):
        with pytest.raises(ValueError, match="cast dtype"):
            me.run_op("cast", {"x": np.array([1.]), "dtype": "int64"})
        np.testing.assert_array_equal(
            me.run_op("cast", {"x": np.array([1.7]), "dtype": "int32"}), [1])

    @pytest.mark.parametrize("dtype", ["fp16", "fp32"])
    @pytest.mark.parametrize("x", [np.array([0.1]), np.array([3], np.int32), np.array([True])])
    def test_a_float_cast_stays_in_float64(self, dtype, x):
        out = me.run_op("cast", {"x": x, "dtype": dtype})
        assert out.dtype == np.float64
        np.testing.assert_array_equal(out, x.astype(np.float64))


MIL = """program(1.0)
{
    func main<ios16>(tensor<fp16, [2]> x) {
        fp16 w = const()[val = tensor<fp16, [2]>(BLOBFILE(path=string("weights.bin"), offset=uint64(0)))];
        fp16 y = mul(x = x, y = w)[];
        fp16 z = add(x = y, y = y)[];
    } -> (z)
}
"""


# Exported programs often take fp32 inputs and cast them to fp16 first.
CAST_MIL = """program(1.0)
{
    func main<ios16>(tensor<fp32, [3]> x) {
        string half = const()[val = string("fp16")];
        tensor<fp16, [3]> h = cast(x = x, dtype = half)[];
        tensor<fp16, [3]> z = square(x = h)[];
    } -> (z)
}
"""


class TestEndToEnd:
    def stage(self, tmp_path, mil=MIL):
        prog = tmp_path / "prog_000"
        prog.mkdir()
        (prog / "model.mil").write_text(mil)
        w = np.zeros(128, np.uint8)
        w[64:68] = np.frombuffer(np.array([2, 3], np.float16).tobytes(), np.uint8)
        (prog / "weights.bin").write_bytes(w.tobytes())
        return prog

    def test_parse_and_run(self, tmp_path):
        prog = self.stage(tmp_path)
        program = me.parse_mil(prog / "model.mil")
        shapes, consts, ops, returns = program
        assert shapes == {"x": [2]}
        np.testing.assert_array_equal(consts["w"], [2, 3])
        assert [o[1] for o in ops] == ["mul", "add"]
        out = me.run_mil(program, {"x": np.array([4, 5], np.float16)})
        # y = x*w = [8,15]; z = y+y = [16,30]
        np.testing.assert_allclose(out["z"], [16, 30])

    def test_ops_after_a_cast_are_not_rounded(self, tmp_path):
        program = me.parse_mil(self.stage(tmp_path, CAST_MIL) / "model.mil")
        x = np.array([300., 0.1, 1 / 3])
        out = me.run_mil(program, {"x": x})["z"]
        assert out.dtype == np.float64
        # 300 squared is over the fp16 range: half precision gives inf here.
        np.testing.assert_array_equal(out, x ** 2)
        # Rounding is the post hook's job, and it still applies to the cast.
        half = me.run_mil(program, {"x": x},
                          post=lambda op, v, consts: v.astype(np.float16).astype(np.float64))["z"]
        assert np.isinf(half[0])
        assert half[1] == np.float16(np.float64(np.float16(0.1)) ** 2)

    def test_post_hook_replaces(self, tmp_path):
        prog = self.stage(tmp_path)
        program = me.parse_mil(prog / "model.mil")
        def post(op, value, const_args):
            if op == "mul":
                assert const_args == {"y"}
                return np.zeros(2)
            return value
        out = me.run_mil(program, {"x": np.ones(2)}, post=post)
        np.testing.assert_array_equal(out["z"], [0, 0])


MIX_MIL = """program(1.0)
{
    func main<ios16>(tensor<fp32, [2]> a, tensor<fp32, [2]> b) {
        tensor<fp32, [2]> k = const()[val = tensor<fp32, [2]>([1.0, 2.0])];
        tensor<fp32, [4]> c = concat(values = (a, k), axis = int32(0), interleave = bool(false))[];
        tensor<fp32, [2, 2]> r = reshape(x = c, shape = (int32(2), int32(2)))[];
        tensor<fp32, [2, 2]> t = transpose(x = r, perm = (int32(1), int32(0)))[];
        tensor<fp32, [2, 2]> z = mul(x = t, y = k)[];
    } -> (z)
}
"""


class TestCompiledArgs:
    """parse_mil compiles each op's arguments into resolver tuples and
    run_mil resolves them against env — the same values literal() used to
    produce per call, decided once at parse."""

    def stage(self, tmp_path, mil=MIX_MIL):
        prog = tmp_path / "prog_000"
        prog.mkdir()
        (prog / "model.mil").write_text(mil)
        w = np.zeros(128, np.uint8)
        w[64:68] = np.frombuffer(np.array([2, 3], np.float16).tobytes(), np.uint8)
        (prog / "weights.bin").write_bytes(w.tobytes())
        return prog

    def test_resolver_matches_literal_for_every_arg_form(self):
        env = {"a": "A", "b": "B", "x": "X"}
        for text in ["x", "int32(2)", "bool(false)", "fp32(1.5)",
                     'string("hi")', "(a, b)", "(int32(1), x)",
                     "((int32(1), a), int32(2))"]:
            assert me._resolve(me._arg_spec(text), env) == me.literal(text, env, None)

    def test_tuple_and_name_args_evaluate(self, tmp_path):
        prog = self.stage(tmp_path)
        out = me.run_mil(me.parse_mil(prog / "model.mil"),
                         {"a": np.array([1, 2]), "b": np.array([0, 0])})
        # c=[a|k]=[1,2,1,2] -> r=[[1,2],[1,2]] -> t=[[1,1],[2,2]] -> *k=[1,2]
        np.testing.assert_array_equal(out["z"], [[1, 2], [2, 4]])

    def test_post_observes_ops_and_const_args(self, tmp_path):
        prog = self.stage(tmp_path)
        seen = []

        def post(op, value, const_args):
            seen.append((op, frozenset(const_args)))
            return value

        program = me.parse_mil(prog / "model.mil")
        me.run_mil(program, {"a": np.ones(2), "b": np.zeros(2)}, post=post)
        assert [op for op, _ in seen] == ["concat", "reshape", "transpose", "mul"]
        # only bare const names count — the concat tuple (a, k) is not one,
        # and literal flags are not; mul's y = k is.
        assert seen[0][1] == frozenset()
        assert seen[3][1] == frozenset({"y"})

    def test_raw_and_compiled_ops_share_env_and_post_hook(self, tmp_path):
        prog = self.stage(tmp_path)
        shapes, consts, ops, returns = me.parse_mil(prog / "model.mil")
        # Keep parsed concat/transpose, but use the form emitted by rewrite tools
        # for reshape and mul. Both formats read prior results from the same env.
        ops[1] = ("r", "reshape", {"x": "c", "shape": "(int32(2), int32(2))"})
        ops[3] = ("z", "mul", {"x": "t", "y": "k"})
        inputs = {"a": np.array([1, 2]), "b": np.zeros(2)}
        seen = []

        def post(op, value, const_args):
            seen.append((op, const_args))
            return value + 1 if op == "reshape" else value

        program = shapes, consts, ops, returns
        np.testing.assert_array_equal(me.run_mil(program, inputs)["z"], [[1, 2], [2, 4]])
        np.testing.assert_array_equal(me.run_mil(program, inputs, post=post)["z"], [[2, 4], [3, 6]])
        assert seen == [("concat", set()), ("reshape", set()),
                        ("transpose", set()), ("mul", {"y"})]

    def test_sequential_calls_do_not_share_env(self, tmp_path):
        prog = self.stage(tmp_path)
        program = me.parse_mil(prog / "model.mil")
        ins = {"a": np.array([1., 2.]), "b": np.zeros(2)}
        first = me.run_mil(program, ins)["z"].copy()
        first[0, 0] = -99  # mutating one call's result
        second = me.run_mil(program, ins)["z"]
        np.testing.assert_array_equal(second, [[1, 2], [2, 4]])

    def test_a_bad_literal_arg_fails_at_parse(self, tmp_path):
        prog = self.stage(tmp_path, MIX_MIL.replace(
            "axis = int32(0)", "axis = int32()"))
        with pytest.raises(ValueError):
            me.parse_mil(prog / "model.mil")
