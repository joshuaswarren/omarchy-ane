import numpy as np, subprocess, os, time
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
def unpack(raw, n):
    return np.frombuffer(raw, dtype="<f2")[:n * STRIDE:STRIDE].astype(np.float64)
RUNNER = "/home/joshuawarren/qwen4-ane/ane-run-new"
BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)  # [2048]

def run_single(pkg, infile, outfile, repeat=40):
    cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
           "--anec", pkg + "/out/program-0.anec", "--in", f"0={infile}",
           "--out", f"0={outfile}", "--repeat", str(repeat)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if r.returncode:
        raise RuntimeError(f"rc={r.returncode}: {(r.stderr or r.stdout)[-200:]}")
    return r.stdout + r.stderr

def matmul_via_chunks(nm, x_full, nchunks):
    total = np.zeros(512, dtype=np.float64)
    dev_ms = 0.0
    for c in range(nchunks):
        pkg = f"{BASE}/fresh_{nm}c{c}"
        os.makedirs(pkg + "/run", exist_ok=True)
        infile = pkg + f"/run/x{c}.f16"
        outfile = pkg + f"/run/y{c}.f16"
        open(infile, "wb").write(pack(x_full[c*512:(c+1)*512]))
        log = run_single(pkg, infile, outfile, repeat=40)
        import re
        m = re.search(r"exec ms over \d+ calls.*?mean ([0-9.]+)", log)
        if m:
            dev_ms += float(m.group(1))
        total += unpack(open(outfile, "rb").read(), 512)
    return total, dev_ms

gate_x = np.zeros(512 * 4, dtype=np.float64)
gate_x = np.load(BASE + "/x.npy").astype(np.float64)
g = np.zeros(512); u = np.zeros(512)
gms = ums = 0.0
for nm, acc in (("g", g), ("u", u)):
    t, dev = matmul_via_chunks(("g" if nm == "g" else "u").replace("g", "gc") if nm == "g" else "uc", gate_x, 4)
    if nm == "g":
        g = t; gms = dev
    else:
        u = t; ums = dev
act = (1.0 / (1.0 + np.exp(-g))) * g * u
# down: feed act
pkg = BASE + "/fresh_down_full"
os.makedirs(pkg + "/run", exist_ok=True)
infile = pkg + "/run/act.f16"
outfile = pkg + "/run/y.f16"
open(infile, "wb").write(pack(act.astype("<f2")))
log = run_single(pkg, infile, outfile, repeat=40)
import re
m = re.search(r"exec ms over \d+ calls.*?mean ([0-9.]+)", log)
dms = float(m.group(1)) if m else 0.0
y = unpack(open(outfile, "rb").read(), 2048)

# numpy reference
gw = np.load(BASE + "/gate.npy").astype(np.float64)
uw = np.load(BASE + "/up.npy").astype(np.float64)
dw = np.load(BASE + "/down.npy").astype(np.float64)
x64 = np.load(BASE + "/x.npy").astype(np.float64)
gref = gw @ x64; uref = uw @ x64
aref = (1/(1+np.exp(-gref))) * gref * uref
yref = dw @ aref
print("MLP y vs f64 max_abs_diff:", float(np.abs(y - yref).max()))
print("rel:", float(np.abs(y - yref).max() / np.abs(yref).max()))
print("ANE device ms: gate", round(gms, 3), "up", round(ums, 3), "down", round(dms, 3), "total", round(gms+ums+dms, 3))
