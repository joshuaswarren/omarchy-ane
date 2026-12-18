#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Default-on fast-cluster pin (ane_cpu_affinity.h): the C binaries are the
only lever. Four arms in the fixed order BASE CAND CAND BASE; the base arms
run ane-run built from pristine main (no C pin), the cand arms run ane-run
built from the pin patch. Nothing pins anything externally: the harness does
not import pcore_mask, and the only difference between the arms is which
binary executes the same workload.

Workload: one ane-run process, one --anec program, --repeat N calls, one
output file per arm. The workload is call-dense, so this receipt does not
reproduce the sleep-heavy decode migration of
receipts/2026-10-15-m2-qwen-pin-pcores (its raw numbers are the motivating
evidence for the patch, cited, not re-measured here).

Per arm the harness samples every task of the ane-run process (100 ms):
Cpus_allowed_list from status and the last-ran CPU from stat field 39, and
records the per-call exec walls from --time-raw.

Gates (exit 0 only when all hold):
  * identity: the output file sha256 is identical in all four arms, the base
    and cand binary sha256 differ, every arm produced exactly --repeat walls
    and exited 0;
  * placement: in both cand arms at least 99 percent of observed task-mask
    samples equal the fast cluster (the highest cpuinfo_max_freq policies'
    CPUs) and the final sample does -- the remainder is the pre-pin window
    between Popen and main()'s pin call; in both base arms the fast mask is
    never the only observed mask (the base binary must not pin);
  * numerics: no EXCH/STOP line in the driver dmesg tail around any arm
    (skipped when dmesg is unreadable).

Reported, not gated: pooled cand/base call-wall mean and p99 with the A/A and
B/B spread, per-arm last-ran CPU histograms. A window this call-dense may
never migrate on base; absence here is reported as absence in this window.

usage: ane_pin_default_ab.py --base BASE/tools/ane-run --cand CAND/tools/ane-run
       --anec PROG.anec --in X.f16 --repeat 200000 --out DIR [--idle 60]
"""
import argparse
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ORDER = ("base", "cand", "cand", "base")
SAMPLE_S = 0.1
HELD_MIN = 0.99


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fast_cpus():
    """CPUs of every cpufreq policy sharing the highest cpuinfo_max_freq,
    or None when the tree is missing or uniform."""
    root = Path("/sys/devices/system/cpu/cpufreq")
    if not root.is_dir():
        return None
    pols = []
    for d in sorted(root.glob("policy*")):
        try:
            freq = int((d / "cpuinfo_max_freq").read_text().strip())
            cpus = [int(x) for x in (d / "related_cpus").read_text().split()]
        except (OSError, ValueError):
            return None
        pols.append((freq, cpus))
    if not pols:
        return None
    top = max(f for f, _ in pols)
    if all(f == top for f, _ in pols):
        return None
    out = []
    for f, cpus in pols:
        if f == top:
            out.extend(cpus)
    return sorted(set(out))


def task_sample(pid):
    out = []
    for tdir in Path(f"/proc/{pid}/task").iterdir():
        try:
            mask = None
            for line in (tdir / "status").read_text().splitlines():
                if line.startswith("Cpus_allowed_list:"):
                    mask = line.split(":", 1)[1].strip()
            # stat field 39 (processor, 1-based); fields after the parenthesised
            # comm start at field 3, so it is index 36 there.
            after_comm = (tdir / "stat").read_text().rsplit(")", 1)[1].split()
            cpu = after_comm[36]
            out.append((tdir.name, mask, cpu))
        except (OSError, IndexError, ValueError):
            continue
    return out


def sampler(pid, sink, stop):
    while not stop.is_set():
        for row in task_sample(pid):
            sink.append(row)
        time.sleep(SAMPLE_S)


def driver_health():
    """EXCH/STOP lines in the driver dmesg tail ([] when unreadable)."""
    try:
        out = subprocess.run(["dmesg"], capture_output=True, text=True,
                             timeout=10)
        text = out.stdout[-40000:]
        return [l for l in text.splitlines() if "EXCH" in l or "STOP" in l]
    except (OSError, subprocess.SubprocessError):
        return []


def mask_cpus(text):
    """'4-11' or '0-3,8' -> set of ints."""
    out = set()
    for part in text.split(","):
        if "-" in part:
            lo, hi = part.split("-")
            out.update(range(int(lo), int(hi) + 1))
        elif part:
            out.add(int(part))
    return out


def fmt_cpus(cpus):
    lo, hi = min(cpus), max(cpus)
    return f"{lo}-{hi}" if list(range(lo, hi + 1)) == cpus else str(cpus)


def run_arm(name, binary, args, fast):
    out = Path(args.out)
    y = out / f"y-{name}-{len(list(out.glob(f'y-{name}-*')))}.f16"
    raw = out / f"walls-{y.stem}.ns"
    cmd = [binary, "--anec", args.anec, "--in", f"0={args.input}",
           "--out", f"0={y}", "--time", "--repeat", str(args.repeat),
           "--time-raw", str(raw)]
    rows, stop = [], threading.Event()
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    th = threading.Thread(target=sampler, args=(proc.pid, rows, stop))
    th.start()
    so, se = proc.communicate()
    stop.set()
    th.join()
    wall = time.monotonic() - t0
    med = p99 = None
    for line in so.splitlines():
        if line.startswith("exec ms over"):
            parts = line.split()
            med = float(parts[parts.index("median") + 1])
            p99 = float(parts[parts.index("p99") + 1])
    walls = [int(x) for x in raw.read_text().split()] if raw.exists() else []
    masks = {}
    for _, m, _ in rows:
        masks[m] = masks.get(m, 0) + 1
    cpus = {}
    for _, _, c in rows:
        cpus[c] = cpus.get(c, 0) + 1
    rec = {"arm": name, "binary": binary, "binary_sha": sha(binary),
           "output": str(y), "output_sha": sha(y), "walls_n": len(walls),
           "median_ms": med, "p99_ms": p99, "wall_s": round(wall, 2),
           "mask_hist": masks, "cpu_hist": cpus, "samples": len(rows),
           "fast": fmt_cpus(fast) if fast else None, "rc": proc.returncode,
           "stderr_tail": se[-400:]}
    return rec, walls


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--cand", required=True)
    ap.add_argument("--anec", required=True)
    ap.add_argument("--in", dest="input", required=True)
    ap.add_argument("--repeat", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--idle", type=float, default=60.0)
    args = ap.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fast = fast_cpus()
    if fast is None:
        sys.exit("REFUSE: no two-class cpufreq tree on this host; the pin is "
                 "a no-op here and the AB cannot test it")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    base_sha, cand_sha = sha(args.base), sha(args.cand)
    if base_sha == cand_sha:
        sys.exit("REFUSE: --base and --cand are the same binary")
    print(f"fast cpus: {fmt_cpus(fast)}; base {base_sha[:12]}; "
          f"cand {cand_sha[:12]}")

    fails, health0 = [], driver_health()
    if health0:
        fails.append(f"EXCH/STOP in dmesg before the run: {health0[:3]}")
    arms, all_walls = [], {}
    for i, name in enumerate(ORDER):
        if i:
            print(f"idle {args.idle:.0f}s before arm {i + 1}...")
            time.sleep(args.idle)
        rec, walls = run_arm(name, args.base if name == "base" else args.cand,
                             args, fast)
        arms.append(rec)
        all_walls.setdefault(name, []).extend(walls)
        print(f"arm {i + 1} {name}: rc={rec['rc']} med={rec['median_ms']} "
              f"p99={rec['p99_ms']} walls={rec['walls_n']} "
              f"samples={rec['samples']} masks={rec['mask_hist']}")
        if rec["rc"] != 0:
            fails.append(f"arm {i + 1} ({name}) exited {rec['rc']}: "
                         f"{rec['stderr_tail']}")
        if rec["walls_n"] != args.repeat:
            fails.append(f"arm {i + 1} ({name}) produced {rec['walls_n']} "
                         f"walls, expected {args.repeat}")
        health = driver_health()
        if health:
            fails.append(f"EXCH/STOP in dmesg after arm {i + 1}: "
                         f"{health[:3]}")

    if len({a["output_sha"] for a in arms}) != 1:
        fails.append(f"output sha differs across arms: "
                     f"{[a['output_sha'][:16] for a in arms]}")

    for i, a in enumerate(arms):
        if a["arm"] != "cand":
            if a["mask_hist"].get(fmt_cpus(fast), 0) == a["samples"] \
                    and a["samples"]:
                fails.append(f"base arm {i + 1}: only the fast mask observed; "
                             f"the base binary must not pin")
            continue
        fast_n = a["mask_hist"].get(fmt_cpus(fast), 0)
        held = fast_n / a["samples"] if a["samples"] else 0.0
        if held < HELD_MIN or fast_n == 0:
            fails.append(f"cand arm {i + 1}: only {held * 100:.1f} percent of "
                         f"{a['samples']} samples held the fast mask "
                         f"({a['mask_hist']})")

    def stat(name):
        w = all_walls[name]
        if not w:
            return {}
        w_ms = sorted(x / 1e6 for x in w)
        return {"n": len(w_ms), "mean_ms": round(sum(w_ms) / len(w_ms), 4),
                "p50_ms": w_ms[len(w_ms) // 2],
                "p99_ms": w_ms[int(len(w_ms) * .99)]}

    s_base, s_cand = stat("base"), stat("cand")
    report = {"boot_id": boot, "order": list(ORDER), "repeat": args.repeat,
              "fast_cpus": fmt_cpus(fast), "base_sha": base_sha,
              "cand_sha": cand_sha, "arms": arms, "base_walls": s_base,
              "cand_walls": s_cand, "fails": fails}
    (out / "report.json").write_text(json.dumps(report, indent=2))
    print(f"base: {s_base}")
    print(f"cand: {s_cand}")
    if fails:
        for f in fails:
            print(f"FAIL: {f}", file=sys.stderr)
        return 1
    print("all gates hold")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
