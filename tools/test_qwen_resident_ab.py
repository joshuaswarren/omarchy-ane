#!/usr/bin/env python3
"""Self-test for tools/qwen_resident_ab.py.

Unit checks: step_records/pct/compare on staged results.jsonl + logits.f32
pairs — bit-identical arms, per-key step and prompt mismatches, logits
sha256, empty-step refusal, stats fields, and --dry-run's no-touch plan.

Integration checks: a fake decode script drives main() end-to-end — both
arms run, summary.json, real arm ordering, the stale-sections REFUSE and
failed-arm reporting.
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


FAKE = r'''
import argparse, json, struct, sys
from pathlib import Path
ap = argparse.ArgumentParser()
ap.add_argument("--manifest"); ap.add_argument("--anec-dir"); ap.add_argument("--gguf")
ap.add_argument("--ref"); ap.add_argument("--ports-dir"); ap.add_argument("--ane-run")
ap.add_argument("--prompts"); ap.add_argument("--new-tokens", type=int)
ap.add_argument("--out"); ap.add_argument("--logits-file")
ap.add_argument("--resident", action="store_true"); ap.add_argument("--session-bin")
ap.add_argument("--resident-lock")
a = ap.parse_args()
import os
if a.resident and os.environ.get("FAKE_RESIDENT_REFUSE"):
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / "results.jsonl").write_text(json.dumps({"type": "start"}) + "\n")
    print("REFUSE: prog_006: session refused LOAD")
    sys.exit(2)
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
with open(Path(a.out).parent.parent / "order.txt", "a") as f:
    f.write(("resident" if a.resident else "per-call") + "\n")
flip = {FLIP}
recs = []
for step in range(2):
    recs.append({"type": "step", "prompt": "p001", "step": step, "token_in": 7,
                 "ane_wall_s": 0.5, "kernel_lines": 0})
for k in range(3):
    recs.append({"type": "step", "prompt": "p001", "step": 2 + k, "token_in": 9,
                 "ane_wall_s": 0.4 + (0.01 if a.resident else 0.2), "kernel_lines": 0,
                 "gen_index": k, "token_out": 100 + k, "top1": 1.5, "top2_id": 5,
                 "top2": 1.0, "margin": 0.5, "host_head_s": 0.05})
recs.append({"type": "prompt", "prompt": "p001", "match": True,
             "generated_ids": [100, 101, 102], "reference_ids": [100, 101, 102],
             "first_divergence": None})
(out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
data = b"".join(struct.pack("<f", float(i)) for i in range(8))
if flip and a.resident:
    data = data[:-1] + bytes([data[-1] ^ 1])
Path(a.logits_file).write_bytes(data)
'''


def run_ab(flip, extra=(), held=None):
    root = Path(tempfile.mkdtemp(prefix="qres-ab-test-"))
    fake = root / "fake_decode.py"
    fake.write_text(FAKE.replace("{FLIP}", "True" if flip else "False"))
    q.DECODE = fake
    q.bo_total_bytes = lambda: held
    q.kernel_exch_lines = lambda since: []
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = q.main(["--idle", "0", "--out", str(root / "out"), *extra])
    return rc, buf.getvalue(), root / "out"


def check_pass():
    rc, text, out = run_ab(flip=False)
    failures = []
    if rc != 0:
        failures.append(f"agreeing arms: rc {rc}\n{text[-400:]}")
    summary = json.loads((out / "summary.json").read_text())["summary"]
    if not summary["bit_identical"]:
        failures.append("agreeing arms not reported bit_identical")
    res, per = summary["resident"], summary["per_call"]
    if res["steps"] != 3 or per["steps"] != 3:
        failures.append(f"decode step count {per['steps']}/{res['steps']}, want 3")
    if not per["step_wall_p50_s"] > res["step_wall_p50_s"]:
        failures.append("per-call decode step p50 not above resident p50 in the fake")
    return failures


def check_logit_flip():
    rc, text, _ = run_ab(flip=True)
    failures = []
    if rc == 0:
        failures.append("one flipped logit byte: rc 0")
    if "logits sha256" not in text:
        failures.append("flipped logit byte not named in the failure text")
    return failures


def check_order():
    failures = []
    for extra, want in (((), ["resident", "per-call"]),
                        (("--order", "per-call-first"), ["per-call", "resident"])):
        rc, text, out = run_ab(flip=False, extra=extra)
        got = (out.parent / "order.txt").read_text().split()
        if got != want:
            failures.append(f"{extra}: arm order {got}, want {want}")
    return failures


def check_stale_sections_refused():
    failures = []
    rc, text, out = run_ab(flip=False, held=2766340096)
    if rc == 0 or "REFUSE" not in text:
        failures.append(f"2.7 GB already held: rc {rc}, text {text[:80]!r}")
    if (out.parent / "order.txt").exists():
        failures.append("an arm ran although the driver held stale sections")
    rc, _, _ = run_ab(flip=False, held=50 << 20)
    if rc != 0:
        failures.append(f"50 MiB held (under the limit): rc {rc}")
    return failures


def check_failed_arm():
    import os
    os.environ["FAKE_RESIDENT_REFUSE"] = "1"
    try:
        rc, text, _ = run_ab(flip=False)
    except Exception as e:  # the pre-fix harness died in stats() with IndexError
        return [f"harness crashed on a failed arm: {type(e).__name__}: {e}"]
    finally:
        del os.environ["FAKE_RESIDENT_REFUSE"]
    failures = []
    if rc == 0:
        failures.append("resident arm exit 2: rc 0")
    if "resident arm exit 2" not in text:
        failures.append("failed arm not named in the output")
    return failures


def check_kernel_exch_lines():
    """kernel_exch_lines(since_mark) must return only lines after since_mark."""
    import types
    orig_run = q.subprocess.run
    failures = []
    try:
        log = [
            "[10.0] ane: EXCH op=0x204 failed -110",
            "[20.0] ane: normal message",
            "[30.0] ane: EXCH op=0x204 failed -110",
        ]
        q.subprocess.run = lambda *a, **k: types.SimpleNamespace(stdout="\n".join(log) + "\n")
        baseline = len(q.kernel_exch_lines(0))
        if baseline != 2:
            failures.append(f"baseline count {baseline} != 2")
        if q.kernel_exch_lines(baseline) != []:
            failures.append(f"pre-existing lines reported as new: {q.kernel_exch_lines(baseline)}")
        log.append("[40.0] ane: EXCH op=0x205 failed -110")
        new_lines = q.kernel_exch_lines(baseline)
        if new_lines != ["[40.0] ane: EXCH op=0x205 failed -110"]:
            failures.append(f"wrong new lines: {new_lines}")
    finally:
        q.subprocess.run = orig_run
    return failures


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

    for name, fn in (("kernel-exch-lines-slice", check_kernel_exch_lines),
                     ("agreeing-arms", check_pass), ("flipped-logit", check_logit_flip),
                     ("arm-order", check_order),
                     ("stale-sections-refused", check_stale_sections_refused),
                     ("failed-arm-reported", check_failed_arm)):
        failures = fn()
        if failures:
            fails.append(name)
            print("FAIL", name)
            for f in failures:
                print("  " + f)
        else:
            print("ok  ", name)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
