#!/usr/bin/env python3
"""Host checks for tools/staged-qwen/compare_denominator.py. No device.

The tool pairs a Linux staged-Qwen bench json with the macOS ANE denominator
over the same (pass, prompt_idx) grid, prints per-metric medians, the
Linux/macOS ratio and a paired-bootstrap CI. Fixtures are tiny fabricated
benches; the bootstrap is seeded (rng 0) so the JSON shape and the identical-
file ratio are stable.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/staged-qwen/compare_denominator.py"


def bench(path: Path, scale: float = 1.0, *, passes=(0, 1), prompts=(0, 1)):
    recs = []
    for p in passes:
        for q in prompts:
            recs.append({
                "pass": p, "prompt_idx": q,
                "ttft_s": 0.20 * scale + p * 0.001,
                "decode_tok_rate": 20.0 / scale + q * 0.1,
                "e2e_s": 1.5 * scale + q * 0.01,
            })
    path.write_text(json.dumps({"per_prompt": recs}))
    return path


def run_tool(*argv) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *argv],
                          capture_output=True, text=True)


def test_identical_sides_ratio_one(tmp_path):
    lin = bench(tmp_path / "lin.json")
    mac = bench(tmp_path / "mac.json")
    r = run_tool("--linux", lin, "--macos", mac)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    for m in ("decode_tok_rate", "ttft_s", "e2e_s"):
        assert out[m]["ratio_linux_over_macos"] == 1.0
        lo, hi = out[m]["ratio_ci95"]
        assert lo <= 1.0 <= hi
        assert out[m]["linux_median"] == out[m]["macos_median"]


def test_scaled_side_scales_ratio(tmp_path):
    lin = bench(tmp_path / "lin.json", scale=2.0)
    mac = bench(tmp_path / "mac.json", scale=1.0)
    r = run_tool("--linux", lin, "--macos", mac)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    # ttft_s and e2e_s scale with `scale`; decode_tok_rate inverts it.
    assert out["ttft_s"]["linux_median"] > out["ttft_s"]["macos_median"]
    assert out["decode_tok_rate"]["linux_median"] < out["decode_tok_rate"]["macos_median"]
    for m in ("ttft_s", "e2e_s"):
        lo, hi = out[m]["ratio_ci95"]
        assert lo > 1.0


def test_grid_mismatch_refused(tmp_path):
    lin = bench(tmp_path / "lin.json", passes=(0, 1))
    mac = bench(tmp_path / "mac.json", passes=(0,))  # different grid
    r = run_tool("--linux", lin, "--macos", mac)
    assert r.returncode != 0
    assert "same (pass, prompt) grid" in (r.stderr + r.stdout)


def test_median_is_per_pass_not_per_prompt(tmp_path):
    # Repetition = pass; median is taken per pass over the prompts in it.
    lin = bench(tmp_path / "lin.json")
    mac = bench(tmp_path / "mac.json")
    r = run_tool("--linux", lin, "--macos", mac)
    out = json.loads(r.stdout)
    # decode_tok_rate rows: 20.0 (p0q0), 20.1 (p0q1), 20.0 (p1q0), 20.1 (p1q1)
    # -> median over all four = 20.05.
    assert abs(out["decode_tok_rate"]["linux_median"] - 20.05) < 1e-9
