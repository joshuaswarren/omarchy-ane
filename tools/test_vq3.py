#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Self-test for tools/vq3.py: Forge 0.2 "vector 2x64 + pcs" pack/dequant.

Pure host check, no hardware: loads vq3.py by path and pins the format
contract (layout, scales, index domain), the roundtrip SNR floor ANEMLL
measured for 2x64 (~15 dB on Gaussian weights), bit-exact 6-bit packing,
determinism, and the refusal cases.
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vq3", REPO / "tools" / "vq3.py")
vq3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vq3)

fails = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, detail)
    if not cond:
        fails.append(name)


rng = np.random.default_rng(20261205)

# 1. Contract inverse: a dequantized matrix's normalized pairs are codebook
# rows, so nearest-assignment on (dequant/scales) must reproduce idx bitwise
# (fp16-exact operands make the fp32 mul/div lossless). This is the exact
# roundtrip the format actually guarantees - pack re-derives scales from the
# weight, so full pack() of a dequantized matrix is NOT idempotent.
lut = (rng.random((64, 2)).astype(np.float32) - 0.5).astype(np.float16)
cout, cin = 64, 128
idx0 = rng.integers(0, 64, size=(cout // 2, cin)).astype(np.uint8)
scales0 = rng.random(cout).astype(np.float16)
scales0[scales0 == 0] = 1
w = vq3.dequant(idx0, lut, scales0)
wn = w.astype(np.float32) / scales0.astype(np.float32)[:, None]
pairs = wn.reshape(cout // 2, 2, cin).transpose(0, 2, 1).reshape(-1, 2)
check("dequant/scales pairs are codebook rows",
      np.array_equal(pairs, lut[idx0.reshape(-1)].astype(np.float32)))
check("assign recovers idx bitwise",
      np.array_equal(vq3.assign(pairs, lut).reshape(idx0.shape), idx0))
idx, lut2, scales = vq3.pack(w, lut=lut)
check("supplied codebook kept fp16-exact", np.array_equal(lut2, lut))
check("scales equal fp16 row RMS",
      np.array_equal(scales, np.sqrt((w**2).mean(1)).astype(np.float16)))

# 2. Gaussian matrix: fitted codebook lands the published ~15 dB band.
w = rng.standard_normal((512, 2048)).astype(np.float32)
idx, lut, scales = vq3.pack(w)
wq = vq3.dequant(idx, lut, scales)
s = vq3.snr(w, wq)
check("gaussian SNR in the 2x64 band", 12.0 < s < 22.0, f"{s:.2f} dB")
check("idx domain < 64", idx.dtype == np.uint8 and int(idx.max()) < 64)
check("lut shape fp16", lut.shape == (64, 2) and lut.dtype == np.float16)
check("idx shape", idx.shape == (256, 2048))
check("bits/weight ~= 3", abs(vq3.bits_per_weight(512, 2048) - 3.14) < 0.2,
      f"{vq3.bits_per_weight(512, 2048):.3f}")

# 3. Dequant applies the contract literally: W[2g+k,j] = lut[idx[g,j],k]*s[2g+k].
g, j = 7, 11
check("contract W[2g+k,j] = lut[idx]*scale",
      np.array_equal(wq[2 * g:2 * g + 2, j],
                     lut[idx[g, j]].astype(np.float32)
                     * scales[2 * g:2 * g + 2].astype(np.float32)))

# 4. 6-bit stream round-trips exactly and takes 3/4 bytes per index.
raw = vq3.pack6(idx)
check("pack6 length", len(raw) == (idx.size // 4) * 3)
check("pack6/unpack6 roundtrip",
      np.array_equal(vq3.unpack6(raw, idx.size).reshape(idx.shape), idx))
try:
    vq3.unpack6(raw[:10], idx.size)
    check("unpack6 short input refuses", False)
except ValueError:
    check("unpack6 short input refuses", True)
try:
    vq3.pack6(np.full(4, 64, np.uint8))
    check("pack6 refuses index >= 64", False)
except ValueError:
    check("pack6 refuses index >= 64", True)

# 5. Determinism: same matrix, same seed -> identical artifacts.
idx_b, lut_b, scales_b = vq3.pack(w)
check("deterministic pack", np.array_equal(idx, idx_b) and np.array_equal(lut, lut_b))

# 6. Refusals.
for name, bad in [("odd Cout", np.zeros((63, 8), np.float32)),
                  ("non-finite", np.full((64, 8), np.nan, np.float32)),
                  ("1-d", np.zeros(64, np.float32))]:
    try:
        vq3.pack(bad)
        check(f"refuses {name}", False)
    except ValueError:
        check(f"refuses {name}", True)

# 7. Zero rows: scale 1 like the Forge fitter; the row dequants to its
# centroid column verbatim (the pair partner dictates the chosen centroid).
w = rng.standard_normal((64, 64)).astype(np.float32)
w[5] = 0
idx, lut, scales = vq3.pack(w)
check("zero row scale is 1", scales[5] == np.float16(1.0))
check("zero row dequants to its centroid column",
      np.array_equal(vq3.dequant(idx, lut, scales)[5], lut[idx[2], 1]))

print(f"\n{len(fails)} failure(s)" if fails else "\nall checks passed")
sys.exit(1 if fails else 0)
