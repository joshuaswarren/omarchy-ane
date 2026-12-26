"""Constant-mode pad/crop proof: validate the rewrite and exact output bytes."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import mil_eval
import mil_fold_prepass as fold
from mil_slice_concat_ab import assert_bit_parity, index, mil, optimize, ref_program


def graph(dims, pad, begin, size, padded_dims, out_dims, *, mode="constant", share=False,
          dynamic=False, extra_signature=""):
    return mil([
        index("p", pad), index("b", begin), index("s", size),
        f'string m = const()[name = string("m"), val = string("{mode}")];',
        'fp16 fill = const()[name = string("fill"), val = fp16(-0.0)];',
        (f'tensor<fp16, {padded_dims}> wide = pad(x = x, pad = p, mode = m, constant_val = fill)'
         '[name = string("wide")];'),
        (f'tensor<fp16, {out_dims}> out = slice_by_size(x = wide, begin = {"where" if dynamic else "b"}, size = s)'
         '[name = string("out")];'),
    ], f"tensor<fp16, {dims}> x" + (f", tensor<int32, [{len(dims)}]> where" if dynamic else "")
        + extra_signature, ["wide", "out"] if share else ["out"])


def compare(text, inputs):
    after, report = optimize(fold, text)
    old, new = (mil_eval.run_mil(ref_program(t, inputs), inputs) for t in (text, after))
    assert_bit_parity(old, new)
    return fold.parse_ops(after)[0], report, new["out"]


def test_interior_negative_begin_eliminates_pad_and_preserves_signed_bits():
    text = graph([2, 4], [2, 3], [0, -6], [2, 2], [2, 9], [2, 2],
                 extra_signature=", tensor<int32, [2]> out_crop_begin")
    x = np.array([[0, -0.0, np.nan, 1], [3, -2, 4, 0]], dtype=np.float64)
    ops, report, result = compare(text, {"x": x, "out_crop_begin": np.zeros(2)})
    sliced = next(op for op in ops if op.name == "out")
    assert sliced.kind == "slice_by_size" and sliced.args["x"] == "x"
    assert sliced.args["begin"] != "out_crop_begin"
    assert not any(op.kind == "pad" for op in ops)
    assert report["pads_bypassed"] == 1 and report["pad_elements_elided"] == 18
    assert result.tobytes() == x[:, 1:3].tobytes()


def test_crop_preserving_a_halo_slices_then_pads_the_small_result():
    text = graph([3, 4], [2, 1, 1, 3], [1, 2], [4, 5], [6, 8], [4, 5])
    x = np.arange(12, dtype=np.float64).reshape(3, 4)
    ops, report, result = compare(text, {"x": x})
    assert [(o.kind, o.dims) for o in ops if o.kind != "const"] == [
        ("slice_by_size", [3, 3]), ("pad", [4, 5])]
    assert report["pads_trimmed"] == 1 and report["pad_elements_elided"] == 48 - 20
    assert result.tobytes() == np.pad(x, [(2, 1), (1, 3)], constant_values=-0.0)[1:5, 2:7].tobytes()


def test_size_minus_one_can_repad_original_without_an_extra_slice():
    text = graph([2, 4], [2, 3], [0, 2], [2, -1], [2, 9], [2, 7])
    x = np.arange(8, dtype=np.float64).reshape(2, 4)
    ops, report, _ = compare(text, {"x": x})
    assert [o.kind for o in ops if o.kind != "const"] == ["pad"]
    assert report["pads_trimmed"] == 1


@pytest.mark.parametrize("mode,share,dynamic,begin", [
    ("reflect", False, False, [0, 2]), ("replicate", False, False, [0, 2]),
    ("constant", True, False, [0, 2]), ("constant", False, True, [0, 2]),
    ("constant", False, False, [0, 0]),  # all halo
])
def test_nonqualifying_pad_is_preserved(mode, share, dynamic, begin):
    text = graph([2, 4], [2, 3], begin, [2, 2], [2, 9], [2, 2],
                 mode=mode, share=share, dynamic=dynamic)
    inputs = {"x": np.arange(8, dtype=np.float64).reshape(2, 4)}
    if dynamic:
        inputs["where"] = np.asarray(begin)
    ops, report, _ = compare(text, inputs)
    assert [o.name for o in ops if o.kind == "pad"] == ["wide"]
    assert report["pads_bypassed"] == report["pads_trimmed"] == 0
