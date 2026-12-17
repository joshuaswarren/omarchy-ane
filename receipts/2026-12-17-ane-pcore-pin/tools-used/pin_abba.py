#!/usr/bin/env python3
"""Interleaved ABBA of submitter core placement for the ABI-1 chained MLP
pass (tools/qwen4/session_mlp.py).

Arms (same programs, same driver, same numerics; only the CPU affinity mask
of the python driver and its ane-session child differs):
  U  the inherited mask (every CPU)            -- the shipping default
  P  performance cores only (max cpu_capacity)
  E  efficiency cores only                     -- negative control: shows the
                                                  metric is placement sensitive
Per rep the legs run  U P P U  then  E.  Every leg must produce the same
final-output sha256 (bit-exact); any difference is a hard failure.

For each leg the ane-session child's RUNNING threads are sampled every 10 ms
and binned by the core class they were executing on, so the U arm shows
whether the scheduler really parks the submitter on efficiency cores.

usage: pin_abba.py REPO BASE_DIR OUT_DIR [--reps=N] [--rounds=N] [--blocks=N] [--load=N]
"""
import hashlib
import json
import os
import statistics
import subprocess
import sys
import threading
import time

ARMS_ORDER = ["U", "P", "P", "U"]


def cpu_classes():
    caps = {}
    for name in os.listdir("/sys/devices/system/cpu"):
        if name.startswith("cpu") and name[3:].isdigit():
            path = f"/sys/devices/system/cpu/{name}/cpu_capacity"
            if os.path.exists(path):
                with open(path) as fh:
                    caps[int(name[3:])] = int(fh.read())
    top = max(caps.values())
    perf = sorted(c for c, v in caps.items() if v == top)
    eff = sorted(c for c, v in caps.items() if v != top)
    return perf, eff


def children(pid):
    out = []
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{tid}/children") as fh:
                out += [int(x) for x in fh.read().split()]
    except OSError:
        pass
    return out


def running_cpus(pid):
    """CPU ids of threads of `pid` currently in state R."""
    cpus = []
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{tid}/stat") as fh:
                rest = fh.read().rsplit(")", 1)[1].split()
            if rest[0] == "R":
                cpus.append(int(rest[36]))
    except (OSError, IndexError, ValueError):
        pass
    return cpus


class Sampler(threading.Thread):
    def __init__(self, parent_pid, perf, eff):
        super().__init__(daemon=True)
        self.parent, self.perf, self.eff = parent_pid, set(perf), set(eff)
        self.counts = {"perf": 0, "eff": 0}
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            for child in children(self.parent):
                for cpu in running_cpus(child):
                    key = "perf" if cpu in self.perf else "eff"
                    self.counts[key] += 1
            time.sleep(0.010)


def run_leg(repo, base, out_dir, arm, mask, rep, idx, rounds, blocks,
            perf, eff):
    tag = f"r{rep}_{idx}_{arm}"
    stamps = os.path.join(out_dir, f"{tag}.json")
    save = os.path.join(out_dir, f"{tag}.out")
    cmd = [sys.executable,
           os.path.join(repo, "tools/qwen4/session_mlp.py"),
           os.path.join(repo, "tools/ane-session"), base,
           os.path.join(base, "x.npy"), "--rounds", str(rounds),
           "--blocks", str(blocks), "--stamps", stamps, "--save-out", save]

    if mask:  # affinity is inherited by the ane-session child
        cmd = ["taskset", "-c", ",".join(map(str, sorted(mask)))] + cmd
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True)
    sampler = Sampler(proc.pid, perf, eff)
    sampler.start()
    err = proc.communicate()[1]
    sampler.stop.set()
    sampler.join()
    if proc.returncode:
        sys.exit(f"leg {tag} failed rc={proc.returncode}: {err[-400:]}")
    with open(stamps) as fh:
        stamps_v = json.load(fh)["stamps"]
    walls = [s[0] for s in stamps_v][1:]  # drop pass 0 (first = payload send)
    devs = [s[1] for s in stamps_v][1:]
    with open(save, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    os.unlink(save)
    n = sampler.counts["perf"] + sampler.counts["eff"]
    return {
        "tag": tag, "arm": arm, "wall_med": statistics.median(walls),
        "dev_med": statistics.median(devs),
        "wall_min": min(walls), "wall_max": max(walls),
        "sha256": digest, "samples": n,
        "eff_share": (sampler.counts["eff"] / n) if n else None,
    }


def main():
    repo, base, out_dir = sys.argv[1:4]
    opt = {a.split("=")[0]: int(a.split("=")[1]) for a in sys.argv[4:]}
    reps = opt.get("--reps", 3)
    load = opt.get("--load", 0)  # busy-spin processes pinned one per P-core
    rounds, blocks = opt.get("--rounds", 40), opt.get("--blocks", 8)
    os.makedirs(out_dir, exist_ok=True)
    perf, eff = cpu_classes()
    masks = {"U": None, "P": set(perf), "E": set(eff)}
    legs = []
    spinners = [subprocess.Popen(
        ["taskset", "-c", str(cpu), sys.executable, "-c",
         "while True: pass"]) for cpu in perf[:load]]
    try:
        for rep in range(reps):
            for i, arm in enumerate(ARMS_ORDER + ["E"]):
                leg = run_leg(repo, base, out_dir, arm, masks[arm], rep,
                              i, rounds, blocks, perf, eff)
                legs.append(leg)
                print(f"{leg['tag']}: wall {leg['wall_med']:.3f} dev "
                      f"{leg['dev_med']:.3f} eff_share "
                      f"{leg['eff_share']} sha {leg['sha256'][:12]}",
                      flush=True)
    finally:  # only the spinner processes this harness started
        for sp in spinners:
            sp.kill()
            sp.wait()
    hashes = {leg["sha256"] for leg in legs}
    summary = {"load_spinners": load, "perf_cpus": perf, "eff_cpus": eff,
               "rounds": rounds,
               "blocks": blocks, "reps": reps, "legs": legs,
               "bit_exact_all_legs": len(hashes) == 1}
    for arm in ("U", "P", "E"):
        w = [leg["wall_med"] for leg in legs if leg["arm"] == arm]
        d = [leg["dev_med"] for leg in legs if leg["arm"] == arm]
        summary[arm] = {"wall_med_of_meds": statistics.median(w),
                        "dev_med_of_meds": statistics.median(d),
                        "n": len(w)}
    u, p = summary["U"]["wall_med_of_meds"], summary["P"]["wall_med_of_meds"]
    summary["P_over_U_wall"] = p / u
    with open(os.path.join(out_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    print(json.dumps({k: summary[k] for k in
                      ("U", "P", "E", "P_over_U_wall",
                       "bit_exact_all_legs")}, indent=1))
    if len(hashes) != 1:
        sys.exit("NOT BIT-EXACT: output hashes differ across legs")


if __name__ == "__main__":
    main()
