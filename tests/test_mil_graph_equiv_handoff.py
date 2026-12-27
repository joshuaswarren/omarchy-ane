"""A fused graph cannot stand in for a chain with an impossible handoff."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mil_graph_equiv import MilError, compare, main, parse_mil


FIRST = """program(1.3)
{
    func main<ios18>(tensor<fp16, [2, 4]> a) {
        tensor<fp16, [2, 4]> handoff = identity(x = a)[];
        tensor<fp16, [2, 4]> state = relu(x = a)[];
    } -> (handoff, state);
}
"""
SECOND = """program(1.3)
{
    func main<ios18>(tensor<fp16, [2, 4]> incoming) {
        tensor<int32, [2]> result = shape(x = incoming)[];
    } -> (result);
}
"""
FUSED = FIRST.replace(
    "    } -> (handoff, state);",
    "        tensor<int32, [2]> result = shape(x = handoff)[];\n"
    "    } -> (result, state);",
)

LINK = ("incoming", "handoff")
LANES = {"fused": {"a": "input"}, "first": {"a": "input"}}
OUTS = {
    "fused": {"result": "value", "state": "state"},
    "first": {"handoff": "transfer", "state": "state"},
    "second": {"result": "value"},
}


def _compare(first=FIRST, second=SECOND):
    return compare(parse_mil(FUSED), parse_mil(first), parse_mil(second), LINK, LANES, OUTS)


def test_exported_handoff_accepts_equivalent_type_whitespace():
    second = SECOND.replace("fp16, [2, 4]", "fp16,[2,4]")
    report = _compare(second=second)
    assert report["equal"]
    assert report["outputs"] == {"value": True, "state": True}


def test_internal_node_cannot_be_linked_as_a_stage_output():
    first = FIRST.replace("(handoff, state);", "(state);")
    with pytest.raises(MilError, match=r"handoff.*not an output of the first program"):
        _compare(first=first)


@pytest.mark.parametrize("other_type", ["fp32, [2, 4]", "fp16, [4, 2]"])
def test_handoff_must_match_dtype_and_shape_even_at_same_element_count(other_type):
    second = SECOND.replace("fp16, [2, 4]", other_type)
    with pytest.raises(MilError, match=r"link type mismatch.*handoff.*incoming"):
        _compare(second=second)


def test_cli_refuses_an_invalid_handoff_instead_of_printing_equal(tmp_path, capsys):
    second = SECOND.replace("fp16, [2, 4]", "fp16, [4, 2]")
    paths = [tmp_path / name for name in ("fused.mil", "first.mil", "second.mil")]
    for path, text in zip(paths, (FUSED, FIRST, second)):
        path.write_text(text)
    assert main([*map(str, paths), "--link", "incoming=handoff",
                 "--out-fused", "result=value,state=state", "--out-first", "state=state",
                 "--out-second", "result=value"]) == 2
    stdout, stderr = capsys.readouterr()
    assert "EQUAL" not in stdout
    assert "link type mismatch" in stderr
    assert "fp16, [2, 4]" in stderr and "fp16, [4, 2]" in stderr
