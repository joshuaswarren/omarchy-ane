import numpy as np, subprocess, os, json
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
def unpack_at(raw, off_elems, n):
    surface = np.frombuffer(raw, dtype="<f2")
    return surface[off_elems * STRIDE:(off_elems + n) * STRIDE:STRIDE].astype(np.float64)
RUNNER = "/home/joshuawarren/qwen4-ane/ane-run-new"
BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)
x64 = x.astype(np.float64)
pkg = BASE + "/mtf_fch"
os.makedirs(pkg + "/probe", exist_ok=True)
gate = np.load(BASE + "/gate.npy").astype(np.float64)  # [512, 2048] same distribution? no - use fch weights
def bf16_np(path, shape):
    raw = open(path, "rb").read()
    u16 = np.frombuffer(raw, dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float64).reshape(shape)
fchw = bf16_np(BASE + "/mtp.fc_hidden.weight.raw", (2048, 2048))
prog0 = fchw[0:512, 0:512]
xe = x[0:512]
ref = prog0 @ xe.astype(np.float64)
infile = pkg + "/probe/x0.f16"
open(infile, "wb").write(pack(xe))
out = pkg + "/probe/x0.out.f16"
cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
       "--anec", pkg + "/out/program-0.anec", "--in", "0=" + infile,
       "--out", "0=" + out, "--repeat", "1"]
r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
surface = np.frombuffer(open(out, "rb").read(), dtype="<f2")
got = surface[::STRIDE][:512]
print("prog0 isolated: maxdiff vs f64:", float(np.abs(got - ref).max()))
nz = np.nonzero(surface[:512 * 32:32])[0]
print("nonzero out lanes:", len(nz), "first:", nz[:4] if len(nz) else "none")
