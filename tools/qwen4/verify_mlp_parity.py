#!/usr/bin/env python3
"""Numeric-parity verification for the Qwen4 MLP ANE packs.

Runs on the ANE host (jw16). Stage-wise: feeds x.npy through every
matmul anec via ane-run and diffs against the fp64 oracle built from the
real weights. End-to-end: drives session_mlp.py --chain --save-out and
compares the chained 2048-element product against

    y = Wd @ (silu(Wg @ x) * (Wu @ x))

Tolerance: each stage is fp16 (matmul accumulates fp32, rounds once);
expect per-stage maxabs <= ~1e-3 and end-to-end <= ~0.02 from honest
fp16 accumulation. A mismatch >> that means a packing/layout bug, not
rounding.

Usage:
    verify_mlp_parity.py BASE_DIR WEIGHTS_DIR ANE_RUN [SESSION_MLP SESSION_BIN]
    BASE_DIR     session_mlp base (mm_gate/ mm_up/ silu_mul/ mm_down/)
    WEIGHTS_DIR  gate.npy up.npy down.npy x.npy
    ANE_RUN      path to the ane-run binary
    optional session_mlp.py + ane-session paths enable the e2e check.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

STRIDE = 32
TOL_STAGE = 3e-3
TOL_E2E = 0.03


def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros(v.shape[0] * STRIDE, dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()


def unpack(raw):
    return np.frombuffer(raw, dtype="<f2")[:512 * STRIDE:STRIDE].astype(np.float64)


def run(ane_run, anec, ins, work):
    outf = work / "out.f16"
    args = [ane_run, "--anec", str(anec)]
    for k, payload in enumerate(ins):
        f = work / f"in{k}.f16"
        f.write_bytes(payload)
        args += ["--in", f"{k}={f}"]
    args += ["--out", f"0={outf}", "--repeat", "1"]
    r = subprocess.run(["flock", "-w", "60", "/var/tmp/ane-run.lock",
                        "timeout", "120"] + args,
                       capture_output=True, text=True, timeout=180)
    if r.returncode:
        raise RuntimeError(f"{anec}: {r.stdout}{r.stderr}"[-300:])
    return outf.read_bytes()


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    base, wdir, ane_run = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    x = np.load(wdir / "x.npy")
    wg = np.load(wdir / "gate.npy").astype(np.float64)
    wu = np.load(wdir / "up.npy").astype(np.float64)
    wd = np.load(wdir / "down.npy").astype(np.float64)
    fails = []

    work = Path(tempfile.mkdtemp(prefix="mlp-parity-"))
    # per-slice matmul parity (gate/up K-slices, down N-slices)
    for pk, w, sl in (("mm_gate", wg, "col"), ("mm_up", wu, "col"),
                      ("mm_down", wd, "row")):
        for i in range(4):
            anec = base / pk / "out" / f"program-{i}.anec"
            if sl == "col":
                ref = w[:, 512 * i:512 * i + 512] @ x[512 * i:512 * i + 512].astype(np.float64)
                got = unpack(run(ane_run, anec, [pack(x[512 * i:512 * i + 512])], work))
            else:
                ref = w[512 * i:512 * i + 512, :] @ x[:512].astype(np.float64)
                got = unpack(run(ane_run, anec, [pack(x[:512])], work))
            tag = f"{pk}/program-{i}"
            if got.shape != ref.shape:
                # A truncated anec output is a parity failure, not a
                # broadcast ValueError from `got - ref`.
                print(f"{tag}: {got.size} lanes, want {ref.size}")
                fails.append(f"{tag}-shape")
                continue
            if not np.all(np.isfinite(got)):
                print(f"{pk}/program-{i}: NON-FINITE output")
                fails.append(f"{pk}/program-{i}-nan")
                continue
            d = float(np.abs(got - ref).max())
            print(f"{tag}: maxdiff {d:.5f}")
            if d > TOL_STAGE:
                fails.append(tag)
    # end-to-end chain check (optional)
    if len(sys.argv) >= 6:
        smlp, sbin = sys.argv[4], sys.argv[5]
        out_path = work / "chain.out"
        r = subprocess.run(
            [sys.executable, smlp, sbin, str(base), str(wdir / "x.npy"),
             "--rounds", "3", "--chain", "--save-out", str(out_path)],
            capture_output=True, text=True, timeout=600)
        if r.returncode or not out_path.exists():
            print("chain run failed:", (r.stdout + r.stderr)[-300:])
            fails.append("chain-run")
        else:
            g, u = wg @ x, wu @ x
            ref = wd @ (g / (1 + np.exp(-g)) * u)
            surf = np.fromfile(out_path, dtype="<f2")
            got = surf[::STRIDE][:2048].astype(np.float64)
            if got.shape != ref.shape:
                # Same refusal as the stage loop: a short chain output is a
                # failure, not a broadcast crash.
                print(f"end-to-end chain: {got.size} lanes, want {ref.size}")
                fails.append("chain-shape")
            else:
                if not np.all(np.isfinite(got)):
                    print("end-to-end chain: NON-FINITE output")
                    fails.append("chain-nan")
                    d = float("inf")
                else:
                    d = float(np.abs(got - ref).max())
                print(f"end-to-end chain vs fp64 oracle: maxdiff {d:.5f}")
                if d > TOL_E2E:
                    fails.append("chain-oracle")
    if fails:
        print("PARITY-FAIL:", ", ".join(fails))
        sys.exit(1)
    print("PARITY-OK")


if __name__ == "__main__":
    main()
