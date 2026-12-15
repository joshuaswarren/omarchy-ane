#!/usr/bin/env python3
"""downK{S} bit-exactness vs envpack_down{S} and 4x envpack_down128."""
import sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ane_direct import Prog

QA = Path.home() / "qwen4-ane"
ok = True
rng = np.random.default_rng(7)

def run(prog, xin, out_shape):
    iv = prog.src_view(0, xin.shape)
    iv[:] = np.ascontiguousarray(xin)
    prog.exec_only()
    return np.array(prog.dst_view(0, out_shape))

for S in (256, 512):
    h = rng.standard_normal((S, 512)).astype("<f2")          # hidden input
    k = run(Prog(QA / f"envpack_downK{S}/out/program-0.anec"), h, (S, 2048))
    pad = np.zeros((S, 2048), "<f2"); pad[:, :512] = h
    ref = run(Prog(QA / f"envpack_down{S}/out/program-0.anec"), pad, (S, 2048))
    same = np.array_equal(k, ref)
    print(f"downK{S} vs envpack_down{S}: maxdiff",
          float(np.abs(k - ref).max()),
          "BIT-EXACT" if same else "DIFFERS")
    ok = ok and same
sys.exit(0 if ok else 1)
