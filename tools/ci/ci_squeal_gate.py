#!/usr/bin/env python3
"""Gate for `squeal run <group> --base <ref> --wait --json` output in CI.

Exit codes:
  0 - Squeal's own code is 0, every changed path selected a test file, no
      selected file failed and at least one passed: the classic lane loop
      may be skipped.
  1 - a selected test file failed: the job fails without a fallback run.
  3 - anything else, and the caller falls back to the classic full lane
      loop. Either the selected files do not vouch for the diff (Squeal's
      code is not 0, a changed path selects no test file, nothing was
      selected, every selected file was skipped) or the report cannot be
      used (daemon, store, timeout or usage trouble).

Not covered: Squeal 0.1.812 gives the verdict "passed" to a test file whose
every test was skipped, and the report carries no test counts, so a
selection of such files still exits 0 with no test run.
"""

import json
import sys


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: ci_squeal_gate.py <run-json-file>", file=sys.stderr)
        return 3
    try:
        with open(sys.argv[1], encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"squeal gate: unreadable run report: {exc}", file=sys.stderr)
        return 3
    if not isinstance(report, dict):
        print("squeal gate: run report is not a JSON object", file=sys.stderr)
        return 3
    selected = report.get("selected")
    if isinstance(selected, list):
        # a selected failure still fails the job, whatever else the report says
        failed = [entry.get("path", "?") for entry in selected
                  if isinstance(entry, dict) and entry.get("verdict") == "failed"]
        if failed:
            for path in failed:
                print(f"squeal gate: FAIL {path}", file=sys.stderr)
            return 1
    unmatched = report.get("unmatched")
    if unmatched:
        # a changed path selected no test file (a driver source, a C tool,
        # a workflow): squeal reports code 3 for the run, and the files that
        # did run say nothing about that path
        named = (", ".join(str(path) for path in unmatched[:5])
                 if isinstance(unmatched, list) else repr(unmatched))
        print(
            "squeal gate: changed paths that select no test file: "
            f"{named}; falling back to the full lane loop",
            file=sys.stderr,
        )
        return 3
    if selected is None:
        # No --wait verdict block (whole-group or early exit): only a clean
        # code 0 proves anything; anything else falls back.
        return 0 if report.get("code") == 0 else 3
    if not isinstance(selected, list):
        print("squeal gate: 'selected' is not a list", file=sys.stderr)
        return 3
    if not selected:
        # an empty selection proves nothing: the narrow run matched no files
        # (no refs/squeal baseline yet, or a diff outside the import graph) -
        # skipping the full loop on it would pass CI having verified nothing
        print(
            "squeal gate: empty selection; falling back to the full lane loop",
            file=sys.stderr,
        )
        return 3
    verdicts = []
    for entry in selected:
        if not isinstance(entry, dict):
            return 3
        verdicts.append((entry.get("path", "?"), entry.get("verdict")))
    unproven = [
        f"{path} ({verdict})"
        for path, verdict in verdicts
        if verdict not in ("passed", "skipped")
    ]
    if unproven:
        print(
            "squeal gate: inconclusive selected files: " + ", ".join(unproven),
            file=sys.stderr,
        )
        return 3
    if not any(verdict == "passed" for _, verdict in verdicts):
        # every selected file skipped (and code 0): nothing actually ran,
        # so the clean code proves nothing - only the full loop can
        print(
            "squeal gate: every selected test file skipped; "
            "falling back to the full lane loop",
            file=sys.stderr,
        )
        return 3
    if report.get("code") != 0:
        # the selected files passed but squeal's own verdict for the run is
        # not a clean 0: the gate does not claim more than squeal does
        print(
            f"squeal gate: squeal's own code is {report.get('code')!r}; "
            "falling back to the full lane loop",
            file=sys.stderr,
        )
        return 3
    print(
        f"squeal gate: {len(verdicts)} selected test file(s) passed; "
        "skipping the full lane loop"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
