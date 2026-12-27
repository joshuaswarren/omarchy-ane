"""fit_codebook's vectorized scatter must reproduce the add.at loop bit for
bit -- including the fp32 first iteration and early-exit on a stable
assignment."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import vq3


def reference_fit(pairs, iters=40, seed=0, fit_sample=300_000):
    """Verbatim port of the retired Lloyd loop: full `iters`, np.add.at
    scatters in index order, no early exit."""
    x = np.asarray(pairs, dtype=np.float32).reshape(-1, vq3.VEC)
    rng = np.random.default_rng(seed)
    if len(x) > fit_sample:
        x = x[rng.choice(len(x), fit_sample, replace=False)]
    xc = x - x.mean(0)
    _, _, vt = np.linalg.svd(xc[: min(len(xc), 65536)], full_matrices=False)
    proj = (xc @ vt[0]) if len(vt) else xc[:, 0]
    q = np.quantile(proj, np.linspace(1.0 / (2 * vq3.ENTRIES), 1 - 1.0 / (2 * vq3.ENTRIES), vq3.ENTRIES))
    span = max(float(q[-1] - q[0]), 1e-6)
    c = np.stack([x[np.argmin(np.abs(proj - qq))] for qq in np.sort(q)])
    c = c + rng.uniform(-span * 1e-3, span * 1e-3, c.shape).astype(np.float32)
    for _ in range(iters):
        lab = vq3._nearest_pairs(x, c)
        num = np.zeros_like(c)
        den = np.zeros(vq3.ENTRIES, dtype=np.float64)
        np.add.at(num, lab, x)
        np.add.at(den, lab, 1.0)
        c = np.where(den[:, None] > 0, (num / np.maximum(den[:, None], 1e-30)), c)
    return c.astype(np.float16).astype(np.float32)


class TestFitScatter:
    @pytest.mark.parametrize("n", [64, 1024, 20001])
    @pytest.mark.parametrize("seed", [0, 7, 42])
    def test_fitted_lut_identical_to_add_at_oracle(self, n, seed):
        rng = np.random.default_rng(seed)
        pairs = (rng.standard_normal((n, 2)) * rng.uniform(0.1, 4.0, (n, 2))).astype(np.float32)
        got = vq3.fit_codebook(pairs, iters=40, seed=seed)
        want = reference_fit(pairs, iters=40, seed=seed)
        assert np.array_equal(got, want)

    def test_first_iteration_num_stays_fp32(self, monkeypatch):
        """iter 0's num is fp32 (c promotes to fp64 only after the first
        update) -- the fp64 bincount path must not silently take it over."""
        calls = {"add.at": 0, "bincount": 0}
        real_at, real_bc = np.add.at, np.bincount

        def at(a, i, v):
            calls["add.at"] += 1
            return real_at(a, i, v)

        def bc(*a, **k):
            calls["bincount"] += 1
            return real_bc(*a, **k)

        monkeypatch.setattr(np.add, "at", at)
        monkeypatch.setattr(np, "bincount", bc)
        rng = np.random.default_rng(3)
        vq3.fit_codebook(rng.standard_normal((256, 2)).astype(np.float32), iters=2, seed=3)
        assert calls["add.at"] == 1  # exactly the fp32 first-iteration scatter
        assert calls["bincount"] >= 2  # fp64 num columns + den on later iters

    def test_early_exit_fires_on_stable_assignment(self, monkeypatch):
        """When an iteration reproduces the previous assignment, the fit
        stops -- the centroid update would be identical forever after."""
        seen = {}
        def fixed(x, c):
            seen["x"] = x
            seen["calls"] = seen.get("calls", 0) + 1
            return np.zeros(len(x), dtype=np.intp)  # every pair -> centroid 0
        monkeypatch.setattr(vq3, "_nearest_pairs", fixed)
        rng = np.random.default_rng(0)
        out = vq3.fit_codebook(rng.standard_normal((32, 2)), iters=40, seed=0)
        assert seen["calls"] == 3  # fp32 round, fp64 round, fp64 repeat, stop
        x = seen["x"]
        # Sequential fp64 accumulation, the order bincount's weight path runs.
        total = np.zeros(2)
        for v in x:
            total += v
        want0 = (total / len(x)).astype(np.float16).astype(np.float32)
        assert np.array_equal(out[0], want0)

    def test_pack_end_to_end_unchanged(self):
        rng = np.random.default_rng(5)
        w = rng.standard_normal((256, 512)).astype(np.float32)
        idx, lut, scales = vq3.pack(w, iters=40, seed=5)
        ref_lut = reference_fit(
            (w / vq3.row_scales(w)[:, None]).reshape(128, 2, 512).transpose(0, 2, 1).reshape(-1, 2),
            iters=40, seed=5)
        assert np.array_equal(lut, ref_lut)
