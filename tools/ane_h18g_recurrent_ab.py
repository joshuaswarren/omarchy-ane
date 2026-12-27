#!/usr/bin/env python3
r"""Matched ABBA checks for H18G palette lowering and recurrent residency.

Host compiler path (no ANE device):
    python tools/ane_h18g_recurrent_ab.py pack --kdim 1024 --ndim 1024

Device path (run on the target boot, with exclusive ANE access):
    flock -w 60 /var/tmp/ane-run.lock python tools/ane_h18g_recurrent_ab.py \
        resident chain.json --laps 6

Use a static ane_chain spec with valid, staged ANEP packs. To create
repeatable slot pressure without aliasing IOVA, use e.g. four disjoint
programs on one engine with resident_slots=3 (a software cap). The
benchmark does not rewrite pack addresses or expand the hardware limit.
The same packs, inputs and call order run in both arms. Compare actual
FREE/retain counts and lap wall time, not physical SRAM hits/DRAM bytes.
"""

import argparse
import json
import platform
import statistics
import time
from pathlib import Path

import ane_chain
import ane_pal_lut as pal


def abba(labels, rounds):
    a, b = labels
    for _ in range(rounds):
        yield from (a, b, b, a)


def pack_ab(kdim, ndim, rounds):
    import numpy as np

    rng = np.random.default_rng(0)
    result = {}
    for kind in (pal.PAL_1, pal.PAL_2):
        # Exactly representable weights with intentionally non-sorted first-use LUT order.
        table = np.arange(pal.table_entries(kind), dtype="<f2") - 5
        weights = table[rng.integers(len(table), size=(kdim, ndim))]
        inputs = {"scalar": weights.ravel().tolist(), "fp16_plane": weights}
        expected = pal.pal_descriptor(inputs["scalar"], kind, kdim, ndim)
        wire = pal.descriptor_bytes(expected)
        pal.pal_descriptor(weights, kind, kdim, ndim)  # untimed warmup
        samples = {arm: [] for arm in inputs}
        for arm in abba(tuple(inputs), rounds):
            start = time.perf_counter()
            got = pal.pal_descriptor(inputs[arm], kind, kdim, ndim)
            samples[arm].append(time.perf_counter() - start)
            if got != expected or pal.descriptor_bytes(got) != wire:
                raise RuntimeError(f"{arm}: Pal={kind} descriptor disagrees with the scalar arm")
        medians = {key: statistics.median(values) for key, values in samples.items()}
        result[f"Pal={kind}"] = {"seconds": samples, "median_seconds": medians,
                                "host_lowering_speedup": medians["scalar"] / medians["fp16_plane"],
                                "wire_bytes": len(wire), "descriptor_id": expected.descriptor_id}
    return {"shape": [kdim, ndim], "numpy": np.__version__, "palettes": result}


def resident_ab(spec, *, laps, rounds, opener=ane_chain.open_resident, warmup=1):
    samples = {"lru": [], "recurrent": []}
    expected = None
    for arm in abba(tuple(samples), rounds):
        # Never time teardown or file-output writes; the benchmark is warm
        # repeats inside the same resident session. Open a fresh one per leg.
        runner = ane_chain.ChainRunner({**spec, "eviction": arm, "emit": {}}, opener)
        try:
            for _ in range(warmup):
                runner.run(keep_open=True)
            keys = ("retained", "evicted", "calls")
            before = {key: sum(s[key] for s in runner.stats.values()) for key in keys}
            offset = len(runner.report)
            times = []
            for _ in range(laps):
                start = time.perf_counter()
                runner.run(keep_open=True)
                times.append(time.perf_counter() - start)
            counts = {key: sum(s[key] for s in runner.stats.values()) - before[key] for key in keys}
            # Report entries can arrive in either engine order. Preserve lap
            # boundaries and compare each step's digest with the LRU control.
            nsteps = len(spec["steps"])
            digests = [tuple((e["step"], e["digest"]) for e in sorted(
                runner.report[i:i + nsteps], key=lambda e: e["step"]))
                for i in range(offset, len(runner.report), nsteps)]
            if expected is None:
                expected = digests
            if digests != expected:
                raise RuntimeError(f"{arm}: resident chain digests disagree with the LRU control")
            samples[arm].append({"lap_seconds": times, **counts})
        finally:
            runner.close()
    medians = {arm: statistics.median(t for leg in legs for t in leg["lap_seconds"])
               for arm, legs in samples.items()}
    return {"arms": samples, "median_lap_seconds": medians,
            "digests_match": True, "median_wall_speedup": medians["lru"] / medians["recurrent"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    pack = sub.add_parser("pack", help="compare scalar and fp16 ndarray lowering")
    pack.add_argument("--kdim", type=int, default=1024)
    pack.add_argument("--ndim", type=int, default=1024)
    pack.add_argument("--rounds", type=int, default=1, help="ABBA rounds")
    resident = sub.add_parser("resident", help="compare LRU and recurrent residency on target")
    resident.add_argument("spec", type=Path)
    resident.add_argument("--laps", type=int, default=6, help="timed laps per leg")
    resident.add_argument("--rounds", type=int, default=1, help="ABBA rounds")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if args.mode == "pack":
        if min(args.kdim, args.ndim) < 1:
            parser.error("weight dimensions must be positive")
        report = pack_ab(args.kdim, args.ndim, args.rounds)
    else:
        spec = json.loads(args.spec.read_text())
        if args.laps < 1 or not spec["steps"]:
            parser.error("resident replay needs positive laps and a nonempty chain")
        report = resident_ab(spec, laps=args.laps, rounds=args.rounds)
        report["boot_id"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        report["engines"] = spec["engines"]
        report["spec"] = str(args.spec)
    report["kernel"] = platform.release()
    report["machine"] = platform.machine()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
