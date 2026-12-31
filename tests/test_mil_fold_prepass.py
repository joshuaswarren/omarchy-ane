#!/usr/bin/env python3
"""Host checks for tools/mil_fold_prepass.py. MIL programs are inline text -
no staged package needed. Parity is bit-exact through mil_eval.run_op."""

import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import mil_fold_prepass as fp  # noqa: E402


def mil(body, sig="tensor<fp16, [2, 3]> a, tensor<fp16, [2, 3]> b", ret="out"):
    return ("program(1.3)\n"
            "{\n"
            f"    func main<ios18>({sig}) {{\n"
            + body +
            f"    }} -> ({ret});\n"
            "}\n")


def ops_of(text):
    ops, rets = fp.parse_ops(text)
    return ops, rets


def fold_with_parity(text):
    ops, rets, report = fp.fold_program(text)
    folded = fp.emit_text(ops, rets, fp.split_text(text)[0])
    parsed, outputs = fp.parse_ops(folded)
    assert outputs == fp.parse_ops(text)[1]
    assert fp.parity_check(text, folded) == {name: 0.0 for name in outputs}
    return parsed, outputs, report


def kinds(ops):
    return [o.kind for o in ops]


def names(ops):
    return [o.name for o in ops]


class TestParse:
    def test_tensor_and_scalar_ops(self):
        ops, rets = ops_of(mil(
            "        bool kd = const()[name = string(\"kd\"), val = bool(true)];\n"
            "        tensor<fp16, [2, 3]> out = add(x = a, y = b)[name = string(\"out\")];\n"))
        assert [o.name for o in ops] == ["kd", "out"]
        assert ops[0].decl == "bool" and ops[0].dims == []
        assert ops[1].decl == "tensor<fp16, [2, 3]>"
        assert rets == ["out"]

    def test_round_trip_reparses(self):
        text = mil("        tensor<fp16, [2, 3]> out = add(x = a, y = b)[name = string(\"out\")];\n")
        ops, rets, _ = fp.fold_program(text)
        again = fp.emit_text(ops, rets, fp.split_text(text)[0])
        ops2, rets2 = ops_of(again)
        assert names(ops2) == names(ops) and rets2 == rets


class TestConstFold:
    BODY = ("        tensor<fp16, [2, 3]> c1 = const()[name = string(\"c1\"), "
            "val = tensor<fp16, [2, 3]>([1.0, 1.0, 1.0, 1.0, 1.0, 1.0])];\n"
            "        tensor<fp16, [2, 3]> c2 = const()[name = string(\"c2\"), "
            "val = tensor<fp16, [2, 3]>([2.0, 2.0, 2.0, 2.0, 2.0, 2.0])];\n"
            "        tensor<fp16, [2, 3]> s = add(x = c1, y = c2)[name = string(\"s\")];\n"
            "        tensor<fp16, [2, 3]> out = mul(x = s, y = a)[name = string(\"out\")];\n")

    def test_batched_gather_folds_only_matching_rows(self):
        text = mil(
            '        tensor<fp16, [2, 3]> x = const()[name = string("x"), '
            'val = tensor<fp16, [2, 3]>([10, 11, 12, 20, 21, 22])];\n'
            '        tensor<int32, [2, 2]> idx = const()[name = string("idx"), '
            'val = tensor<int32, [2, 2]>([2, 0, 1, 2])];\n'
            '        tensor<fp16, [2, 2]> out = gather(x = x, indices = idx, '
            'axis = int32(1), batch_dims = int32(1))[name = string("out")];\n')
        ops, rets, report = fp.fold_program(text)
        assert report["folded_consts"] == 1 and kinds(ops) == ["const"]
        emitted = fp.emit_text(ops, rets, fp.split_text(text)[0])
        reparsed, _ = fp.parse_ops(emitted)
        assert reparsed[0].dims == [2, 2]
        np.testing.assert_array_equal(fp.eval_literal_consts(reparsed)["out"], [[12, 10], [21, 22]])

    def test_folds_to_const(self):
        ops, rets, rep = fp.fold_program(mil(self.BODY))
        assert rep["folded_consts"] == 1
        s = next(o for o in ops if o.name == "s")
        assert s.kind == "const"
        np.testing.assert_allclose(s.const_val, 3.0)
        assert "add" not in kinds(ops)

    def test_parity(self):
        fold_with_parity(mil(self.BODY))

    def test_parity_fails_on_shape_mismatch_even_when_values_broadcast(self):
        # A folded graph evaluating to a broadcast-compatible but different
        # shape diffs to 0.0 elementwise - the gate must refuse it, not pass.
        consts = ("        tensor<fp16, [2, 3]> c0 = const()[name = string(\"c0\"), "
                  "val = tensor<fp16, [2, 3]>([0.0, 0.0, 0.0, 0.0, 0.0, 0.0])];\n")
        body = (consts +
                "        tensor<fp16, [2, 3]> out = mul(x = a, y = c0)[name = string(\"out\")];\n")
        folded = (consts +
                  "        tensor<int32, [2]> sb = const()[name = string(\"sb\"), "
                  "val = tensor<int32, [2]>([0, 0])];\n"
                  "        tensor<int32, [2]> ss = const()[name = string(\"ss\"), "
                  "val = tensor<int32, [2]>([1, 3])];\n"
                  "        tensor<fp16, [2, 3]> z = mul(x = a, y = c0)[name = string(\"z\")];\n"
                  "        tensor<fp16, [1, 3]> out = slice_by_size(x = z, begin = sb, "
                  "size = ss)[name = string(\"out\")];\n")
        # zeros (2,3) vs zeros (1,3): broadcasting hides the shape break.
        assert fp.parity_check(mil(body), mil(folded))["out"] == float("inf")

    @pytest.mark.parametrize("limit, result", [
        (16, "tensor<fp16, [128, 128]> out = broadcast_to(x = s, shape = sh)"),
        (0, "fp16 out = squeeze(x = s)"),
    ])
    def test_growth_cap_refuses(self, limit, result):
        body = ('        tensor<fp16, [1]> s = const()[name = string("s"), '
                'val = tensor<fp16, [1]>([1.0])];\n'
                '        tensor<int32, [2]> sh = const()[name = string("sh"), '
                'val = tensor<int32, [2]>([128, 128])];\n'
                f'        {result}[name = string("out")];\n')
        with patch.object(fp.mil_eval, "run_op", side_effect=AssertionError("over-budget evaluation")):
            ops, rets, rep = fp.fold_program(mil(body, sig=""), max_fold_elems=limit)
        assert rep["folded_consts"] == 0
        assert result in fp.emit_text(ops, rets, "")

    @pytest.mark.parametrize("dims, limit, folded", [
        ("2, 3", 5, 0),
        ("2, 3", 6, 1),
        ("-1, 3", 5, 0),  # The actual size still matters for unknown extents.
    ])
    def test_broadcast_at_fold_limit_preserves_bits(self, dims, limit, folded):
        text = mil(
            '        tensor<fp16, [2, 1]> x = const()[name = string("x"), '
            'val = tensor<fp16, [2, 1]>([-0.0, 2.0])];\n'
            '        tensor<fp16, [1, 3]> y = const()[name = string("y"), '
            'val = tensor<fp16, [1, 3]>([-1.0, 1.0, 0.5])];\n'
            f'        tensor<fp16, [{dims}]> out = mul(x = x, y = y)[name = string("out")];\n',
            sig="")
        ops, rets, report = fp.fold_program(text, max_fold_elems=limit)
        assert report["folded_consts"] == folded
        emitted = fp.emit_text(ops, rets, fp.split_text(text)[0])
        actual = fp._eval_text(emitted, np.random.default_rng(0))["out"]
        expected = np.array([[0.0, -0.0, -0.0], [-2.0, 2.0, 1.0]])
        assert actual.shape == expected.shape and actual.dtype == expected.dtype
        assert actual.tobytes() == expected.tobytes()

    def test_folded_const_emits_parsable_literal(self):
        ops, rets, _ = fp.fold_program(mil(self.BODY))
        text2 = fp.emit_text(ops, rets, "")
        s_line = next(l for l in text2.splitlines() if "s = const" in l)
        assert "val = tensor<fp16, [2, 3]>([3.0" in s_line


class TestTranspose:
    PAIR = ("        tensor<int32, [2]> p = const()[name = string(\"p\"), "
            "val = tensor<int32, [2]>([1, 0])];\n"
            "        tensor<fp16, [3, 2]> t1 = transpose(perm = p, x = a)[name = string(\"t1\")];\n"
            "        tensor<fp16, [2, 3]> out = transpose(perm = p, x = t1)[name = string(\"out\")];\n")

    def test_inverse_pair_vanishes(self):
        ops, rets, rep = fp.fold_program(mil(self.PAIR))
        assert rep["transpose_pairs_merged"] == 1
        assert "transpose" not in kinds(ops)
        out = next(o for o in ops if o.name == "out")
        assert out.args.get("x") == "a" or out.name == "a"

    def test_inverse_pair_parity(self):
        fold_with_parity(mil(self.PAIR))

    def test_identity_perm_removed(self):
        body = ("        tensor<int32, [2]> p = const()[name = string(\"p\"), "
                "val = tensor<int32, [2]>([0, 1])];\n"
                "        tensor<fp16, [2, 3]> t = transpose(perm = p, x = a)[name = string(\"t\")];\n"
                "        tensor<fp16, [2, 3]> out = add(x = t, y = b)[name = string(\"out\")];\n")
        ops, _, rep = fp.fold_program(mil(body))
        assert rep["transposes_eliminated"] >= 1
        assert "transpose" not in kinds(ops)
        add = next(o for o in ops if o.name == "out")
        assert add.args["x"] == "a"

    def test_non_inverse_pair_composes_to_one(self):
        body = ("        tensor<int32, [3]> p1 = const()[name = string(\"p1\"), "
                "val = tensor<int32, [3]>([0, 2, 1])];\n"
                "        tensor<int32, [3]> p2 = const()[name = string(\"p2\"), "
                "val = tensor<int32, [3]>([2, 1, 0])];\n"
                "        tensor<fp16, [2, 4, 3]> t1 = transpose(perm = p1, x = a)[name = string(\"t1\")];\n"
                "        tensor<fp16, [3, 4, 2]> out = transpose(perm = p2, x = t1)[name = string(\"out\")];\n")
        sig = "tensor<fp16, [2, 3, 4]> a"
        ops, rets, rep = fp.fold_program(mil(body, sig=sig))
        ts = [o for o in ops if o.kind == "transpose"]
        assert len(ts) == 1  # two transposes composed into one
        text2 = fp.emit_text(ops, rets, fp.split_text(mil(body, sig=sig))[0])
        assert fp.parity_check(mil(body, sig=sig), text2)["out"] == 0.0


class TestIdentityViews:
    def test_projection_absorbs_transpose_through_identity_views(self):
        text = mil("""
        string dt = const()[name = string("dt"), val = string("fp16")];
        tensor<int32, [2]> p = const()[name = string("p"), val = tensor<int32, [2]>([1, 0])];
        tensor<fp16, [3, 2]> t = transpose(perm = p, x = b)[name = string("t")];
        tensor<fp16, [3, 2]> c = cast(dtype = dt, x = t)[name = string("c")];
        tensor<fp16, [3, 2]> r = reshape(shape = tensor<int32, [2]>([3, 2]), x = c)[name = string("r")];
        tensor<fp16, [2, 2]> out = matmul(x = a, y = r)[name = string("out")];
""")
        ops, rets, report = fold_with_parity(text)
        assert kinds(ops) == ["matmul"]
        assert ops[0].args == {"x": "a", "y": "b", "transpose_y": "bool(true)"}
        assert report["identity_view_uses_bypassed"] == 2
        assert report["matmul_flags_absorbed"] == 1
        folded = fp.emit_text(ops, rets, fp.split_text(text)[0])
        again, rets, report = fp.fold_program(folded)
        assert "identity_view_uses_bypassed" not in report
        assert fp.emit_text(again, rets, fp.split_text(folded)[0]) == folded

    def test_shared_input_view_preserves_return_and_tuple_uses(self):
        text = mil("""
        tensor<fp16, [2, 3]> c = cast(dtype = string("fp16"), x = a)[name = string("c")];
        tensor<fp16, [2, 3]> s = add(x = c, y = c)[name = string("s")];
        tensor<fp16, [4, 3]> out = concat(axis = int32(0), interleave = bool(false), values = (c, s))[name = string("out")];
""", ret="c, out")
        ops, rets, _ = fold_with_parity(text)
        assert rets == ["c", "out"] and "c" in names(ops)
        assert next(o for o in ops if o.name == "s").args == {"x": "a", "y": "a"}

    @pytest.mark.parametrize("ret", ["r", "out"])
    def test_exposed_inverse_pair_keeps_computed_source_live(self, ret):
        text = mil("""
        tensor<int32, [2]> p = const()[name = string("p"), val = tensor<int32, [2]>([1, 0])];
        tensor<fp16, [2, 3]> h = relu(x = a)[name = string("h")];
        tensor<fp16, [3, 2]> t = transpose(perm = p, x = h)[name = string("t")];
        tensor<fp16, [3, 2]> c = cast(dtype = string("fp16"), x = t)[name = string("c")];
        tensor<fp16, [2, 3]> r = transpose(perm = p, x = c)[name = string("r")];
        tensor<fp16, [4, 3]> out = concat(axis = int32(0), interleave = bool(false), values = (a, r))[name = string("out")];
""", ret=ret)
        ops, _, _ = fold_with_parity(text)
        assert "transpose" not in kinds(ops) and "h" in names(ops)

    @pytest.mark.parametrize("n", [0, 1])
    def test_only_forward_positive_extents(self, n):
        decl = f"tensor<fp32, [{n}, 16]>"
        text = mil(f'        {decl} v = cast(dtype = string("fp32"), x = a)[name = string("v")];\n'
                   f'        {decl} out = sigmoid(x = v)[name = string("out")];\n', sig=f"{decl} a")
        ops, _, _ = fp.fold_program(text)
        assert ops[-1].args["x"] == ("a" if n else "v")

    @pytest.mark.parametrize("decl, view", [
        ("fp32, [2, 3]", 'cast(dtype = string("fp32"), x = a)'),
        ("fp16, [3, 2]", 'cast(dtype = string("fp16"), x = a)'),
        ("fp16, [2, 3]", 'cast(dtype = string("fp32"), x = a)'),
        ("fp16, [2, 3]", "cast(dtype = runtime, x = a)"),
        ("fp16, [2, 3]", "cast(dtype = other, x = a)"),
        ("fp16, [3, 2]", "reshape(shape = tensor<int32, [2]>([3, 2]), x = a)"),
        ("fp16, [2, 3]", "reshape(shape = tensor<int32, [2]>([3, 2]), x = a)"),
        ("fp16, [2, 3]", "reshape(shape = dynamic, x = a)"),
    ])
    def test_only_bypass_proven_identities(self, decl, view):
        text = mil('        string other = const()[name = string("other"), val = string("fp32")];\n'
                   f'        tensor<{decl}> v = {view}[name = string("v")];\n'
                   f'        tensor<{decl}> out = relu(x = v)[name = string("out")];\n',
                   sig="tensor<fp16, [2, 3]> a, tensor<int32, [2]> dynamic, string runtime")
        ops, _, _ = fp.fold_program(text)
        assert names(ops)[-2:] == ["v", "out"] and ops[-1].args["x"] == "v"


class TestMatmulAbsorb:
    BODY = ("        tensor<int32, [2]> p = const()[name = string(\"p\"), "
            "val = tensor<int32, [2]>([1, 0])];\n"
            "        tensor<fp16, [3, 2]> t = transpose(perm = p, x = a)[name = string(\"t\")];\n"
            "        tensor<fp16, [2, 2]> y = const()[name = string(\"y\"), "
            "val = tensor<fp16, [2, 2]>([1.0, 0.0, 0.0, 1.0])];\n"
            "        tensor<fp16, [3, 2]> out = matmul(transpose_x = bool(false), "
            "transpose_y = bool(false), x = t, y = y)[name = string(\"out\")];\n")

    def test_flag_flip_removes_transpose(self):
        ops, _, rep = fp.fold_program(mil(self.BODY))
        assert rep["matmul_flags_absorbed"] == 1
        assert "transpose" not in kinds(ops)
        mm = next(o for o in ops if o.name == "out")
        assert mm.args["x"] == "a" and mm.args["transpose_x"] == "bool(true)"

    def test_absorb_parity(self):
        fold_with_parity(mil(self.BODY))

    @pytest.mark.parametrize("arg", ["x", "y"])
    @pytest.mark.parametrize("flag_value", [None, False, True])
    def test_default_and_const_var_flags_preserve_matmul(self, arg, flag_value):
        # Non-square operands distinguish a real transpose from a dropped flag.
        t_h, t_w = (2, 3) if flag_value else (3, 2)
        if arg == "x":
            other_dims, out_dims = [t_w, 4], [t_h, 4]
            x, y = "t", "b"
        else:
            other_dims, out_dims = [4, t_h], [4, t_w]
            x, y = "b", "t"
        flag = "" if flag_value is None else f"transpose_{arg} = flag, "
        const = "" if flag_value is None else (
            f'        bool flag = const()[name = string("flag"), val = bool({str(flag_value).lower()})];\n')
        text = mil(
            '        tensor<int32, [2]> p = const()[name = string("p"), '
            'val = tensor<int32, [2]>([1, 0])];\n'
            + const
            + '        tensor<fp16, [3, 2]> t = transpose(perm = p, x = a)[name = string("t")];\n'
            + f'        tensor<fp16, {out_dims}> out = matmul({flag}x = {x}, y = {y})'
            '[name = string("out")];\n',
            sig=f"tensor<fp16, [2, 3]> a, tensor<fp16, {other_dims}> b")
        ops, rets, rep = fp.fold_program(text)
        assert rep["matmul_flags_absorbed"] == 1
        assert "transpose" not in kinds(ops) and "flag" not in names(ops)
        out = next(o for o in ops if o.name == "out")
        assert out.args[arg] == "a"
        assert out.args[f"transpose_{arg}"] == ("bool(false)" if flag_value else "bool(true)")
        folded = fp.emit_text(ops, rets, fp.split_text(text)[0])
        assert fp.parity_check(text, folded)["out"] == 0.0

    def test_runtime_flag_does_not_absorb(self):
        body = self.BODY.replace("transpose_x = bool(false)", "transpose_x = runtime")
        ops, _, rep = fp.fold_program(mil(body, sig="tensor<fp16, [2, 3]> a, bool runtime"))
        assert rep["matmul_flags_absorbed"] == 0
        out = next(o for o in ops if o.name == "out")
        assert out.args["x"] == "t" and out.args["transpose_x"] == "runtime"

    def test_rank_one_with_unresolved_perm_does_not_absorb(self):
        text = mil(
            '        tensor<fp16, [2]> t = transpose(perm = p, x = a)[name = string("t")];\n'
            '        tensor<fp16, [3]> out = matmul(x = t, y = b)[name = string("out")];\n',
            sig="tensor<fp16, [2]> a, tensor<fp16, [2, 3]> b, tensor<int32, [1]> p")
        ops, _, rep = fp.fold_program(text)
        assert rep["matmul_flags_absorbed"] == 0
        assert next(o for o in ops if o.name == "out").args["x"] == "t"

    def test_non_lasttwo_perm_not_absorbed(self):
        body = ("        tensor<int32, [3]> p = const()[name = string(\"p\"), "
                "val = tensor<int32, [3]>([2, 0, 1])];\n"
                "        tensor<fp16, [4, 2, 3]> t = transpose(perm = p, x = c)[name = string(\"t\")];\n"
                "        tensor<fp16, [2, 3, 4]> c = const()[name = string(\"c\"), "
                "val = tensor<fp16, [2, 3, 4]>([" + ", ".join("1.0" for _ in range(24)) + "])];\n"
                "        tensor<fp16, [4, 2, 1]> y = const()[name = string(\"y\"), "
                "val = tensor<fp16, [4, 2, 1]>([" + ", ".join("1.0" for _ in range(8)) + "])];\n"
                "        tensor<fp16, [4, 3, 1]> out = matmul(transpose_x = bool(false), "
                "transpose_y = bool(false), x = t, y = y)[name = string(\"out\")];\n")
        ops, _, rep = fp.fold_program(mil(body, sig="", ret="out"))
        # perm [2,0,1] moves axis 0 - the flag only swaps the last two, so no absorb
        assert rep["matmul_flags_absorbed"] == 0 or "transpose" in kinds(ops)


class TestElementwisePush:
    BODY = ("        tensor<int32, [2]> p = const()[name = string(\"p\"), "
            "val = tensor<int32, [2]>([1, 0])];\n"
            "        tensor<fp16, [3, 2]> ta = transpose(perm = p, x = a)[name = string(\"ta\")];\n"
            "        tensor<fp16, [3, 2]> tb = transpose(perm = p, x = b)[name = string(\"tb\")];\n"
            "        tensor<fp16, [3, 2]> out = add(x = ta, y = tb)[name = string(\"out\")];\n")

    def test_two_transposes_become_one(self):
        ops, _, rep = fp.fold_program(mil(self.BODY))
        assert rep["elementwise_pushed"] == 1
        ts = [o for o in ops if o.kind == "transpose"]
        assert len(ts) == 1 and ts[0].name == "out"
        ew = next(o for o in ops if o.name == "out_ew")
        assert ew.args["x"] == "a" and ew.args["y"] == "b"
        assert ew.dims == [2, 3]

    def test_pushed_parity(self):
        fold_with_parity(mil(self.BODY))

    def test_push_uses_broadcast_shape_and_fresh_name(self):
        text = mil(
            '        tensor<int32, [3]> p = const()[name = string("out_ew"), '
            'val = tensor<int32, [3]>([2, 0, 1])];\n'
            '        tensor<fp16, [3, 2, 1]> ta = transpose(perm = p, x = a)[name = string("ta")];\n'
            '        tensor<fp16, [3, 1, 4]> tb = transpose(perm = p, x = b)[name = string("tb")];\n'
            '        tensor<fp16, [3, 2, 4]> out = sub(x = ta, y = tb)[name = string("out")];\n',
            sig="tensor<fp16, [2, 1, 3]> a, tensor<fp16, [1, 4, 3]> b, tensor<fp16, [1]> out_ew_1")
        ops, rets, rep = fp.fold_program(text)
        assert rep["elementwise_pushed"] == 1
        inner = next(o for o in ops if o.kind == "sub")
        out = next(o for o in ops if o.name == "out")
        assert inner.name == "out_ew_2" and inner.attrs == 'name = string("out_ew_2")'
        assert inner.dims == [2, 4, 3]
        assert inner.args == {"x": "a", "y": "b"}
        assert out.kind == "transpose" and out.args["x"] == inner.name
        assert out.dims == [3, 2, 4] and out.attrs == 'name = string("out")'
        folded = fp.emit_text(ops, rets, fp.split_text(text)[0])
        reparsed, _ = fp.parse_ops(folded)
        assert [o.dims for o in reparsed if o.kind in {"sub", "transpose"}] == [[2, 4, 3], [3, 2, 4]]
        assert fp.parity_check(text, folded)["out"] == 0.0

    def test_mixed_perms_not_pushed(self):
        body = ("        tensor<int32, [3]> p = const()[name = string(\"p\"), "
                "val = tensor<int32, [3]>([0, 2, 1])];\n"
                "        tensor<int32, [3]> q = const()[name = string(\"q\"), "
                "val = tensor<int32, [3]>([1, 0, 2])];\n"
                "        tensor<fp16, [2, 4, 3]> ta = transpose(perm = p, x = a3)[name = string(\"ta\")];\n"
                "        tensor<fp16, [2, 4, 3]> tb = transpose(perm = q, x = b3)[name = string(\"tb\")];\n"
                "        tensor<fp16, [2, 4, 3]> out = mul(x = ta, y = tb)[name = string(\"out\")];\n")
        ops, _, rep = fp.fold_program(mil(
            body, sig="tensor<fp16, [2, 3, 4]> a3, tensor<fp16, [4, 2, 3]> b3"))
        assert rep["elementwise_pushed"] == 0


class TestDce:
    def test_unconsumed_op_dropped(self):
        body = ("        tensor<fp16, [2, 3]> dead = sub(x = a, y = b)[name = string(\"dead\")];\n"
                "        tensor<fp16, [2, 3]> out = add(x = a, y = b)[name = string(\"out\")];\n")
        ops, _, rep = fp.fold_program(mil(body))
        assert rep["dce_removed"] == 1
        assert "dead" not in names(ops)

    def test_meta_operands_kept_alive(self):
        # the axes const feeds reduce_l2_norm through a non-data arg; dce must not drop it
        body = ("        tensor<int32, [1]> ax = const()[name = string(\"ax\"), "
                "val = tensor<int32, [1]>([1])];\n"
                "        bool kd = const()[name = string(\"kd\"), val = bool(true)];\n"
                "        tensor<fp16, [2, 1]> out = reduce_l2_norm(axes = ax, keep_dims = kd, x = a)"
                "[name = string(\"out\")];\n")
        ops, _, rep = fp.fold_program(mil(body, sig="tensor<fp16, [2, 3]> a"))
        assert {o.name for o in ops} >= {"ax", "kd", "out"}


class TestReturnRebinding:
    # a return name whose producer is eliminated must stay bound, or the
    # program's output port loses its value
    def test_aliased_return_rebound_as_cast(self):
        body = ("        tensor<int32, [2]> p = const()[name = string(\"p\"), "
                "val = tensor<int32, [2]>([0, 1])];\n"
                "        tensor<fp16, [2, 3]> out = transpose(perm = p, x = a)[name = string(\"out\")];\n")
        ops, rets, rep = fp.fold_program(mil(body, ret="out"))
        assert rep.get("returns_rebound") == 1
        out = next(o for o in ops if o.name == "out")
        assert out.kind == "cast" and out.args["x"] == "a"
        text2 = fp.emit_text(ops, rets, fp.split_text(mil(body, ret="out"))[0])
        assert fp.parity_check(mil(body, ret="out"), text2)["out"] == 0.0


class TestFixturePrograms:
    @pytest.mark.parametrize("name", ["fused.mil", "readout-mlp-input.mil", "state-block.mil"])
    def test_fold_parity_on_real_programs(self, name):
        path = ROOT / "tests" / "fixtures" / "hwx-fold" / name
        text = path.read_text()
        ops, _, rep = fold_with_parity(text)
        assert rep["ops_after"] <= rep["ops_before"]
        if name != "state-block.mil":
            # The beta and decay projections are already [1, 16].
            beta, decay = ("t56", "t62") if name == "fused.mil" else ("t39", "t45")
            assert {beta, decay, beta + "_sh", decay + "_sh"}.isdisjoint(names(ops))


class TestCli:
    def test_main_writes_mil_and_report(self, tmp_path):
        src = tmp_path / "m.mil"
        src.write_text(mil("        tensor<fp16, [2, 3]> out = add(x = a, y = b)[name = string(\"out\")];\n"))
        out = tmp_path / "o.mil"
        rep = tmp_path / "r.json"
        assert fp.main([str(src), "-o", str(out), "--report", str(rep), "--parity"]) == 0
        import json
        r = json.loads(rep.read_text())
        assert r["schema"] == "mil-fold-prepass/1" and r["parity_ok"] is True
        ops2, _ = ops_of(out.read_text())
        assert names(ops2) == ["out"]


class TestSinglePassCascade:
    def test_const_chain_folds_in_one_pass_and_preserves_parity(self):
        lines = [
            '        tensor<fp16, [2, 2]> c0 = const()[name = string("c0"), '
            'val = tensor<fp16, [2, 2]>([1.0, 2.0, 3.0, 4.0])];\n',
            '        tensor<fp16, [2, 2]> step = const()[name = string("step"), '
            'val = tensor<fp16, [2, 2]>([0.5, 0.5, 0.5, 0.5])];\n',
        ]
        prev = "c0"
        for i in range(1, 12):
            cur = f"c{i}"
            lines.append(f'        tensor<fp16, [2, 2]> {cur} = add(x = {prev}, y = step)[name = string("{cur}")];\n')
            prev = cur
        lines.append(f'        tensor<fp16, [2, 2]> out = mul(x = {prev}, y = a)[name = string("out")];\n')
        text = mil("".join(lines), sig="tensor<fp16, [2, 2]> a")
        ops, _ = fp.parse_ops(text)
        cenv = fp.eval_literal_consts(ops)
        assert fp.pass_const_fold(ops, ["out"], 8192, cenv) == 11
        folded, rets, rep = fp.fold_program(text)
        assert rep["folded_consts"] == 11
        emitted = fp.emit_text(folded, rets, fp.split_text(text)[0])
        assert fp.parity_check(text, emitted)["out"] == 0.0

    def test_blobfile_weights_stay_unfolded_alongside_inline_consts(self):
        body = (
            '        tensor<fp16, [2, 3]> w = const()[name = string("w"), '
            'val = BLOBFILE(path = string("@model_path/weights/weight.bin"), offset = uint64(64))];\n'
            '        tensor<fp16, [2, 3]> c1 = const()[name = string("c1"), '
            'val = tensor<fp16, [2, 3]>([1.0, 1.0, 1.0, 1.0, 1.0, 1.0])];\n'
            '        tensor<fp16, [2, 3]> c2 = add(x = c1, y = c1)[name = string("c2")];\n'
            '        tensor<fp16, [2, 3]> tmp = mul(x = a, y = w)[name = string("tmp")];\n'
            '        tensor<fp16, [2, 3]> out = add(x = tmp, y = c2)[name = string("out")];\n'
        )
        text = mil(body, sig="tensor<fp16, [2, 3]> a")
        ops, rets, rep = fp.fold_program(text)
        assert rep["folded_consts"] == 1
        assert next(o for o in ops if o.name == "w").const_val is None
        emitted = fp.emit_text(ops, rets, fp.split_text(text)[0])
        assert fp.parity_check(text, emitted)["out"] == 0.0

