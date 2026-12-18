#!/usr/bin/env python3
"""Regenerate every run's analysis from its recorded trace and samples and compare the rendered text with summary.txt.

    check-regen.py DIR        (run from the repository root; exits 1 on any difference)

The sensor labels come from the saved analysis (the host that regenerates has no macsmc_hwmon device); the numbers are recomputed.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import ane_level_trace as lt  # noqa: E402


def block(summary, tag):
    out, on = [], False
    for line in summary.splitlines():
        if line.startswith("== "):
            on = line[3:] == tag
            continue
        if line.startswith("rc="):
            on = False
        if on:
            out.append(line)
    return "\n".join(out)


def main(d):
    d = Path(d)
    summary = (d / "summary.txt").read_text()
    bad = 0
    for a in sorted(d.glob("[0-9][0-9]-*.analysis.json")):
        tag = a.name.split(".")[0]
        trace = json.loads((d / (tag + ".trace")).read_text())
        smp = d / (tag + ".samples")
        samples = [json.loads(x) for x in smp.read_text().splitlines() if x] if smp.exists() else []
        labels = json.loads(a.read_text()).get("labels", {})
        text = lt.summarize(lt.analyze(trace, samples), labels)
        want = block(summary, tag)
        same = text == want
        bad += not same
        print(tag, "matches summary.txt" if same else "DIFFERS")
        if not same:
            print(text)
            print("--- summary.txt")
            print(want)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(sys.argv[1])
