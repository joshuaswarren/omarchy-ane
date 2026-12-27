#!/usr/bin/env python3
"""Host checks for tools/qwen_fold_layout.py. MIL files and probe.out
PORTMAP lines are fabricated; the chain_equivalent subprocess is left to
mil_graph_equiv's own tests (build() is driven with equiv=False)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import qwen_fold_layout as fl  # noqa: E402


def mil(tmp_path, name, ins, outs, assigns=None):
    """Write a minimal MIL file: main<ios16>(tensor ins) -> (outs).
    ins/outs: [(name, [dims])]. assigns: output decl lines for state shapes."""
    sig = ", ".join(f"tensor<fp16, [{','.join(map(str, s))}]> {n}" for n, s in ins)
    body = "".join(f"        tensor<fp16, [{','.join(map(str, s))}]> {n} = add(x = a, y = a)[];\n"
                   for n, s in (assigns or []))
    text = f"program(1.0)\n{{\n    func main<ios16>({sig}) {{\n{body}    }} -> ({', '.join(n for n, _ in outs)});\n}}\n"
    p = tmp_path / name
    p.write_text(text)
    return p


class TestSignature:
    def test_args_and_out_shapes(self, tmp_path):
        p = mil(tmp_path, "0-abc.mil", [("x", [1, 4]), ("w", [4, 4])],
                [("y", [1, 4])], assigns=[("y", [1, 4])])
        args, outs = fl.signature(p)
        assert args == [("x", [1, 4]), ("w", [4, 4])]
        assert outs == [("y", [1, 4])]

    def test_out_shape_from_arg(self, tmp_path):
        # output names an input: shape falls back to arg_shapes
        p = mil(tmp_path, "0-abc.mil", [("x", [2])], [("x", [2])])
        assert fl.signature(p)[1] == [("x", [2])]

    def test_no_main_refused(self, tmp_path):
        p = tmp_path / "bad.mil"
        p.write_text("nothing")
        with pytest.raises(ValueError, match="no main"):
            fl.signature(p)


def portmap(x=None, h=None, states=None, **ctx):
    pm = {"x": x or {}, "h": h or {}, "states": states or {}}
    pm.update(ctx)
    return pm


class TestEntryFromRecord:
    def test_lane_ctx_state_classification(self, tmp_path):
        m = mil(tmp_path, "0-x.mil",
                [("k", [8]), ("mask", [4]), ("s0", [8]), ("s1", [16])],
                [("o", [8]), ("so0", [8]), ("so1", [16])],
                assigns=[("o", [8]), ("so0", [8]), ("so1", [16])])
        pm = portmap(x={"k": "k"}, h={"o": "o"},
                     states={"s0": 0, "s1": 1}, mask="mask")
        e = fl.entry_from_record(pm, m)
        kinds = {s["port"]: s["kind"] for s in e["srcs"]}
        assert kinds == {"k": "lane", "mask": "ctx", "s0": "state_in", "s1": "state_in"}
        assert e["srcs"][2]["lane"] == "state0"
        assert e["dsts"] == [{"port": "o", "kind": "lane", "lane": "o", "shape": [8]}]
        # states paired by shape, in order
        assert e["states"] == [{"in_port": "s0", "in_shape": [8], "out_port": "so0", "out_shape": [8]},
                               {"in_port": "s1", "in_shape": [16], "out_port": "so1", "out_shape": [16]}]

    def test_unmapped_input_refused(self, tmp_path):
        m = mil(tmp_path, "0-x.mil", [("ghost", [4])], [("o", [4])],
                assigns=[("o", [4])])
        with pytest.raises(ValueError, match="no PORTMAP lane"):
            fl.entry_from_record(portmap(h={"o": "o"}), m)

    def test_state_without_output_refused(self, tmp_path):
        m = mil(tmp_path, "0-x.mil", [("s0", [8])], [("o", [8])],
                assigns=[("o", [8])])
        pm = portmap(h={"o": "o"}, states={"s0": 0})
        with pytest.raises(ValueError, match="no state output"):
            fl.entry_from_record(pm, m)

    def test_unclaimed_output_refused(self, tmp_path):
        m = mil(tmp_path, "0-x.mil", [("k", [8])], [("o", [8]), ("extra", [8])],
                assigns=[("o", [8]), ("extra", [8])])
        pm = portmap(x={"k": "k"}, h={"o": "o"})
        with pytest.raises(ValueError, match="neither lanes nor states"):
            fl.entry_from_record(pm, m)


class TestNorm:
    def test_order_free(self):
        a = {"srcs": [{"port": "b", "kind": "lane", "lane": "b", "shape": [1]},
                      {"port": "a", "kind": "lane", "lane": "a", "shape": [1]}],
             "dsts": [{"port": "o", "kind": "lane", "lane": "o", "shape": [1]}],
             "states": [], "group_start": True, "group_end": False}
        b = {"srcs": list(reversed(a["srcs"])), "dsts": a["dsts"],
             "states": [], "group_start": True, "group_end": False}
        assert fl.norm(a) == fl.norm(b)

    def test_state_lane_stripped(self):
        e = {"srcs": [{"port": "s", "kind": "state_in", "lane": "state0", "shape": [2]}],
             "dsts": [], "states": [{"in_port": "s", "in_shape": [2],
                                     "out_port": "so", "out_shape": [2]}],
             "group_start": False, "group_end": True}
        assert "state0" not in fl.norm(e)


class TestIsStateBlock:
    def test_yes(self):
        e = {"srcs": [{"kind": "lane", "lane": n} for n in ("beta", "gt", "k", "q", "v")],
             "dsts": [{"lane": "o"}]}
        assert fl.is_state_block(e)

    def test_missing_lane_no(self):
        e = {"srcs": [{"kind": "lane", "lane": n} for n in ("beta", "gt", "k", "q")],
             "dsts": [{"lane": "o"}]}
        assert not fl.is_state_block(e)


def stage_record(root, rid, mil_programs, portmaps_):
    """One record dir: <rid>/probe.out with PORTMAP lines, <rid>/mil/*.mil."""
    d = root / rid
    (d / "mil").mkdir(parents=True)
    with open(d / "probe.out", "w") as f:
        for i, pm in sorted(portmaps_.items()):
            f.write(f"PORTMAP {i} {json.dumps(pm)}\n")
    for i, (ins, outs, assigns) in mil_programs.items():
        mil(d / "mil", f"{i}-deadbeef{i}.mil", ins, outs, assigns)
    return d


class TestSelfCheck:
    def test_control_entries_rebuilt(self, tmp_path):
        prog = {"srcs": [{"port": "k", "kind": "lane", "lane": "k", "shape": [8]}],
                "dsts": [{"port": "o", "kind": "lane", "lane": "o", "shape": [8]}],
                "states": [], "group_start": False, "group_end": False}
        control = {"programs": [prog]}
        rec = stage_record(tmp_path, "control",
                           {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                           {0: portmap(x={"k": "k"}, h={"o": "o"})})
        assert fl.self_check(control, rec) == []

    def test_drift_reported(self, tmp_path):
        prog = {"srcs": [{"port": "k", "kind": "lane", "lane": "k", "shape": [8]}],
                "dsts": [{"port": "o", "kind": "lane", "lane": "o", "shape": [8]}],
                "states": [], "group_start": False, "group_end": False}
        rec = stage_record(tmp_path, "control",
                           {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                           {0: portmap(x={"k": "k"}, h={"q": "o"})})  # lane q instead of o
        bad = fl.self_check({"programs": [prog]}, rec)
        assert bad and "control 0" in bad[0]


class TestBuild:
    def control_manifest(self):
        progs = [{"srcs": [{"port": "k", "kind": "lane", "lane": "k", "shape": [8]}],
                  "dsts": [{"port": "o", "kind": "lane", "lane": "o", "shape": [8]}],
                  "states": [], "group_start": False, "group_end": False}]
        return {"programs": progs}

    def test_mismatch_flagged(self, tmp_path):
        control = self.control_manifest()
        stage_record(tmp_path, "control",
                     {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                     {0: portmap(x={"k": "k"}, h={"o": "o"})})
        stage_record(tmp_path, "lay1",
                     {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                     {0: portmap(x={"k": "k"}, h={"q": "o"})})  # lane q instead of o
        manifest, mapping, problems = fl.build(
            control, tmp_path / "control", tmp_path / "lay1", equiv=False)
        assert any("PORTMAP entry differs" in p for p in problems)

    def test_matching_layout_passes(self, tmp_path):
        control = self.control_manifest()
        stage_record(tmp_path, "control",
                     {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                     {0: portmap(x={"k": "k"}, h={"o": "o"})})
        # same mil hash (stage_record names both sides i-deadbeef0.mil) and
        # same portmap -> copied unchanged
        stage_record(tmp_path, "lay1",
                     {0: ([("k", [8])], [("o", [8])], [("o", [8])])},
                     {0: portmap(x={"k": "k"}, h={"o": "o"})})
        manifest, mapping, problems = fl.build(
            control, tmp_path / "control", tmp_path / "lay1", equiv=False)
        assert problems == []
        assert manifest["programs"] == control["programs"]
        assert mapping == [[0]]
        assert manifest["equiv_checked"] is False

    @pytest.mark.parametrize("fold_eligible", [False, True], ids=["ordinary", "state-block"])
    @pytest.mark.parametrize("equiv_flags", [(), ("--no-equiv",)], ids=["with-equiv", "without-equiv"])
    def test_reused_tag_cannot_certify_changed_mil(self, tmp_path, capsys, fold_eligible, equiv_flags):
        inputs = dict(zip(fl.STATE_BLOCK_IN, "abcde", strict=True)) if fold_eligible else {"k": "a"}
        programs = {0: ([(p, [8]) for p in inputs.values()], [("o", [8])], [("o", [8])])}
        maps = {0: portmap(x=inputs, h={"o": "o"})}
        if fold_eligible:
            # Program 0 really is eligible for the fold-vs-unchanged branch:
            # it is a DeltaNet state block followed by a consumer of o.
            programs[1] = ([("a", [8])], [("res", [8])], [("res", [8])])
            maps[1] = portmap(x={"o": "a"}, h={"x": "res"})

        control = stage_record(tmp_path, "control", programs, maps)
        layout = stage_record(tmp_path, "candidate", programs, maps)
        entries = [fl.entry_from_record(pm, fl.mil_files(control / "mil")[i]) for i, pm in maps.items()]
        manifest = tmp_path / "control.json"
        manifest.write_text(json.dumps({"programs": entries}))
        out = tmp_path / "candidate.json"
        args = [str(manifest), str(tmp_path), "candidate", str(out), *equiv_flags]
        assert fl.main(args) == 0
        out.unlink()
        capsys.readouterr()

        program = fl.mil_files(layout / "mil")[0]
        program.write_text(program.read_text().replace("add(x = a", "sub(x = a", 1))
        assert fl.signature(program) == fl.signature(fl.mil_files(control / "mil")[0])
        assert fl.main(args) == 1
        assert "layout program 0: MIL contents differ from control 0 despite matching tag" in capsys.readouterr().out
        assert not out.exists()
