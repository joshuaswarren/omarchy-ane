#!/usr/bin/env python3
"""Compare the 48- and 4-call S=8 shared-expert packs on one dual-ANE boot."""

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from ane_run_lock import DEFAULT_LOCK_PATH, ENV_HELD_FD, dup_held_lock
from ane_shexp_build import DEFAULT_TILES, FUSED_TILES, names_of, weight_fingerprints

ARMS = {"A": DEFAULT_TILES, "B": FUSED_TILES}
RUNNER = Path(__file__).with_name("ane_shexp_layer.py")


def check_specs(paths, npy, layer):
    specs = {arm: json.loads(paths[arm].read_text()) for arm in ARMS}
    for arm, topology in ARMS.items():
        spec = specs[arm]
        tiles = {k: tuple(v) for k, v in spec.get("tiles", {}).items()}
        if (spec["rows"] != 8 or tiles != topology
                or set(spec["programs"]) != set(names_of(topology))):
            raise ValueError(f"arm {arm} must be the S=8 {len(names_of(topology))}-call layout")
    a, b = (specs[arm].get("provenance") for arm in ARMS)
    if (not a or a != b or a.get("layer") != layer
            or not all(a.get(key) for key in ("milc_sha256", "hwx2anep_sha256"))
            or a.get("weights_sha256") != weight_fingerprints(npy, layer)):
        raise ValueError("rebuild both packs with identical layer, NPY weights and tools")
    files = [{Path(p["file"]).name for p in spec["programs"].values()} for spec in specs.values()]
    if files[0] & files[1] or any(len(f) != len(names_of(t)) for f, t in zip(files, ARMS.values())):
        raise ValueError("the two packs must use distinct firmware basenames; rebuild with different prefixes")
    return a


@contextmanager
def device_lock():
    fd = dup_held_lock()
    try:
        if fd is None:
            fd = os.open(DEFAULT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o644)
            # flock(1) operates on the inherited open file description, so
            # the lock survives in the parent until this fd closes.
            subprocess.run(["flock", "-w", "30", str(fd)], pass_fds=(fd,), check=True, timeout=35)
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def run_leg(spec, args, lock_fd, *, verify):
    cmd = [sys.executable, str(RUNNER), "--spec", str(spec), "--json", "--engines", args.engines,
           "--rounds", str(args.rounds), "--warmup", str(args.warmup)]
    if verify:
        cmd += ["--verify", "--npy", str(args.npy), "--layer", str(args.layer)]
    p = subprocess.run(cmd, env={**os.environ, ENV_HELD_FD: str(lock_fd)}, pass_fds=(lock_fd,),
                       check=True, timeout=args.timeout, capture_output=True, text=True)
    return json.loads(p.stdout)


def compare(paths, args, lock_fd):
    errors = {}
    engines = None

    def leg(arm, verify):
        nonlocal engines
        result = run_leg(paths[arm], args, lock_fd, verify=verify)
        picked = result["engines"]
        if engines is None:
            engines = picked
        if (picked != engines or len(set(picked)) != 2 or result["rows"] != 8
                or result["layers"] != 1 or result["programs"] != len(names_of(ARMS[arm]))):
            raise ValueError(f"arm {arm} did not use the matched dual-ANE single-layer setup")
        return result

    for arm in ARMS:
        rel = leg(arm, verify=True)["rel_l2"]
        if rel is None or not 0 <= rel <= args.max_rel_l2:
            raise ValueError(f"arm {arm} failed FP64 parity: rel_l2={rel}, limit={args.max_rel_l2:g}")
        errors[arm] = rel
    legs = []
    for arm in "ABBA" * args.blocks:
        result = leg(arm, verify=False)
        legs.append({"arm": arm, **result})
    p50 = {arm: statistics.median(leg["p50_ms_per_layer"] for leg in legs if leg["arm"] == arm)
           for arm in ARMS}
    return {"calls_per_layer": {arm: len(names_of(tiles)) for arm, tiles in ARMS.items()},
            "rel_l2": errors, "leg_p50_median_ms_per_layer": p50, "speedup": p50["A"] / p50["B"],
            "rows_per_s_in_layer": {arm: 8000 / ms for arm, ms in p50.items()}, "legs": legs}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--legacy", required=True, type=Path)
    ap.add_argument("--fused", required=True, type=Path)
    ap.add_argument("--npy", required=True, type=Path)
    ap.add_argument("--layer", type=int, default=0)
    ap.add_argument("--engines", default="0,1")
    ap.add_argument("--blocks", type=int, default=2)
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=60, help="seconds per runner process")
    ap.add_argument("--max-rel-l2", type=float, default=0.01)
    args = ap.parse_args()
    if (min(args.blocks, args.rounds) < 1 or args.warmup < 1
            or not math.isfinite(args.timeout) or args.timeout <= 0
            or not math.isfinite(args.max_rel_l2) or args.max_rel_l2 <= 0):
        ap.error("blocks, rounds, warmup, timeout and max-rel-l2 must be positive and finite")
    paths = {"A": args.legacy, "B": args.fused}
    try:
        provenance = check_specs(paths, args.npy, args.layer)
        with device_lock() as fd:
            report = compare(paths, args, fd)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        ap.exit(1, f"shared-expert ABBA: {exc}\n{getattr(exc, 'stderr', '') or ''}")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    print(json.dumps({"boot_id": boot, "provenance": provenance, **report}, indent=2))


if __name__ == "__main__":
    main()
