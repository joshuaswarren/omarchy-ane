#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""NE-03 / OPEN-ane-encgeo: deterministic mil-hwxc compile + digest gate
for the Parakeet encoder decode set.

Each case below is one encoder-surface program handed to mil-hwxc. The
PASS legs pin the emitted program-0.anec SHA-256, so a decode-set row that
silently drifts (or a derived row replaced by a real minted capture)
fails here instead of surprising a lab Mac run. The GAP legs pin the
diagnostic mil-hwxc emits where the decode set still has no row:

  * the literal [1,375,1024] spelling is outside the H13 unary envelope
    (the encoder's actual surfaces are [1,1024,375] and [1,375,4096],
    which do compile; the untransposed spelling needs a fresh mint),
  * the unbatched [375,128]@[128,749] encoder matmul is outside the H13
    matmul envelope — the decoded matmul coverage is batched-only,
  * the same activations on H14/H18 are outside the parity envelope —
    those geometries need M4/M6 minted captures.

mil-hwxc comes from ANE_HWX_MILHWXC (default: "mil-hwxc" on PATH). When
the compiler is absent every leg skips rather than failing, matching the
regen-leg convention in test_hwx_golden_drift.py.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

MILHWXC = os.environ.get("ANE_HWX_MILHWXC", "mil-hwxc")


def _milwxc():
    if Path(MILHWXC).exists():
        return MILHWXC
    from shutil import which
    found = which(MILHWXC)
    if found:
        return found
    pytest.skip(f"mil-hwxc not reachable (ANE_HWX_MILHWXC={MILHWXC!r})")


def _unary(op, shape):
    tensor = f"tensor<fp16, {shape}>"
    args = 'x = x, mode = string("EXACT")' if op == "gelu" else "x = x"
    return f"""program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>({tensor} x) {{
    {tensor} y = {op}({args})[name = string("y")];
  }} -> (y);
}}
"""


def _matmul(m, k, n):
    return f"""program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [{m}, {k}]> a, tensor<fp16, [{k}, {n}]> b) {{
    bool f = const()[name = string("f"), val = bool(false)];
    tensor<fp16, [{m}, {n}]> y = matmul(transpose_x = f, transpose_y = f, x = a, y = b)[name = string("y")];
  }} -> (y);
}}
"""


def _compile(mil_root, name, text, target):
    mil = mil_root / f"{name}.mil"
    out = mil_root / f"out-{name}"
    mil.write_text(text)
    return subprocess.run(
        [_milwxc(), "--mil", str(mil), "--model-root", str(mil_root),
         "--target", target, "--output", str(out)],
        capture_output=True, text=True, timeout=300), out


# Covered encoder surfaces -> expected program-0.anec sha256.
PASS_CASES = {
    "silu-1x1024x375": ("H13", _unary("silu", "[1, 1024, 375]"), "silu",
                        "904d7c34f6b5c78cdd808d703100c8c08e7fbeb84d3794c5aad13db63b22d9d9"),
    "silu-1x375x4096": ("H13", _unary("silu", "[1, 375, 4096]"), "silu",
                        "acf4d5d9987749926e24fadce2f21c8920459855b422684f55b5bac71f957c18"),
    # gelu rows are derived from the captured silu/sigmoid spells (the
    # LUT-unary task stream is op-invariant at a surface; the op lives in
    # the synthesized constant section). Pin the derived bytes; a minted
    # gelu capture row will legitimately change these digests.
    "gelu-1x1024x375": ("H13", _unary("gelu", "[1, 1024, 375]"), "gelu",
                        "309cc519ee5c2f996ccb09d0c1a448fd328f7e9d1fa5fe78deeded3618258830"),
    "gelu-1x375x4096": ("H13", _unary("gelu", "[1, 375, 4096]"), "gelu",
                        "f3ac56b07a53bf9aabecd3dcd3d7e786953711a4cf2051dabe8ddf5b8cba4e76"),
}

# Uncovered encoder shapes -> expected outside-envelope diagnostic.
GAP_CASES = {
    "silu-1x375x1024-literal": ("H13", _unary("silu", "[1, 375, 1024]"),
                                "h13.unary-outside-envelope"),
    "gelu-1x375x1024-literal": ("H13", _unary("gelu", "[1, 375, 1024]"),
                                "h13.unary-outside-envelope"),
    "matmul-375x128-128x749": ("H13", _matmul(375, 128, 749),
                               "h13.matmul-outside-envelope"),
    "silu-1x1024x375-h18": ("H18", _unary("silu", "[1, 1024, 375]"),
                            "h18.outside-parity-envelope"),
    "gelu-1x1024x375-h18": ("H18", _unary("gelu", "[1, 1024, 375]"),
                            "h18.outside-parity-envelope"),
}


@pytest.mark.parametrize("name", sorted(PASS_CASES))
def test_encoder_shape_compiles(name, tmp_path):
    target, text, want_op, want_sha = PASS_CASES[name]
    run, out = _compile(tmp_path, name, text, target)
    assert run.returncode == 0, f"{name}: {run.stdout}{run.stderr}"
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["artifactFormat"] == "anec"
    program = manifest["programs"][0]
    assert program["operation"] == want_op
    assert program["encoder"] == "h13-oracle-parity"
    got = hashlib.sha256((out / "program-0.anec").read_bytes()).hexdigest()
    assert got == want_sha, \
        f"{name}: program-0.anec digest {got} drifted from pinned {want_sha}"


@pytest.mark.parametrize("name", sorted(GAP_CASES))
def test_encoder_shape_gap_diagnostic(name, tmp_path):
    """Unminted geometries refuse cleanly with the documented code."""
    target, text, want_code = GAP_CASES[name]
    run, _ = _compile(tmp_path, name, text, target)
    assert run.returncode == 65, \
        f"{name}: expected compile refusal, got rc={run.returncode}\n{run.stdout}{run.stderr}"
    assert want_code in run.stderr, \
        f"{name}: expected {want_code} in stderr\n{run.stderr}"
