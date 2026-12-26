"""MIL fold validation must follow each named output back to its actual input lane."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mil_graph_equiv import compare, main, parse_mil


TENSOR = "tensor<fp16, [8]>"
LINK = ("incoming", "handoff")
LANES = {"fused": {"a": "q", "b": "k"}, "first": {"a": "q"}, "second": {"b": "k"}}
OUTS = {"fused": {"left_out": "left", "right_out": "right"},
        "second": {"left_out": "left", "right_out": "right"}}


def _mil(args, ops, outputs):
    signature = ", ".join(f"{TENSOR} {name}" for name in args)
    body = "".join(f"        {TENSOR} {name} = identity(x = {source})[];\n" for name, source in ops)
    return f"program(1.3)\n{{\n    func main<ios18>({signature}) {{\n{body}    }} -> ({', '.join(outputs)});\n}}\n"


def _branch(side, start, count):
    names = [start, *(f"{side}_{i}" for i in range(count - 1)), f"{side}_out"]
    return list(zip(names[1:], names[:-1]))


def _programs(depth, *, swapped=False):
    outputs = ("left_out", "right_out")
    # Each output is exactly `depth` ops from its original input. The left
    # path includes the handoff in FIRST; the right path is entirely SECOND.
    first = _mil(("a",), [("handoff", "a")], ("handoff",))
    second = _mil(("incoming", "b"), _branch("left", "incoming", depth - 1)
                  + _branch("right", "b", depth), outputs)
    left_input, right_input = ("b", "a") if swapped else ("a", "b")
    # The order of independent ops and arguments need not match the chain.
    fused = _mil(("b", "a"), _branch("right", right_input, depth)
                 + [("handoff", left_input)] + _branch("left", "handoff", depth - 1), outputs)
    return fused, first, second


@pytest.mark.parametrize("depth", [64, 65, 1100])
@pytest.mark.parametrize("swapped", [False, True])
def test_compare_checks_full_ancestry(depth, swapped):
    fused, first, second = map(parse_mil, _programs(depth, swapped=swapped))
    report = compare(fused, first, second, LINK, LANES, OUTS)
    assert report["fused_nodes"] == report["chain_nodes"] == 2 * depth
    # Swapping two otherwise identical paths leaves the node multiset intact.
    # The verdict must come from tracing the named outputs to their input lanes.
    assert report["labels_equal"]
    assert report["outputs"] == {"left": not swapped, "right": not swapped}
    assert report["equal"] == (not swapped)


def test_cli_uses_full_depth_for_its_exit_status(tmp_path, capsys):
    paths = [tmp_path / f"{side}.mil" for side in ("fused", "first", "second")]
    argv = [*map(str, paths), "--link", "incoming=handoff", "--lanes-fused", "a=q,b=k",
            "--lanes-first", "a=q", "--lanes-second", "b=k",
            "--out-fused", "left_out=left,right_out=right", "--out-second", "left_out=left,right_out=right"]
    for swapped, status, verdict in [(False, 0, "EQUAL"), (True, 1, "NOT EQUAL")]:
        for path, text in zip(paths, _programs(65, swapped=swapped)):
            path.write_text(text)
        assert main(argv) == status
        stdout, stderr = capsys.readouterr()
        assert stdout.splitlines()[-1] == verdict
        assert stderr == ""
