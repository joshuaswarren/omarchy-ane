#!/usr/bin/env python3
"""Self-test for tools/qwen_resident_states_ab.py pure gate functions.

frozen_spec shape, good_number, package_problem SHA256SUMS verification,
check_arm/check_run, and the judge's ABAB gates: token/logits equality,
one boot id, zero BO growth, B/A p50 threshold, per-program exec drift.
Host-run (numpy).
"""
import hashlib
import importlib.util
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "qwen_resident_states_ab", REPO / "tools/qwen_resident_states_ab.py")
rs = importlib.util.module_from_spec(spec)
sys.modules["qwen_resident_states_ab"] = rs
spec.loader.exec_module(rs)

SPEC = {"steps": 4, "programs": ["prog_000", "prog_001"], "anchor_tokens": [7, 8, 9, 10]}
RUN = {"boot_id_pre": "boot-1", "bo_loaded": 100, "kernel_stop": None, "exch_new": 0}


def arm(a, p50=0.010, tokens=(7, 8, 9, 10), boot="boot-1", bo=100, sha="ab" * 32,
        execs=(1.0, 2.0)):
    return {"arm": a, "tokens": list(tokens), "steps": 4, "logits_sha256": sha,
            "logits_bytes": 4 * 4 * 4, "step_p10_s": p50 - 0.001, "step_p50_s": p50,
            "step_p90_s": p50 + 0.001, "walls_s": [p50] * 4,
            "exec_ms_per_program_median": {"prog_000": execs[0], "prog_001": execs[1]},
            "kernel_stop": None, "boot_id_start": boot, "boot_id_end": boot,
            "bo_total_before": bo, "bo_total_after": bo, "exch_new": 0}


def abab():
    return [arm("A", 0.012), arm("B", 0.010), arm("A", 0.012), arm("B", 0.010)]


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    fs = rs.frozen_spec()
    check("frozen_spec", fs["steps"] == 16 and len(fs["programs"]) == 38
          and fs["anchor_tokens"] == list(rs.ANCHOR_TOKENS)
          and fs["programs"][0] == "prog_000" and fs["programs"][-1] == "prog_037")
    check("frozen_spec arg", len(rs.frozen_spec(2)["programs"]) == 2)

    check("good_number", rs.good_number(1) and rs.good_number(0.5)
          and not rs.good_number(0) and not rs.good_number(-1)
          and not rs.good_number(True) and not rs.good_number(float("nan"))
          and not rs.good_number("x"))

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "a.bin").write_bytes(b"alpha")
        (d / "b.bin").write_bytes(b"beta")
        lines = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                        for p in (d / "a.bin", d / "b.bin"))
        seal = d / "SHA256SUMS"; seal.write_text(lines)
        pin = hashlib.sha256(seal.read_bytes()).hexdigest()
        pkgdir = seal.parent / "pkg"
        (d / "pkg").mkdir()
        check("package_problem clean", rs.package_problem(seal, pin, str(pkgdir)) is None)
        check("package_problem bad pin", rs.package_problem(seal, "0" * 64, str(pkgdir)) is not None)
        check("package_problem missing seal",
              "No such" in (rs.package_problem(d / "nope", pin) or ""))
        (d / "a.bin").write_bytes(b"changed")
        check("package_problem drifted file",
              "does not match" in (rs.package_problem(seal, pin, str(pkgdir)) or ""))
        check("package_problem wrong pkg dir",
              rs.package_problem(seal, pin, str(d / "elsewhere")) is not None
              or "does not match" in (rs.package_problem(seal, pin, str(d / "elsewhere")) or ""))

    r = arm("A")
    check("check_arm valid", rs.check_arm(r, SPEC, "t") == [])
    r2 = {**r}; del r2["tokens"]
    check("check_arm missing", rs.check_arm(r2, SPEC, "t") != [])
    r2 = arm("A", tokens=(1, 2, 3, 4))
    check("check_arm anchor", any("anchor" in b for b in rs.check_arm(r2, SPEC, "t")))
    r2 = arm("A"); r2["exec_ms_per_program_median"]["prog_001"] = 0
    check("check_arm exec nonpositive", any("exec" in b for b in rs.check_arm(r2, SPEC, "t")))

    check("check_run clean", rs.check_run(RUN) == [])
    check("check_run kernel", rs.check_run({**RUN, "kernel_stop": ["STOP x"]}) != [])
    check("check_run exch", rs.check_run({**RUN, "exch_new": 2}) != [])
    check("check_run not dict", rs.check_run(None) != [])

    fl, summ = rs.judge(abab(), SPEC, RUN)
    check("judge clean", fl == [] and summ["ratios_B_over_A"] == [round(0.010 / 0.012, 4)] * 2)

    recs = abab(); recs[1] = arm("B", 0.012 * 0.89)
    fl, summ = rs.judge(recs, SPEC, RUN)
    check("judge ratio inside", fl == [])

    recs = abab(); recs[1] = arm("B", 0.012 * 0.95)
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge ratio gate", any("B/A step p50" in f for f in fl))

    recs = abab(); recs[3] = arm("B", 0.010, execs=(1.06, 2.0))
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge exec drift", any("moved more than 5 percent" in f for f in fl))

    recs = abab(); recs[2] = arm("A", tokens=(0, 0, 0, 0))
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge anchor via check_arm", any("anchor" in f for f in fl))

    recs = abab(); recs[1] = arm("B", sha="cd" * 32)
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge logits sha", any("logits" in f for f in fl))

    recs = abab(); recs[0] = arm("A", boot="boot-2")
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge two boots", any("boot" in f for f in fl))

    recs = abab(); recs[0] = arm("A", bo=110)
    fl, _ = rs.judge(recs, SPEC, RUN)
    check("judge bo growth", any("bo_total" in f for f in fl))

    fl, _ = rs.judge(abab()[:3], SPEC, RUN)
    check("judge record count", any("records" in f for f in fl))
    fl, _ = rs.judge([arm("B"), arm("A"), arm("B"), arm("A")], SPEC, RUN)
    check("judge arm order", any("arm order" in f for f in fl))

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
