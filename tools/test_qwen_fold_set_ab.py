#!/usr/bin/env python3
"""Self-test for tools/qwen_fold_set_ab.py pure functions.

Size classes and window math, build_sets/spare_loads/loaded_paths on a
staged layout, logits_compare, check_arm and judge_identity/judge_timing
gates, default_order/check_order, and the speed/single-arm reports.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_fold_set_ab", REPO / "tools/qwen_fold_set_ab.py")
q = importlib.util.module_from_spec(spec)
sys.modules["qwen_fold_set_ab"] = q
spec.loader.exec_module(q)

C = q.CONTROL


def arm_record(arm, steps=4, programs=3, p50=0.012, boot="boot-1", bo=100):
    names = [f"prog_{i:03d}" for i in range(programs)]
    return {"arm": arm, "tokens": list(range(steps)), "steps": steps,
            "logits_sha256": "ab" * 32, "logits_bytes": 4 * 4 * steps,
            "step_p10_s": p50 - 0.002, "step_p50_s": p50, "step_p90_s": p50 + 0.003,
            "walls_s": [p50] * steps,
            "exec_ms_per_program_median": {n: 1.0 + i * 0.1 for i, n in enumerate(names)},
            "kernel_stop": None, "boot_id_start": boot, "boot_id_end": boot,
            "bo_total_before": bo, "bo_total_after": bo, "exch_new": 0}


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    check("class_bytes power of two", q.class_bytes(1) == 1 and q.class_bytes(513) == 1024
          and q.class_bytes(1024) == 1024)
    check("default_order alternates", q.default_order(["F00", "S18"], 2) ==
          [C, "F00", "S18", C, "S18", "F00"])
    check("check_order good", q.check_order([C, "F00", "S18"], ["F00", "S18"]) is None)
    check("check_order missing layout", q.check_order([C, "F00"], ["F00", "S18"]) is not None)
    check("check_order not control first", q.check_order(["F00", C, "S18"], ["F00", "S18"]) is not None)
    check("check_order dup", q.check_order([C, "F00", "F00"], ["F00", "S18"]) is not None)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        anec, ports, fold_root = root / "anec", root / "ports", root / "fold"
        ctrl = {"programs": [{"a": 1}, {"b": 2}]}
        lay = {"programs": [{"a": 1}, {"folded": True}],
               "fold_mapping": [[0], [0, 1]]}
        for i in range(2):
            d = anec / f"prog_{i:03d}"; d.mkdir(parents=True)
            (d / "program-0.anec").write_bytes(b"anec" + bytes([i]) * 10)
            p = ports / f"prog_{i:03d}"; p.mkdir(parents=True)
            (p / "ports.resolved.json").write_bytes(b"{}" + bytes([i]) * 5)
        for lay_id in ("L", "M"):
            fd = fold_root / lay_id / "prog01"; fd.mkdir(parents=True)
            (fd / "program-0.anec").write_bytes(b"fold-anec")
            (fd / "ports.resolved.json").write_bytes(b"fold-ports")

        sets = q.build_sets(ctrl, {"L": lay}, anec, ports, fold_root)
        check("build_sets control files", len(sets[C]["files"]) == 2
              and sets[C]["files"][0][2] == "prog_000")
        check("build_sets shared row", sets["L"]["files"][0] == sets[C]["files"][0])
        check("build_sets folded row", sets["L"]["files"][1][0].name == "program-0.anec"
              and "prog01" in str(sets["L"]["files"][1][0])
              and sets["L"]["files"][1][2] == "prog_001_fold")

        loaded = q.loaded_paths(sets, [C, "L"], [])
        check("loaded_paths dedups shared", len(loaded) == 3)
        spares = q.spare_loads(sets)
        check("spare_loads one fold", len(spares) == 1 and spares[0][0].startswith("fold_"))
        sets2 = q.build_sets(ctrl, {"L": lay, "M": {**lay, "programs": [{"x": 1}, {"folded": True}]}},
                             anec, ports, fold_root)
        check("spare_loads dedups by sha", len(q.spare_loads(sets2)) == 1)

        small = root / "s.bin"; small.write_bytes(b"x" * 100)
        big = root / "b.bin"; big.write_bytes(b"y" * 700)
        check("window_class_bytes", q.window_class_bytes([small, big]) == 128 + 1024)

        eq = root / "l1.f32"; diff = root / "l2.f32"
        np.array([1.0, -2.5], dtype=np.float32).tofile(eq)
        np.array([1.0, -2.0], dtype=np.float32).tofile(diff)
        check("logits_compare equal", q.logits_compare(eq, eq)["bytes_equal"] is True)
        d = q.logits_compare(eq, diff)
        check("logits_compare max_abs", abs(d["max_abs_diff"] - 0.5) < 1e-6 and d["n"] == 2)
        (root / "odd.f32").write_bytes(b"xx")
        check("logits_compare odd size", q.logits_compare(eq, root / "odd.f32")["max_abs_diff"] is None)

    r = arm_record("L")
    check("check_arm valid", q.check_arm(r, 4, 3, "t", None) == [])
    r2 = {**r}; del r2["walls_s"]
    check("check_arm missing key", q.check_arm(r2, 4, 3, "t", None) != [])
    r2 = arm_record("L"); r2["exec_ms_per_program_median"].pop("prog_002")
    check("check_arm exec coverage", any("exec" in f for f in q.check_arm(r2, 4, 3, "t", None)))
    r2 = arm_record("L"); r2["tokens"][0] = True
    check("check_arm bool token", q.check_arm(r2, 4, 3, "t", None) != [])
    r2 = arm_record("L"); r2["boot_id_end"] = "other-boot"
    check("check_arm anchor ids", q.check_arm(arm_record("L"), 4, 3, "t", [9, 9]) != [])

    arm_tok = lambda ids: {"tokens": ids, "kernel_stop": None, "exch_new": 0}
    ident = [{"prompt": "p1", C: arm_tok([1, 2, 3]), "L": arm_tok([1, 2, 3])},
             {"prompt": "p2", C: arm_tok([4, 5, 6]), "L": arm_tok([4, 5, 6])}]
    bad, rep = q.judge_identity(ident, [C, "L"], anchor=None, prompts=2, tokens=3)
    check("judge_identity pass", bad == [] and rep["prompts_with_ids_equal_to_control"] == {"L": 2})
    ident2 = [dict(e, **{"L": arm_tok([0, 0, 0])}) for e in ident]
    bad, _ = q.judge_identity(ident2, [C, "L"], anchor=None, prompts=2, tokens=3)
    check("judge_identity mismatch", len(bad) == 2)
    bad, _ = q.judge_identity(ident, ["L"], anchor=None, prompts=2, tokens=3)
    check("judge_identity no control", any("control" in b for b in bad))
    bad, _ = q.judge_identity(ident, [C, "L"], anchor=[1, 2, 3], prompts=2, tokens=3)
    check("judge_identity anchor ok", bad == [])
    bad, _ = q.judge_identity(ident, [C, "L"], anchor=[9, 9, 9], prompts=2, tokens=3)
    check("judge_identity anchor fail", any("anchor" in b for b in bad))

    run = {"boot_id_pre": "boot-1", "bo_loaded": 100, "kernel_stop": None, "exch_new": 0}
    layouts = {C: {"n": 3}, "L": {"n": 3, "mapping": [[0], [0, 1]]}}
    order = [C, "L"]
    recs = [arm_record(C, programs=3), arm_record("L", programs=3)]
    fl, rep = q.judge_timing(recs, run, layouts, order, 4, anchor=None)
    check("judge_timing pass", fl == [] and rep["rounds"] == 1)
    check("speed_report ratio", rep["layouts"]["L"]["median_ratio"] == 1.0)
    check("speed_report saved exec", rep["layouts"]["L"]["exec_saved_per_fold"][0]["saved_ms"] == 1.0)
    run_bad = {**run, "boot_id_pre": "other"}
    fl, _ = q.judge_timing(recs, run_bad, layouts, order, 4, anchor=None)
    check("judge_timing boot ids", any("boot" in f for f in fl))
    recs2 = [arm_record("L", programs=3), arm_record("L", programs=3)]
    fl, rep2 = q.judge_timing(recs2, run, {C: {"n": 3}, "L": {"n": 3, "mapping": [[0], [0, 1]]}}, ["L", "L"], 4, anchor=None)
    check("judge_timing single arm", rep2.get("arms") == 2)
    fl, _ = q.judge_timing([arm_record(C)], run, layouts, order, 4, anchor=None)
    check("judge_timing count", any("records" in f for f in fl))
    bo_bad = [arm_record(C, bo=200), arm_record("L", bo=200)]
    fl, _ = q.judge_timing(bo_bad, run, layouts, order, 4, anchor=None)
    check("judge_timing bo growth", any("differs from the 100" in f for f in fl))

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
