#!/usr/bin/env python3
"""Self-test for tools/qwen_resident_ab.py pure comparison paths.

step_records/pct/compare on staged results.jsonl + logits.f32 pairs:
bit-identical arms, per-key step and prompt mismatches, logits sha256,
empty-step refusal, stats fields, and --dry-run's no-touch plan.
"""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_resident_ab", REPO / "tools/qwen_resident_ab.py")
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


def write_arm(d, steps, prompts, logits):
    d.mkdir(parents=True, exist_ok=True)
    recs = [{"type": "step", "step": i, "token_in": 10 + i, "token_out": 20 + i,
             "gen_index": i, "top1": 1.5 + i, "top2": 0.5 + i, "margin": 1.0,
             "top2_id": 99, "ane_wall_s": 0.010 + 0.001 * i, "host_head_s": 0.001}
            for i in steps]
    recs += [{"type": "prompt", "match": True, "generated_ids": [1, 2],
              "reference_ids": [1, 2], "first_divergence": None}]
    if prompts == "mismatch":
        recs[-1]["match"] = False
    (d / "results.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    if logits is not None:
        (d / "logits.f32").write_bytes(logits)
    else:
        (d / "logits.f32").unlink(missing_ok=True)


class A:
    pass


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    check("pct midpoint", q.pct([3, 1, 2], 0.5) == 2)
    check("pct p90 clamp", q.pct([1, 2, 3], 0.9) == 3)

    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "a", Path(tmp) / "b"
        write_arm(a, range(4), "ok", b"same-bytes")
        write_arm(b, range(4), "ok", b"same-bytes")
        fl, summary = q.compare(a, b, A())
        check("identical arms: no failures", fl == [])
        check("bit_identical flag", summary["bit_identical"] is True)
        check("stats steps", summary["resident"]["steps"] == 4)
        check("stats tok/s", summary["per_call"]["decode_tok_s"] > 0)
        check("stats p90", abs(summary["per_call"]["step_wall_p90_s"] - 0.014) < 1e-9)

        write_arm(b, range(4), "ok", b"different")
        fl, summary = q.compare(a, b, A())
        check("logits sha mismatch", any("logits sha256" in f for f in fl))
        check("bit_identical false", summary["bit_identical"] is False)

        write_arm(b, range(3), "ok", b"same-bytes")
        fl, _ = q.compare(a, b, A())
        check("step count mismatch", any("step count" in f for f in fl))

        write_arm(b, range(4), "mismatch", b"same-bytes")
        fl, _ = q.compare(a, b, A())
        check("prompt match mismatch", any("prompt" in f for f in fl))

        # a differing step field (top1 off by epsilon) breaks bit-identity
        write_arm(a, range(4), "ok", b"same-bytes")
        lines = (a / "results.jsonl").read_text().splitlines()
        rec = json.loads(lines[0]); rec["top1"] += 1e-7
        lines[0] = json.dumps(rec)
        (a / "results.jsonl").write_text("\n".join(lines) + "\n")
        fl, _ = q.compare(a, b, A())
        check("float drift caught", any("top1" in f for f in fl))

        # both logits missing: False == False, no sha failure
        write_arm(a, range(4), "ok", None)
        write_arm(b, range(4), "ok", None)
        fl, summary = q.compare(a, b, A())
        check("missing logits both sides ok", not any("logits" in f for f in fl))
        check("logits_sha256 False", summary["logits_sha256"] is False)

        # empty steps refuse
        write_arm(a, [], "ok", b"x")
        write_arm(b, [], "ok", b"x")
        fl, _ = q.compare(a, b, A())
        check("empty steps refuse", any("step count" in f for f in fl))

    # --dry-run: rc 0, no arm dirs created
    with tempfile.TemporaryDirectory() as tmp:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = q.main(["--dry-run", "--out", tmp, "--idle", "0"])
        check("dry-run rc 0", rc == 0)
        check("dry-run no dirs", not (Path(tmp) / "per-call").exists()
              and not (Path(tmp) / "resident").exists())
        plan = buf.getvalue()
        check("dry-run prints plan", "DRY:" in plan and "--resident" in plan)
        check("dry-run resident first", plan.index("--resident") < plan.index("per-call")
              if "--resident" in plan else False)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
