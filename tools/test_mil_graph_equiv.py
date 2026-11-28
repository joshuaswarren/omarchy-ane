#!/usr/bin/env python3
"""Self-test for tools/mil_graph_equiv.py pure functions.

parse_mil node/literal/ref extraction, WL label refinement, chain()
link rewiring and refusals, compare() multiset + output equality, pairs(),
and main() exit codes on staged programs. Host-run (no device).
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mil_graph_equiv", REPO / "tools/mil_graph_equiv.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

FIRST = """program(1.0)
{
    func main<ios16>(tensor<fp16, [2, 2]> x, tensor<fp16, [2, 2]> c) {
        tensor<fp16, [2, 2]> y = add(x = x, y = c)[];
    } -> (y);
}
"""
SECOND = """program(1.0)
{
    func main<ios16>(tensor<fp16, [2, 2]> y2, tensor<fp16, [2, 2]> d) {
        tensor<fp16, [2, 2]> z = mul(x = y2, y = d)[];
    } -> (z);
}
"""
FUSED = """program(1.0)
{
    func main<ios16>(tensor<fp16, [2, 2]> x, tensor<fp16, [2, 2]> c, tensor<fp16, [2, 2]> d) {
        tensor<fp16, [2, 2]> y = add(x = x, y = c)[];
        tensor<fp16, [2, 2]> z = mul(x = y, y = d)[];
    } -> (z);
}
"""
FUSED_DIFF = FUSED.replace("z = mul", "z = sub")

LANES = {"fused": {"x": "x", "c": "c", "d": "d"},
         "first": {"x": "x", "c": "c"}, "second": {"y2": "y", "d": "d"}}
OUTS = {"fused": {"z": "h"}, "first": {"y": "mid"}, "second": {"z": "h"}}


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    p = g.parse_mil(FUSED)
    check("parse args", [a[0] for a in p["args"]] == ["x", "c", "d"])
    check("parse arg types", p["args"][0][1] == "fp16, [2, 2]")
    check("parse outputs", p["outputs"] == ["z"])
    op, kind, lits, refs = p["nodes"]["z"]
    check("parse node", op == "mul" and kind == "fp16, [2, 2]")
    check("parse refs", refs == (("x", "y"), ("y", "d")))
    op2, _, lits2, refs2 = p["nodes"]["y"]
    check("parse add node", op2 == "add" and refs2 == (("x", "x"), ("y", "c")))

    with_attrs = FUSED.replace("[];", '[name = string("mul1"), offset = uint64(4096)];')
    p2 = g.parse_mil(with_attrs)
    attrs = dict(p2["nodes"]["z"][2])["attrs"]
    check("attrs normalized", "string(" not in attrs and "uint64" not in attrs)

    tup = """program(1.0)
{
    func main<ios16>(tensor<fp16, [1]> a, tensor<fp16, [1]> b) {
        tensor<fp16, [2]> c = concat(values = (a, b), axis = int32(0))[];
    } -> (c);
}
"""
    pc = g.parse_mil(tup)
    check("tuple refs positional", pc["nodes"]["c"][3] == (("values#0", "a"), ("values#1", "b")))
    check("tuple axis literal", ("axis", "int32(0)") in pc["nodes"]["c"][2])

    for bad in ("program(1.0){}", "func main<ios16>() {\n} -> (y);\n"):
        try:
            g.parse_mil(bad)
            check("parse refuse", False)
        except g.MilError:
            check("parse refuse", True)
            break

    labels = g.label(p["nodes"], p["args"], LANES["fused"])
    check("arg label", labels["x"] == "arg:x:fp16, [2, 2]")
    check("node labels differ", labels["y"] != labels["z"])
    check("label stable", g.label(p["nodes"], p["args"], LANES["fused"]) == labels)

    f1, f2 = g.parse_mil(FIRST), g.parse_mil(SECOND)
    nodes, args, lanes = g.chain(f1, f2, "y2", "y", LANES["first"], LANES["second"])
    check("chain nodes", set(nodes) == {"A_y", "B_z"})
    check("chain rewired ref", ("x", "A_y") in nodes["B_z"][3])
    check("chain args", {a[0] for a in args} == {"A_x", "A_c", "B_d"})
    check("chain lanes", lanes["A_x"] == "x" and lanes["B_d"] == "d"
          and "B_y2" not in lanes)
    for lnk in (("nope", "y"), ("y2", "nope")):
        try:
            g.chain(f1, f2, *lnk, LANES["first"], LANES["second"])
            check(f"chain refuse {lnk}", False)
        except g.MilError:
            check(f"chain refuse {lnk}", True)

    rep = g.compare(g.parse_mil(FUSED), f1, f2, ("y2", "y"), LANES, OUTS)
    check("compare equal", rep["equal"] is True and rep["labels_equal"] is True
          and rep["outputs_equal"] is True and rep["outputs"] == {"h": True})
    rep2 = g.compare(g.parse_mil(FUSED_DIFF), f1, f2, ("y2", "y"), LANES, OUTS)
    check("compare differ", rep2["equal"] is False and rep2["labels_equal"] is False)

    check("pairs", g.pairs("a=1,b=2, c = 3") == {"a": "1", "b": "2", "c": "3"})
    check("pairs empty", g.pairs("") == {} and g.pairs(None) == {})

    with tempfile.TemporaryDirectory() as tmp:
        for name, text in (("fused", FUSED), ("first", FIRST), ("second", SECOND)):
            Path(tmp, f"{name}.mil").write_text(text)
        base = [str(Path(tmp, f"{s}.mil")) for s in ("fused", "first", "second")]
        rc = g.main(base + ["--link", "y2=y", "--lanes-fused", "x=x,c=c,d=d",
                            "--lanes-first", "x=x,c=c", "--lanes-second", "y2=y,d=d",
                            "--out-fused", "z=h", "--out-second", "z=h",
                            "--out-first", "y=mid"])
        check("main equal rc0", rc == 0)
        Path(tmp, "fused.mil").write_text(FUSED_DIFF)
        check("main differ rc1", g.main(base + ["--link", "y2=y",
                            "--lanes-fused", "x=x,c=c,d=d", "--lanes-first", "x=x,c=c",
                            "--lanes-second", "y2=y,d=d", "--out-fused", "z=h",
                            "--out-second", "z=h", "--out-first", "y=mid"]) == 1)
        Path(tmp, "fused.mil").write_text("garbage")
        check("main bad rc2", g.main(base + ["--link", "y2=y"]) == 2)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
