"""Feasibility probe: does mil-hwxc (build-4515672, H13) compile the three programs a fused gate+up
session pass needs? (A) one K-chunk matmul with 1024 output channels, (B) a 1024-wide fp16 add, (C) a
silu*mul over the two halves of a 1024-wide input. Random weights: compile status only, no numerics."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

HWXC = os.environ["MIL_HWXC"]  # path to the mil-hwxc binary (build 4515672)
ROOT = Path(sys.argv[1])  # work dir

HEAD = 'program(1.3)\n[buildInfo = dict<string, string>({})]\n{\n'

MATMUL = HEAD + '''  func main<ios18>(tensor<fp16, [1, 512]> x) {
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [1024, 512]> w = const()[name = string("w"), val = tensor<fp16, [1024, 512]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [1, 1024]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  } -> (product);
}
'''

ADD = HEAD + '''  func main<ios18>(tensor<fp16, [1, 1024]> a, tensor<fp16, [1, 1024]> b) {
    tensor<fp16, [1, 1024]> product = add(x = a, y = b)[name = string("product")];
  } -> (product);
}
'''

SILU_MUL = HEAD + '''  func main<ios18>(tensor<fp16, [1, 1024]> x) {
    tensor<int32, [2]> gb = const()[name = string("gb"), val = tensor<int32, [2]>([0, 0])];
    tensor<int32, [2]> ge = const()[name = string("ge"), val = tensor<int32, [2]>([1, 512])];
    tensor<int32, [2]> ub = const()[name = string("ub"), val = tensor<int32, [2]>([0, 512])];
    tensor<int32, [2]> ue = const()[name = string("ue"), val = tensor<int32, [2]>([1, 1024])];
    tensor<fp16, [1, 512]> g = slice_by_index(x = x, begin = gb, end = ge)[name = string("g")];
    tensor<fp16, [1, 512]> u = slice_by_index(x = x, begin = ub, end = ue)[name = string("u")];
    tensor<fp16, [1, 512]> s = silu(x = g)[name = string("s")];
    tensor<fp16, [1, 512]> product = mul(x = s, y = u)[name = string("product")];
  } -> (product);
}
'''


def blob(path, w):
    payload = np.ascontiguousarray(w.astype("<f2")).tobytes()
    import struct
    path.write_bytes(b"\0" * 64 + struct.pack("<IIQQ", 0xDEADBEEF, 0, len(payload), 88) + payload)


def compile_one(name, mil, w=None):
    work = ROOT / name
    (work / "model").mkdir(parents=True, exist_ok=True)
    if w is not None:
        blob(work / "model" / "weights.bin", w)
    (work / "op.mil").write_text(mil)
    out = work / "out"
    r = subprocess.run([HWXC, "--mil", str(work / "op.mil"), "--model-root", str(work / "model") + "/",
                        "--target", "H13", "--output", str(out) + "/"], capture_output=True, text=True)
    progs = sorted(p.name for p in out.glob("program-*.anec")) if out.exists() else []
    print("%-10s rc=%d programs=%s" % (name, r.returncode, progs))
    if r.returncode or not progs:
        print((r.stdout + r.stderr)[-600:])
        return None
    m = json.load(open(out / "manifest.json"))
    for p in m["programs"]:
        print("   op=%s ins=%s outs=%s td=%s" % (p["operation"], [(i["name"], i["shape"]) for i in p["inputs"]],
                                              [(o["name"], o["shape"]) for o in p["outputs"]], p["taskDescriptors"]))
    return m


if __name__ == "__main__":
    rng = np.random.default_rng(0)
    which = sys.argv[2:] or ["matmul", "add", "silu_mul"]
    if "matmul" in which:
        compile_one("matmul", MATMUL, rng.standard_normal((1024, 512)).astype("<f2") * 0.02)
    if "add" in which:
        compile_one("add", ADD)
    if "silu_mul" in which:
        compile_one("silu_mul", SILU_MUL)
