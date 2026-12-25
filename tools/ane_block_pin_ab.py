#!/usr/bin/env python3
"""S=128 Qwen4 MLP block runs with the submitter thread pin on (P) against off (U, ANE_PIN_FAST=0), run-paired.

Input: runs.txt written by run-block-pin.sh next to run<N>-<arm>.txt files (the session_wide_block.py output of each run).
Each run's value is its total wall over its rounds (us per block). Each P run is compared with the mean of the nearest U runs
before and after it in run order (an ABBA order makes those the neighbours). A run whose output digest differs from the first
run's is refused.

  ane_block_pin_ab.py <run dir> [--prefill] [--base U] [--test P]

--base and --test name the two arms to compare when a run directory holds more than one pinned arm (the digest check still covers
every run; runs of other arms are skipped when looking for a neighbour).
"""
import re
import statistics as st
import sys
from pathlib import Path

WALL = re.compile(r"total wall ([\d.]+) ms / (\d+) rounds")
PASS = re.compile(r"^pass (\d+) layer (\d+): wall ([\d.]+) ms", re.MULTILINE)


class BlockError(Exception):
    pass


def wall_us_per_block(text):
    m = WALL.search(text)
    if not m:
        raise BlockError("no total wall line in the run output")
    wall_ms, rounds = float(m.group(1)), int(m.group(2))
    if rounds <= 0:
        raise BlockError("total wall line names %d rounds; the per-block division needs at least one" % rounds)
    return wall_ms * 1000.0 / rounds


def prefill_ms_per_layer(text):
    """session_prefill.py output: the median per-layer wall (ms) over every pass after the first (pass 0 touches the surfaces for
    the first time). The run must have printed ANE-PREFILL-DONE."""
    if "ANE-PREFILL-DONE" not in text:
        raise BlockError("the run did not print ANE-PREFILL-DONE")
    walls = [float(m.group(3)) for m in PASS.finditer(text) if int(m.group(1)) >= 1]
    if not walls:
        raise BlockError("no pass lines after the first pass")
    return st.median(walls)


def summarize(runs, base="U", test="P"):
    """runs: [(arm, us per block, digest)] in run order. `test` is compared with the nearest `base` runs around it."""
    if not ({base, test} <= {a for a, _, _ in runs}):
        raise BlockError("need runs of both arms, %s and %s" % (base, test))
    ref = runs[0][2]
    for i, (_, _, d) in enumerate(runs):
        if d != ref:
            raise BlockError("digest of run %d differs from run 1" % (i + 1))
    med = {arm: st.median(v for a, v, _ in runs if a == arm) for arm in (base, test)}
    pcts = []
    for i, (a, v, _) in enumerate(runs):
        if a != test:
            continue
        refs = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(runs))):
            for j in rng:
                if runs[j][0] == base:
                    refs.append(runs[j][1])
                    break
        if v <= 0:
            # The pinned arm's mirror hole: a 0.00 ms pinned run measured
            # nothing either, and pairing it against live neighbours printed
            # a bogus ~+100% saving.
            raise BlockError("%s run measures %r us per block, nothing to pair"
                             % (test, v))
        if refs:
            # A base run with a 0.00 ms wall measures nothing; dividing by it
            # was a ZeroDivisionError instead of a refusal. The mean-only check
            # still let ONE dead base run ride: mean([0.0, 300.0]) = 150 fired
            # nothing and the pair reported a bogus -100%. Refuse on any
            # non-positive member, not just on the mean.
            dead = [x for x in refs if x <= 0]
            if dead:
                raise BlockError("%s runs measure %r us per block, nothing to pair against"
                                 % (base, dead))
            ref_mean = st.mean(refs)
            if ref_mean <= 0:
                raise BlockError("%s runs measure %r us per block, nothing to pair against"
                                 % (base, ref_mean))
            pcts.append(100 * (1 - v / ref_mean))
    return {"median_us": med, "saving_pct": st.median(pcts), "pairs_pct": pcts, "n_pairs": len(pcts),
            "pinned_faster_in": sum(1 for x in pcts if x > 0)}


def load(directory, parse=wall_us_per_block):
    d = Path(directory)
    runs = []
    runs_txt = d / "runs.txt"
    try:
        text = runs_txt.read_text()
    except OSError as exc:
        raise BlockError("missing %s (%s)" % (runs_txt, exc.strerror)) from exc
    digests = dict(re.findall(r"^run (\d+) y_sha256=(\w+)", text, re.M))
    for m in re.finditer(r"^run (\d+) arm=(\w) rc=(\d+)", text, re.M):
        n, arm, rc = m.group(1), m.group(2), int(m.group(3))
        if rc != 0:
            raise BlockError("run %s rc=%d" % (n, rc))
        run_path = d / ("run%s-%s.txt" % (n, arm))
        try:
            run_text = run_path.read_text()
        except OSError as exc:
            raise BlockError("run %s: missing per-run file %s (%s)" % (n, run_path, exc.strerror)) from exc
        if n not in digests:
            raise BlockError("run %s: runs.txt carries no y_sha256= digest line for it" % n)
        runs.append((arm, parse(run_text), digests[n]))
    return runs


def render(s, unit="us", base="U", test="P"):
    if (base, test) == ("U", "P"):
        names = ("pin off", "pin on", "pin on")
    else:
        names = ("arm " + base, "arm " + test, "arm " + test)
    head = "wall, median over runs: %s %.1f {u}, %s %.1f {u}\n".format(u=unit)
    return (head +
            "%s faster by %+.2f %% (median over %d paired runs, positive = %s faster; faster in %d of %d)\n"
            "per paired run: %s %%") % (
                names[0], s["median_us"][base], names[1], s["median_us"][test], names[2], s["saving_pct"], s["n_pairs"], names[2],
                s["pinned_faster_in"], s["n_pairs"], " ".join("%+.2f" % x for x in s["pairs_pct"]))


if __name__ == "__main__":
    try:
        argv = sys.argv[1:]
        prefill = "--prefill" in argv
        opts = {}
        for flag in ("--base", "--test"):
            if flag in argv:
                opts[flag[2:]] = argv[argv.index(flag) + 1]
        skip = {"--prefill", "--base", "--test", *opts.values()}
        args = [a for a in argv if a not in skip]
        runs = load(args[0], parse=prefill_ms_per_layer if prefill else wall_us_per_block)
        print(render(summarize(runs, **opts), unit="ms" if prefill else "us", **opts))
    except BlockError as e:
        print("refused: %s" % e, file=sys.stderr)
        sys.exit(1)
