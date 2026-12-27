#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Matched ABBA timing of ane.model.predict in two versions of the Python binding.

Host only: tools/ane_predict_host.c stands in for libane_python.so. It tiles and
untiles with the real libane and leaves out the ANE, so a time here is all that
predict costs besides the ANE call. Both versions must send the same bytes and
return the same arrays. Needs numpy and construct.

  ane_predict_abba.py --before OLD/__init__.py --after NEW/__init__.py --lib predict_host.so PROGRAM.anec ...

The range is the middle 80% of the speedups of the single ABBA rounds.
"""
import argparse
import ctypes
import importlib.util
import os
import statistics
import time

import numpy as np

ROUNDS = 40
SAMPLE_NS = 2_000_000


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sent(model):
    """The bytes of every input surface."""
    host_input = model.driver.lib.host_input
    host_input.restype, host_input.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint32]
    return [ctypes.string_at(host_input(model.handle, i), n * c * plane)
            for i, (n, c, _, _, plane, _) in enumerate(model.src_nchw)]


def sample(model, inputs, reps):
    start = time.perf_counter_ns()
    for _ in range(reps):
        model.predict(inputs)
    return (time.perf_counter_ns() - start) / reps / 1000


def compare(before, after, path):
    models = [module.model(path, lib_path=os.path.abspath(args.lib)) for module in (before, after)]
    rng = np.random.default_rng(0)
    inputs = [rng.random(shape[:4], np.float32).astype(np.float16) for shape in models[0].src_nchw]
    results = [([out.tobytes() for out in model.predict(inputs)], sent(model)) for model in models]
    if results[0] != results[1]:
        raise SystemExit(f"{path}: the two versions differ in what they send or return")
    reps = max(1, int(SAMPLE_NS / 1000 / sample(models[0], inputs, 20)))
    times, ratios = ([], []), []
    for _ in range(ROUNDS):
        a1, b1, b2, a2 = (sample(models[i], inputs, reps) for i in (0, 1, 1, 0))
        times[0].extend((a1, a2))
        times[1].extend((b1, b2))
        ratios.append((a1 + a2) / (b1 + b2))
    ratios.sort()
    a, b = map(statistics.median, times)
    size = sum(x.nbytes for x in inputs)
    print(f"| {path} | {size} | {a:.2f} | {b:.2f} | {a / b:.2f}x | {ratios[ROUNDS // 10]:.2f} to {ratios[-1 - ROUNDS // 10]:.2f} |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("before", "after", "lib"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("programs", nargs="+")
    args = parser.parse_args()
    versions = load("ane_before", args.before), load("ane_after", args.after)
    print("| program | input bytes | before, us | after, us | speedup | range |\n|---|---|---|---|---|---|")
    for program in args.programs:
        compare(*versions, program)
