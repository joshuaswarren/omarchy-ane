#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Every number in the README, from data/<run>/result.json (the raw per-call wall and exec samples of one run).

usage: summarize.py <result.json> [--blocks N]

Each configuration ran N ABBA blocks (serial list list serial) of --repeats calls per arm, so a block holds 200 serial and 200 list samples,
pooled in arm order; the per-block speedup is the list-over-serial ratio of the block's median wall times.
"""
import json
import statistics
import sys


def med(x):
    return statistics.median(x)


def block_speedups(arms, blocks):
    n = len(arms["serial"]["wall_us"]) // blocks
    return [med(arms["serial"]["wall_us"][i * n:(i + 1) * n]) / med(arms["list"]["wall_us"][i * n:(i + 1) * n]) for i in range(blocks)]


def summarize(result, blocks=3):
    out = {}
    for name, arms in result["raw"].items():
        s, l = arms["serial"], arms["list"]
        sw, lw, se, le = med(s["wall_us"]), med(l["wall_us"]), med(s["exec_us"]), med(l["exec_us"])
        bs = block_speedups(arms, blocks)
        out[name] = {"serial_wall": sw, "list_wall": lw, "serial_exec": se, "list_exec": le, "wall_speedup": sw / lw,
                     "block_speedups": bs, "host_us_serial": sw - se, "host_us_list": lw - le,
                     "n_per_mode": len(s["wall_us"]), "digests": sorted(set(s["sha"]) | set(l["sha"]))}
    if "chain" in out and "chainr" in out:
        c, r = out["chain"], out["chainr"]
        out["_cross"] = {"serial_chainr_vs_chain_wall": r["serial_wall"] / c["serial_wall"] - 1,
                         "list_chainr_vs_chain_wall": r["list_wall"] / c["list_wall"] - 1,
                         "serial_chain_to_list_chainr": c["serial_wall"] / r["list_wall"]}
    return out


def main(argv):
    path = argv[1]
    blocks = int(argv[argv.index("--blocks") + 1]) if "--blocks" in argv else 3
    res = json.load(open(path))
    print("link edge:", res.get("link_edge"), "| probe:", res.get("link_probe"))
    for k, v in summarize(res, blocks).items():
        print(k, json.dumps(v, indent=None, default=lambda x: round(x, 4)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
