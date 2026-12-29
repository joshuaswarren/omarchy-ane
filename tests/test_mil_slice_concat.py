#!/usr/bin/env python3
"""Static routing keeps output bytes and live uses while eliminating tensor ops."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import mil_eval
import mil_fold_prepass as candidate
from mil_slice_concat_ab import assert_bit_parity, index, mil, op_counts, ref_program, routing_graph


def fold(text):
    ops, returns, report = candidate.fold_program(text)
    return candidate.emit_text(ops, returns, candidate.split_text(text)[0]), report


def check_parity(text, folded, inputs):
    assert_bit_parity(*(mil_eval.run_mil(ref_program(t, inputs), inputs) for t in (text, folded)))


def select_graph(begin, size, *, x_extent=4, y_extent=3, width=2, keep_bank=False, interleave="bool(false)"):
    body = [
        index("begin", [0, begin]), index("size", [2, size]),
        (f'tensor<fp16, [2, {x_extent + y_extent}]> bank = concat(axis = int32(-1), '
         f'interleave = {interleave}, values = (x, y))[name = string("bank")];'),
        (f'tensor<fp16, [2, {width}]> out = slice_by_size(begin = begin, size = size, x = bank)'
         '[name = string("out")];'),
    ]
    text = mil(body, f"tensor<fp16, [2, {x_extent}]> x, tensor<fp16, [2, {y_extent}]> y",
               ("out", "bank") if keep_bank else ("out",))
    inputs = {"x": np.arange(2*x_extent, dtype=np.float64).reshape(2, x_extent),
              "y": -np.arange(2*y_extent, dtype=np.float64).reshape(2, y_extent)}
    return text, inputs


@pytest.mark.parametrize("begin,size,width,lane", [(0, 2, 2, "x"), (4, 2, 2, "y"), (-2, -1, 2, "y")])
def test_slice_of_concat_selects_one_lane(begin, size, width, lane):
    text, inputs = select_graph(begin, size, width=width)
    folded, report = fold(text)
    assert report["slices_routed"] == 1
    ops, returns = candidate.parse_ops(folded)
    assert returns == ["out"]
    assert ops[-1].args["x"] == lane
    assert op_counts(folded)["non_const_ops"] == 1
    check_parity(text, folded, inputs)


@pytest.mark.parametrize("width,kind", [(128, "sub"), (256, "mul")])
def test_whole_lanes_lower_to_one_binary_op(width, kind):
    # DeltaNet residual v - kS, or the x * cos term of partial RoPE.
    ty = f"tensor<fp16, [1, {width}, 1, 1]>"
    text = mil([
        index("start", [0, 0, 0, 0]), index("last", [0, -width, 0, 0]),
        index("size", [1, width, 1, 1]), index("rest", [-1] * 4),
        (f'tensor<fp16, [1, {2*width}, 1, 1]> bank = concat(axis = int32(1), '
         'interleave = bool(false), values = (a, b))[name = string("bank")];'),
        f'{ty} x = slice_by_size(begin = start, size = size, x = bank)[name = string("x")];',
        f'{ty} y = slice_by_size(begin = last, size = rest, x = bank)[name = string("y")];',
        f'{ty} out = {kind}(x = x, y = y)[name = string("out")];',
    ], f"{ty} a, {ty} b", ("out",))
    folded, _ = fold(text)
    assert op_counts(folded)["by_kind"] == {kind: 1}
    a = np.arange(width, dtype=np.float64).reshape(1, width, 1, 1)
    check_parity(text, folded, {"a": a, "b": 1 - a})


@pytest.mark.parametrize("width", [2, 3])
def test_only_whole_lanes_bypass_a_shared_slice(width):
    text, inputs = select_graph(4, width, width=width)
    text = text.replace("    } -> (out);", f"""
        tensor<fp16, [2, {width}]> z = add(x = out, y = out)[name = string("z")];
    }} -> (out, z);""")
    folded, _ = fold(text)
    ops, returns = candidate.parse_ops(folded)
    assert returns == ["out", "z"]
    source = "y" if width == 3 else "out"
    assert ops[-1].args == {"x": source, "y": source}
    check_parity(text, folded, inputs)


def test_shared_concat_is_not_deleted():
    text, inputs = select_graph(4, -1, width=3, keep_bank=True)
    folded, report = fold(text)
    assert report["slices_routed"] == 1
    assert op_counts(folded)["by_kind"]["concat"] == 1
    check_parity(text, folded, inputs)


def test_slice_that_spans_two_lanes_stays():
    text, inputs = select_graph(3, 2)
    folded, report = fold(text)
    assert report["slices_routed"] == 0
    assert op_counts(folded)["non_const_ops"] == 2
    check_parity(text, folded, inputs)


@pytest.mark.parametrize("flag", ["bool(true)", "runtime_flag"])
def test_interleaved_or_runtime_layout_stays(flag):
    text, _ = select_graph(4, 2, interleave=flag)
    text = text.replace("]> y) {", "]> y, bool runtime_flag) {")
    folded, report = fold(text)
    assert report["slices_routed"] == 0
    assert op_counts(folded)["non_const_ops"] == 2


def test_dynamic_slice_begin_stays():
    text, _ = select_graph(4, 2)
    text = text.replace("]> y) {", "]> y, tensor<int32, [2]> dynamic_begin) {").replace(
        "begin = begin", "begin = dynamic_begin")
    _, report = fold(text)
    assert report["slices_routed"] == 0


@pytest.mark.parametrize("second,joined", [(2, True), (1, False), (3, False), (0, False)])
def test_join_only_adjacent_windows_with_shared_first_tile(second, joined):
    body = [
        index("b0", [1, 0]), index("b1", [1, second]), index("sz", [2, 2]),
        ('tensor<fp16, [2, 2]> fp16_tile = slice_by_size(begin = b0, size = sz, x = src)'
         '[name = string("fp16_tile")];'),
        'tensor<fp16, [2, 2]> t1 = slice_by_size(begin = b1, size = sz, x = src)[name = string("t1")];',
        ('tensor<fp16, [2, 4]> out = concat(axis = int32(1), interleave = bool(false), '
         'values = (fp16_tile, t1))[name = string("out")];'),
    ]
    text = mil(body, "tensor<fp16, [3, 6]> src", ("out", "fp16_tile"))
    folded, report = fold(text)
    assert report["adjacent_slices_joined"] == joined
    assert op_counts(folded)["non_const_ops"] == (2 if joined else 3)
    check_parity(text, folded, {"src": -np.arange(18., dtype=np.float64).reshape(3, 6)})


def test_dce_keeps_typed_prefix_ssa_in_unfused_concat():
    body = [
        'tensor<fp16, [2, 2]> fp16_x = add(x = x, y = x)[name = string("fp16_x")];',
        ('tensor<fp16, [2, 4]> out = concat(axis = int32(1), interleave = bool(false), '
         'values = (fp16_x, x))[name = string("out")];'),
    ]
    text = mil(body, "tensor<fp16, [2, 2]> x", ("out",))
    folded, _ = fold(text)
    assert op_counts(folded)["non_const_ops"] == 2
    check_parity(text, folded, {"x": np.arange(4., dtype=np.float64).reshape(2, 2)})


def test_expert_routing_graph_count_and_bit_parity():
    text, inputs = routing_graph(groups=8, rows=4, width=5)
    folded, report = fold(text)
    assert report["slices_routed"] == report["adjacent_slices_joined"] == 8
    assert op_counts(text)["non_const_ops"] == 40
    assert op_counts(folded)["non_const_ops"] == 8
    assert "concat" not in op_counts(folded)["by_kind"]
    check_parity(text, folded, inputs)
