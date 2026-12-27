#!/usr/bin/env python3
"""Background load for one arm, at most 120 s: `spin` keeps one core busy without memory traffic; `mem` copies a
256 MiB array back and forth, which streams through DRAM."""
import sys
import time

END = time.monotonic() + 120
if sys.argv[1] == "spin":
    while time.monotonic() < END:
        for _ in range(200000):
            pass
elif sys.argv[1] == "mem":
    import numpy as np

    a = np.ones(32 * 1024 * 1024, dtype=np.float64)
    b = np.empty_like(a)
    while time.monotonic() < END:
        np.copyto(b, a)
        np.copyto(a, b)
else:
    raise SystemExit(f"unknown load {sys.argv[1]}")
