"""Host reference for MIL slice_by_size with end-relative begins."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mil_eval import parse_mil, run_mil, run_op


@pytest.mark.parametrize(("begin", "size", "expected"), [
    (-1, 1, [4]),           # begin + size equals zero before normalization
    (-3, 3, [2, 3, 4]),
    (-4, 2, [1, 2]),       # stays in the interior
    (-5, 5, [0, 1, 2, 3, 4]),
    (-2, -1, [3, 4]),      # MIL's to-end sentinel
    (2, 2, [2, 3]),
    (1, -1, [1, 2, 3, 4]),
])
def test_slice_size_is_relative_to_the_normalized_begin(begin, size, expected):
    actual = run_op("slice_by_size", {"x": np.arange(5), "begin": [begin], "size": [size]})
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize(("begin", "size"), [([-1], [1, 1]), ([-1, 0], [1])])
def test_slice_requires_one_start_and_size_per_axis(begin, size):
    with pytest.raises(ValueError, match="one begin and size per input axis"):
        run_op("slice_by_size", {"x": np.zeros((2, 3)), "begin": begin, "size": size})


def test_negative_begin_must_not_wrap_twice():
    with pytest.raises(ValueError, match="begin.*axis 0"):
        run_op("slice_by_size", {"x": np.arange(5), "begin": [-6], "size": [1]})


def test_staged_mil_slice_normalizes_each_axis_independently(tmp_path):
    program = tmp_path / "model.mil"
    (tmp_path / "weights.bin").write_bytes(b"\0")
    program.write_text('''program(1.3) {
    func main<ios18>(tensor<fp16, [3, 4, 5]> x) {
        tensor<int32, [3]> begin = const()[val = tensor<int32, [3]>([-2, 1, -2])];
        tensor<int32, [3]> size = const()[val = tensor<int32, [3]>([2, 2, -1])];
        tensor<fp16, [2, 2, 2]> y = slice_by_size(x = x, begin = begin, size = size)[];
    } -> (y);
}
''')
    inputs = np.arange(60).reshape(3, 4, 5)
    got = run_mil(parse_mil(program), {"x": inputs})["y"]
    np.testing.assert_array_equal(got, inputs[1:3, 1:3, 3:5])
    assert got.dtype == np.float64
