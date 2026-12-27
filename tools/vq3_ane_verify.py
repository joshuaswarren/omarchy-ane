#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""End-to-end check of tools/vq3.py on real ANE hardware.

Two phases:

    --emit DIR  W.npy   write DIR/matvec.mil + DIR/model/weights.bin for the
                        proven [1,2048] x [512,2048]^T -> [1,512] matmul fam,
                        the weight baked as the fp16 blob at BLOBFILE offset 64
                        (mil-hwxc reads a 24-byte 0xDEADBEEF subheader there;
                        payload offset is absolute)
    --exec DIR  X.npy   on the ANE host (m1max-host, libane via ANE_LIBANE or
                        ./ane_direct.py's own lookup): run DIR/out/*.anec in
                        manifest dispatch order over strided fp16 surfaces,
                        then compare product vs the fp64 golden X @ W^T with
                        the gate_h13_matvec ulp band

Typical flow:

    host$ vq3.py pack w512x2048.npy w512x2048          # -> .vq3.npz
    host$ vq3.py dequant w512x2048.vq3.npz w_deq.npy
    host$ vq3_ane_verify.py --emit case w_deq.npy
    macOS$ mil-hwxc --mil case/matvec.mil --model-root case/model \
             --target H13 --output case/out
    m1max-host$  vq3_ane_verify.py --exec case x.npy
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from pathlib import Path

import numpy as np

BLOB_MAGIC = 0xDEADBEEF
BLOB_SUBHDR = 24
STRIDE = 32  # fp16 words per 64-byte surface channel


def emit(case_dir: Path, w: np.ndarray) -> None:
    w = np.asarray(w, dtype=np.float16)
    if w.shape != (512, 2048):
        raise ValueError(f"the proven fam fixes W at [512,2048], got {w.shape}")
    case = Path(case_dir)
    (case / "model").mkdir(parents=True, exist_ok=True)
    blob = w.tobytes()
    header = bytearray(128)
    # 24-byte subheader at the BLOBFILE offset (64): magic, count, len, absolute payload offset.
    struct.pack_into("<IIQQ", header, 64, BLOB_MAGIC, 1, len(blob), 128)
    (case / "model/weights.bin").write_bytes(bytes(header) + blob)
    (case / "matvec.mil").write_text(
        "program(1.3)\n[buildInfo = dict<string, string>({})]\n{\n"
        "  func main<ios18>(tensor<fp16, [1, 2048]> x) {\n"
        '    bool f = const()[name = string("f"), val = bool(false)];\n'
        '    bool ty = const()[name = string("ty"), val = bool(true)];\n'
        '    tensor<fp16, [512, 2048]> w = const()[name = string("w"), '
        'val = tensor<fp16, [512, 2048]>(BLOBFILE(path = '
        'string("@model_path/weights.bin"), offset = uint64(64)))];\n'
        '    tensor<fp16, [1, 512]> product = matmul(transpose_x = f, '
        'transpose_y = ty, x = x, y = w)[name = string("product")];\n'
        "  } -> (product);\n}\n")
    (case / "out").mkdir(exist_ok=True)
    print(f"emitted {case}/matvec.mil + model/weights.bin ({len(blob)}B payload)")


def pack_surface(values: np.ndarray, alloc: int) -> np.ndarray:
    """Strided fp16 input surface: one value per 64-byte channel."""
    values = np.asarray(values, dtype="<f2")
    if alloc % 2:
        # an odd allocation drops its last byte in the // 2 below, silently
        # shrinking the surface the program was told to expect
        raise ValueError(f"allocation must be a whole number of fp16 words, got {alloc} bytes")
    out = np.zeros(alloc // 2, dtype="<f2")
    end = len(values) * STRIDE
    if end > out.size:
        # numpy would refuse the strided assignment with a shape-mismatch
        # traceback; name the two sizes instead
        raise ValueError(
            f"{len(values)} values need {end} fp16 words but the surface allocates {out.size}")
    out[:end:STRIDE] = values
    return out


def read_surface(raw, n: int) -> np.ndarray:
    if isinstance(raw, (bytes, bytearray, memoryview)) or np.asarray(raw).dtype == np.uint8:
        surf = np.frombuffer(bytes(raw), dtype="<f2")
    else:
        surf = np.asarray(raw, dtype="<f2")
    return surf[: n * STRIDE:STRIDE].astype(np.float64)


def run_case(case: Path, x: np.ndarray, libane: Path | None):
    if libane:
        os.environ["ANE_LIBANE"] = str(libane)
    sys.path.insert(0, str(Path(__file__).resolve().parent / "qwen4"))
    import ane_direct  # noqa: E402
    manifest = json.loads((case / "out/manifest.json").read_text())
    outs: dict[str, np.ndarray] = {}
    final = None
    for pi in manifest["dispatchPlan"]:
        p = manifest["programs"][pi]
        prog = ane_direct.Prog(case / "out" / p["file"])
        ins = []
        for spec in p["inputs"]:
            name = spec["name"]
            if "slice" in spec:
                sl = spec["slice"]
                ins.append(pack_surface(
                    x[sl["elementOffset"]:sl["elementOffset"] + sl["elementCount"]],
                    spec["allocationBytes"]))
            else:
                ins.append(outs[name])
        dst = np.zeros(p["outputs"][0]["allocationBytes"], dtype=np.uint8)
        prog.exec(ins, [dst])
        prog.free()
        outs[p["outputs"][0]["name"]] = dst
        final = p["outputs"][0]
    return read_surface(outs[final["name"]], int(np.prod(final["shape"])))


def to_half_away(d: float) -> np.float16:
    h = np.float16(d)
    if float(h) == d:
        return h
    lo, hi = (h, np.nextafter(h, np.float16(np.inf))) if float(h) < d \
        else (np.nextafter(h, np.float16(-np.inf)), h)
    if (float(lo) + float(hi)) / 2 == d:
        return hi if d > 0 else lo
    return h


def half_away(d64: np.ndarray) -> np.ndarray:
    """to_half_away for a whole fp64 lane vector; identical bits per lane.

    Every branch of the scalar helper is one elementwise op on the same
    fp64/fp16 values: the RN-even cast, the exact hit, the bracketing
    neighbours, the midpoint probe, and the away-from-zero tie pick.
    """
    d64 = np.asarray(d64, dtype=np.float64)
    h = d64.astype("<f2")
    h64 = h.astype(np.float64)
    below = h64 < d64
    # Step each lane only in the direction the scalar helper would step it,
    # and only on non-exact lanes: np.where would evaluate nextafter on every
    # element, stepping past fp16 max on lanes that never needed a neighbour.
    lo = h.copy()
    hi = h.copy()
    lo[~below & (h64 != d64)] = np.nextafter(h[~below & (h64 != d64)], np.float16(-np.inf))
    hi[below] = np.nextafter(h[below], np.float16(np.inf))
    tie = (lo.astype(np.float64) + hi.astype(np.float64)) / 2 == d64
    return np.where(tie & (h64 != d64), np.where(d64 > 0, hi, lo), h)


def _check_oracle_shapes(x: np.ndarray, w: np.ndarray):
    if w.shape[:1] == (0,):
        # a laneless weight surface verifies nothing: refuse by name ahead
        # of the generic shape refusal (a (0, K) w would fail "nonempty")
        raise ValueError("the output surface carries no lanes to compare")
    if w.ndim != 2 or 0 in w.shape:
        raise ValueError(f"oracle weight matrix must be nonempty and 2-D, got {w.shape}")
    if x.shape != (w.shape[1],):
        raise ValueError(f"activation shape must be ({w.shape[1]},), got {x.shape}")


def compare(got: np.ndarray, x: np.ndarray, w: np.ndarray):
    """Compare exactly one output lane to each row of the oracle."""
    _check_oracle_shapes(x, w)
    if got.shape != (w.shape[0],):
        raise ValueError(f"ANE output shape must be ({w.shape[0]},), got {got.shape}")
    terms = w.astype(np.float64) * x.astype(np.float64)
    exact, sumabs = terms.sum(axis=1), np.abs(terms).sum(axis=1)
    # _check_oracle_shapes already refused a laneless surface, so exact here
    # always carries at least one lane.
    want = half_away(exact)
    # a golden that is not finite (the fp64 exact product overflows fp16, or
    # a weight/input is nan) has no ulp band: np.frexp(inf) returns exponent
    # 0, so the band silently degenerated to 2**-11 around an infinite value
    # and the verdict was a meaningless ANE-FAIL/ANE-PASS with no name. The
    # accumulator refuses >= 65520 for the same reason: refuse by name.
    if not np.isfinite(want.astype(np.float64)).all():
        lane = int(np.flatnonzero(~np.isfinite(want.astype(np.float64)))[0])
        if np.isnan(exact[lane]):
            raise ValueError(
                f"golden lane {lane} is not finite: a weight or input is NaN")
        raise ValueError(
            f"golden lane {lane} is not finite: the fp64 exact product does not "
            "fit fp16, so there is no band to compare -- shrink the case")
    _, exponent = np.frexp(np.abs(want.astype(np.float64)))
    ulp = np.maximum(np.ldexp(np.ones(len(want)), exponent - 11), 2.0 ** -24)
    ulp[want == 0] = 2.0 ** -24
    in_band = np.isfinite(got) & ((np.abs(got - want) <= 2 * ulp) |
                                 (np.abs(got - exact) <= 4 * 2.0 ** -11 * sumabs))
    return {"pass": bool(in_band.all()), "lanes_in_band": int(in_band.sum()),
            "lanes": len(want), "max_abs_error": float(np.max(np.abs(got - exact)))}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--emit", metavar="DIR")
    ap.add_argument("--exec", dest="exec_dir", metavar="DIR")
    ap.add_argument("src", nargs="?", help="W .npy for --emit, X .npy for --exec")
    ap.add_argument("--w", help="golden weight .npy for --exec (defaults to the "
                              "fp16 blob inside DIR/model/weights.bin)")
    ap.add_argument("--libane")
    a = ap.parse_args(argv)
    if a.emit:
        emit(Path(a.emit), np.load(a.src))
        return 0
    if a.exec_dir:
        import fcntl
        case = Path(a.exec_dir)
        x = np.load(a.src).astype(np.float64).reshape(-1)
        if a.w:
            w = np.load(a.w).astype(np.float64)
        else:
            raw = (case / "model/weights.bin").read_bytes()
            plen, poff = struct.unpack_from("<QQ", raw, 64 + 8)
            w = np.frombuffer(raw, dtype="<f2", count=int(plen // 2),
                              offset=int(poff)).astype(np.float64).reshape(512, 2048)
        try:
            _check_oracle_shapes(x, w)
            lock = os.open("/var/tmp/ane-run.lock", os.O_CREAT | os.O_RDWR)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                got = run_case(case, x, Path(a.libane) if a.libane else None)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
                os.close(lock)
            r = compare(got, x, w)
        except ValueError as error:
            r = {"pass": False, "error": str(error)}
        r["verdict"] = "ANE-PASS" if r["pass"] else "ANE-FAIL"
        print(json.dumps(r))
        return 0 if r["pass"] else 1
    ap.error("one of --emit / --exec is required")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
