#!/usr/bin/env python3
"""Exact base-vs-head matched ABBA benchmark for H18G Pal=1/Pal=2 packing and decode."""

import argparse
from dataclasses import asdict
import importlib.util
import json
from pathlib import Path
import platform
import statistics
import sys
from time import perf_counter_ns

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_pal_lut as head  # noqa: E402


def load_baseline(path: Path):
    spec = importlib.util.spec_from_file_location("ane_pal_lut_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_abba(base_fn, head_fn, rounds: int, verify_fn):
    # Warmup and bit-exact parity check before timing.
    ref = base_fn()
    got = head_fn()
    verify_fn(ref, got)
    base_ms, head_ms = [], []
    paired = []
    for _ in range(rounds):
        legs = []
        for arm in (0, 1, 1, 0):
            fn = base_fn if arm == 0 else head_fn
            t0 = perf_counter_ns()
            res = fn()
            t1 = perf_counter_ns()
            verify_fn(ref, res)
            ms = (t1 - t0) / 1e6
            (base_ms if arm == 0 else head_ms).append(ms)
            legs.append(ms)
        paired.append((legs[0] + legs[3]) / (legs[1] + legs[2]))
    return {
        "base_median_ms": round(statistics.median(base_ms), 4),
        "head_median_ms": round(statistics.median(head_ms), 4),
        "paired_median_speedup": round(statistics.median(paired), 4),
        "faster_pairs": f"{sum(r > 1.0 for r in paired)}/{rounds}",
        "base_ms": [round(x, 4) for x in base_ms],
        "head_ms": [round(x, 4) for x in head_ms],
        "paired_speedups": [round(x, 4) for x in paired],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--base-sha", default="unknown")
    p.add_argument("--head-sha", default="unknown")
    p.add_argument("--pack-shape", default="1024x2048")
    p.add_argument("--decode-shape", default="256x1024")
    p.add_argument("--rounds", type=int, default=7)
    p.add_argument("--output", type=Path)
    args = p.parse_args()

    pk, pn = (int(x) for x in args.pack_shape.split("x"))
    dk, dn = (int(x) for x in args.decode_shape.split("x"))
    base = load_baseline(args.baseline)
    rng = np.random.default_rng(7)
    results = {}

    for kind in (head.PAL_1, head.PAL_2):
        table = np.arange(head.table_entries(kind), dtype="<f2") - 5
        w_pack = table[rng.integers(len(table), size=(pk, pn))]
        d_ref = base.pal_descriptor(w_pack, kind, pk, pn)
        wire_ref = base.descriptor_bytes(d_ref)
        ref_dict = asdict(d_ref)

        def _check_desc(a, b, _ref_dict=ref_dict, _wire=wire_ref):
            if asdict(b) != _ref_dict:
                raise RuntimeError("PalDescriptor mismatch against baseline")
            if head.descriptor_bytes(b) != _wire:
                raise RuntimeError("descriptor wire bytes mismatch against baseline")

        pack_row = run_abba(
            lambda k=kind, w=w_pack: base.pal_descriptor(w, k, pk, pn),
            lambda k=kind, w=w_pack: head.pal_descriptor(w, k, pk, pn),
            args.rounds,
            _check_desc,
        )

        w_dec = w_pack[:dk, :dn]
        d_dec = head.pal_descriptor(w_dec, kind, dk, dn)
        wire_dec = head.descriptor_bytes(d_dec)
        dec_count = dk * dn
        u_ref = base.unpack_indices(d_dec.packed, dec_count, kind)
        unpack_row = run_abba(
            lambda k=kind, buf=d_dec.packed: base.unpack_indices(buf, dec_count, k),
            lambda k=kind, buf=d_dec.packed: head.unpack_indices(buf, dec_count, k),
            args.rounds,
            lambda a, b, _u=u_ref: None if b == _u else (_ for _ in ()).throw(
                RuntimeError("unpack_indices mismatch against baseline")),
        )

        p_ref, vals_ref = base.parse_descriptor(wire_dec)
        p_ref_dict = asdict(p_ref)

        def _check_parse(a, b, _pd=p_ref_dict, _vals=vals_ref):
            desc, vals = b
            if asdict(desc) != _pd or vals != _vals:
                raise RuntimeError("parse_descriptor mismatch against baseline")

        parse_row = run_abba(
            lambda buf=wire_dec: base.parse_descriptor(buf),
            lambda buf=wire_dec: head.parse_descriptor(buf),
            args.rounds,
            _check_parse,
        )

        results[f"Pal={kind}"] = {
            "pack_fp16_plane": pack_row,
            "unpack_indices": unpack_row,
            "parse_descriptor": parse_row,
        }

    report = {
        "scope": "host H18G Pal=1/Pal=2 weight packing, unpacking, and descriptor decode (not device throughput)",
        "base_sha": args.base_sha,
        "head_sha": args.head_sha,
        "pack_shape": [pk, pn],
        "decode_shape": [dk, dn],
        "rounds": args.rounds,
        "python": platform.python_version(),
        "numpy": np.__version__,
        "platform": platform.platform(),
        "results": results,
    }
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print("| Case | Base median (ms) | PR median (ms) | Paired A/B | Faster pairs |")
    print("| --- | ---: | ---: | ---: | ---: |")
    for pal_name, ops in results.items():
        for op_name, row in ops.items():
            shape = args.pack_shape if op_name == "pack_fp16_plane" else args.decode_shape
            print(f"| {pal_name} {op_name} ({shape}) | {row['base_median_ms']:.3f} | "
                  f"{row['head_median_ms']:.3f} | **{row['paired_median_speedup']:.2f}x** | "
                  f"{row['faster_pairs']} |")


if __name__ == "__main__":
    main()
