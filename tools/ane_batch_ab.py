#!/usr/bin/env python3
"""ane-run serial exec (S) against batched exec (B, ane-run --batch K), run-paired, with output parity.

Input: a run directory written by run-batch-ab.sh: runs.txt with one line per run
  run N arm=S|B rc=R repeat=C batch=K jobs=J busy_ns=B y_sha256=H
and run-N.txt, the ane-run output (`exec ms over C calls ... mean M`; a batched run's mean is batch wall / K per call).
Each B run is compared with the mean of the nearest S runs around it (an S B B S order makes those the neighbours); the
pairing is tools/ane_block_pin_ab.summarize. The driver counts one job per submit, so the jobs delta says what the driver did:
a serial run must have jobs = calls; a batched run has jobs = calls / K when the driver took the batch ioctl (engaged) and
jobs = calls when libane fell back to single submits after the ioctl was refused (it returns 0 either way); any other jobs
delta, a calls count not divisible by K, a nonzero rc, or an output digest that differs from the first run's is refused.
Also reported per arm: the median wall and device busy per call and the host share (wall - busy) / wall. Busy is divided by
calls, not jobs. Under a batch the busy counter may include the gaps between the calls of a batch, so a batched busy figure
is not the device's active time.

  ane_batch_ab.py <run dir>
"""
import re
import statistics as st
import sys
from pathlib import Path

import ane_block_pin_ab as ab

MEAN = re.compile(r"^exec ms over \d+ calls .*\bmean ([\d.]+)", re.MULTILINE)
RUN = re.compile(r"^run (\d+) arm=([SB]) rc=(\d+) repeat=(\d+) batch=(\d+) jobs=(\d+) busy_ns=(\d+) y_sha256=(\w+)$", re.MULTILINE)


class BatchError(Exception):
    pass


def mean_us(text):
    m = MEAN.search(text)
    if not m:
        raise BatchError("no timing line (exec ms over N calls ... mean) in the ane-run output")
    return float(m.group(1)) * 1000.0


def summarize_dir(directory):
    d = Path(directory)
    if not (d / "runs.txt").is_file():
        raise BatchError(f"{d}: no runs.txt")
    recs = [(int(n), arm, int(rc), int(rep), int(k), int(jobs), int(busy), sha)
            for n, arm, rc, rep, k, jobs, busy, sha in RUN.findall((d / "runs.txt").read_text())]
    runs, busy_by, wall_by = [], {"S": [], "B": []}, {"S": [], "B": []}
    batch = {"engaged": 0, "fell_back": 0}
    for n, arm, rc, rep, k, jobs, busy, sha in recs:
        if rc != 0:
            raise BatchError(f"run {n} rc={rc}")
        if k < 1:
            raise BatchError(f"run {n}: batch={k} is not a positive divisor")
        if rep < 1:
            raise BatchError(f"run {n}: repeat={rep} is not a positive call count")
        if rep % k:
            raise BatchError(f"run {n}: {rep} calls not divisible by batch {k}")
        if arm == "S" and jobs != rep:
            raise BatchError(f"run {n}: serial jobs delta {jobs} != calls {rep}; busy time is not attributable")
        if arm == "B":
            if jobs == rep // k:
                batch["engaged"] += 1
            elif jobs == rep:
                batch["fell_back"] += 1
            else:
                raise BatchError(f"run {n}: batched jobs delta {jobs} is neither calls/K {rep // k} nor calls {rep}")
        wall = mean_us((d / f"run-{n}.txt").read_text())
        if wall <= 0:
            raise BatchError(f"run {n}: mean {wall / 1000.0} ms is not a positive wall time")
        runs.append((arm, wall, sha))
        busy_by[arm].append(busy / 1000.0 / rep)
        wall_by[arm].append(wall)
    s = ab.summarize(runs, base="S", test="B")
    s["batch"] = batch
    s["busy_us"] = {a: st.median(v) for a, v in busy_by.items()}
    s["host_share"] = {a: (st.median(wall_by[a]) - s["busy_us"][a]) / st.median(wall_by[a]) for a in ("S", "B")}
    return s


def render(s):
    out = ab.render(s, unit="us", base="S", test="B").replace("arm S", "serial").replace("arm B", "batched")
    out += "\ndevice busy per call: serial %.1f us, batched %.1f us; host share: serial %.1f %%, batched %.1f %%" % (
        s["busy_us"]["S"], s["busy_us"]["B"], 100 * s["host_share"]["S"], 100 * s["host_share"]["B"])
    out += "\nbatched runs: %d engaged the batch ioctl (jobs = calls/K), %d fell back to single submits" % (
        s["batch"]["engaged"], s["batch"]["fell_back"])
    return out


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        print(render(summarize_dir(argv[1])))
    except (BatchError, ab.BlockError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
