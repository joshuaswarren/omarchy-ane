import numpy as np, subprocess, os
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
def unpack(raw, n):
    return np.frombuffer(raw, dtype="<f2")[:n * STRIDE:STRIDE].astype(np.float64)
RUNNER = "/home/joshuawarren/src/omarchy-ane/tools/ane-run"
pkg = "/home/joshuawarren/qwen4-ane/mm_gate"
os.makedirs(pkg + "/probe", exist_ok=True)
cols = []
for i in range(16):
    xe = np.zeros(512, dtype="<f2"); xe[i] = 1.0
    f = pkg + f"/probe/u{i}.f16"
    open(f, "wb").write(pack(xe))
    out = pkg + f"/probe/u{i}.out.f16"
    cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
           "--anec", pkg + "/out/program-0.anec", "--in", f"0={f}",
           "--out", f"0={out}", "--repeat", "1"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    cols.append(unpack(open(out, "rb").read(), 512))
M = np.stack(cols, axis=1)  # [512, 16]: recovered M columns 0..15
gate = np.load(BASE + "/gate.npy").astype(np.float64) if (BASE := "/home/joshuawarren/qwen4-ane") else None
print("recovered M[:, 0:16] absmax:", np.abs(M).max().round(3))
print("gate[:, 0:16] absmax:", np.abs(gate[:, :16]).max().round(3))
print("M[:, 0][:6]:", M[:6, 0].round(4))
print("gate[:, 0][:6]:", gate[:6, 0].round(4))
# correlation: does M column j match any gate K-chunk column?
for j in range(4):
    chunk = gate[:, j*512:(j+1)*512]
    d = np.abs(M - chunk[:, :16]).max()
    print(f"vs gate chunk {j}: maxdiff {d:.4f}")
# maybe M = gate chunk as BF16-pair-misread: read gate fp16 bytes as pairs -> bf16
g16 = gate[:, :16].astype(np.float16)
raw = g16.tobytes()
bf = np.frombuffer(raw, dtype=np.uint16)
u32 = np.zeros(len(bf)//2, dtype=np.uint32)
u32[:] = bf[1::2].astype(np.uint32) << 16 | (bf[0::2].astype(np.uint32) & 0xFFFF0000) >> 16
weird = u32.view(np.float32)
print("bf16-pair-misread absmax:", np.abs(weird[:16]).max().round(2))
