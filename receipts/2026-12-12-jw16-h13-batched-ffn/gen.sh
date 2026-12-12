#!/bin/sh
# Reproduce: H13 (T6001) batched multi-layer Qwen4-MLP FFN via
# mil-hwxc envelope packs (envpack_guN<S>/envpack_downK<S>) driven by
# tools/qwen4 session_prefill.py's envelope fast path, vs the S=1
# unchained session_mlp.py baseline. Run on the jw16 host
# (/dev/accel/accel0, flock /var/tmp/ane-run.lock; do not touch GPUs).
#
# Inputs staged under ~/qwen4-ane/: gate.npy/up.npy/down.npy (Qwen4
# shared-expert FFN fp32 reference weights), wbtest/ (S=1 pack dirs),
# session_*.py drivers, ane-session with PLAN support
# (~/omarchy-ane-w7z-plan/tools/ane-session), libane at
# ~/omarchy-ane-w7z-plan/libane/libane.so, mil-hwxc at
# ~/scratch/w7W-par2-mhc/build/mil-hwxc.

set -e
BASE=$HOME/qwen4-ane
HWXC=$HOME/scratch/w7W-par2-mhc/build/mil-hwxc
SESS=$HOME/omarchy-ane-w7z-plan/tools/ane-session
export ANE_LIBANE=$HOME/omarchy-ane-w7z-plan/libane/libane.so

# 1. Synthesize the S-row envelope packs. weights.bin = 88-byte
#    envelope header (subheader "<IIQQ" @64 = 0xDEADBEEF,0,nbytes,88)
#    + fp16 payload; MIL BLOBFILE offset = 64 (the subheader).
python3 - <<PY
import numpy as np, struct, os, subprocess, json
def wbin(path, w):
    blob = np.ascontiguousarray(w.astype("<f2")).tobytes()
    h = bytearray(88)
    struct.pack_into("<IIQQ", h, 64, 0xDEADBEEF, 0, len(blob), 88)
    open(path, "wb").write(bytes(h) + blob)
gu = np.concatenate([np.load("$BASE/gate.npy"),
                     np.load("$BASE/up.npy")], 0)
dn = np.load("$BASE/down.npy")
S = 144          # envelope floor: S<144 falls back to slicer output
for tag, (K, N, w) in {"guN": (2048, 1024, gu),
                       "downK": (512, 2048, dn)}.items():
    d = f"/tmp/envpack_{tag}{S}"
    os.makedirs(d + "/model", exist_ok=True)
    wbin(f"{d}/model/weights.bin", w)
    open(f"{d}/matmul.mil", "w").write(f"""program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [{S}, {K}]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [{N}, {K}]> w = const()[name = string("w"), val = tensor<fp16, [{N}, {K}]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{S}, {N}]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
""")
    subprocess.run(["$HWXC", "--mil", f"{d}/matmul.mil", "--model-root",
                    f"{d}/model", "--target", "H13", "--output",
                    f"{d}/out"], check=True, capture_output=True)
    n = len(json.load(open(f"{d}/out/manifest.json"))["programs"])
    assert n == 1, f"{tag}{S}: slicer fallback ({n} programs)"
    print(f"{tag}{S}: 1 program (apple-parity-matvec)")
PY

# 2. Input batch (144,2048) fp16.
python3 -c "import numpy as np; np.save('$BASE/xs144.npy', \
    np.random.default_rng(5).standard_normal((144,2048)).astype(np.float16))"

# 3. Single-block parity + timing (fp64 oracle inside driver).
cd $BASE
python3 block_direct.py 144 20 --weights . --pack-base /tmp
#    -> "S=144: median block 1.23 ms (8.5 us/token) ... PARITY-OK"

# 4. Multi-layer batched FFN, 4 and 8 layers, oracle-checked.
python3 session_prefill.py $SESS wbtest xs144.npy --rows 144 \
    --layers 4 --rounds 3 --oracle . --pack-base /tmp \
    --stamps /tmp/sp144_l4.json
python3 session_prefill.py $SESS wbtest xs144.npy --rows 144 \
    --layers 8 --rounds 3 --oracle . --pack-base /tmp \
    --stamps /tmp/sp144_l8.json

# 5. S=1 unchained baseline (session_mlp, no LINK borrows).
python3 -c "import numpy as np; np.save('$BASE/xs1.npy', np.load('$BASE/v2base/x.npy'))"
python3 session_mlp.py $SESS wbtest v2base/x.npy --rounds 3 \
    --no-link --blocks 4 --stamps /tmp/sm1_nolink_b4.json
python3 session_mlp.py $SESS wbtest v2base/x.npy --rounds 3 \
    --no-link --blocks 8 --stamps /tmp/sm1_nolink_b8.json
