#!/bin/sh
# Regenerate the M1/M2/M8 H13 matvec anecs used in this receipt.
# Needs mil-hwxc (mil-hwx-compiler build/mil-hwxc) on PATH or $MILHWXC.
set -eu
MILHWXC=${MILHWXC:-mil-hwxc}
K=512; N=512
mkdir -p model
python3 - "$K" "$N" <<'PY'
import struct, random, sys
k, n = int(sys.argv[1]), int(sys.argv[2])
rnd = random.Random(7)
w = b"".join(struct.pack("<e", rnd.uniform(-1, 1)) for _ in range(k * n))
hdr = bytearray(128)
struct.pack_into("<IIQQ", hdr, 64, 0xDEADBEEF, 1, len(w), 128)
open("model/weights.bin", "wb").write(bytes(hdr) + w)
PY
for M in 1 2 8; do
mkdir -p "m$M"
cat > "m$M/matvec.mil" <<EOF
program(1.3)
[buildInfo = dict<string, string>({})]
{
  func main<ios18>(tensor<fp16, [$M, $K]> x) {
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [$N, $K]> w = const()[name = string("w"), val = tensor<fp16, [$N, $K]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [$M, $N]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  } -> (product);
}
EOF
"$MILHWXC" --mil "m$M/matvec.mil" --model-root model --target H13 --output "m$M/out"
done
# Raw weight blob for --check matvec (strip the 128-byte BLOBFILE header)
tail -c +129 model/weights.bin > w-raw.bin
echo "wrote m{1,2,8}/out/program-0.anec and w-raw.bin"
