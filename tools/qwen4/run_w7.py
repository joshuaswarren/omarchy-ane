import numpy as np, subprocess, os, re, time, json
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
def unpack(raw, n):
    return np.frombuffer(raw, dtype="<f2")[:n * STRIDE:STRIDE].astype(np.float64)
RUNNER = "/home/joshuawarren/src/omarchy-ane/tools/ane-run"
BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)

def run_pkg(pkg, infile, repeat=40):
    os.makedirs(pkg + "/run", exist_ok=True)
    outfile = pkg + "/run/y.f16"
    cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
           "--anec", pkg + "/out/program-0.anec", "--in", f"0={infile}",
           "--out", f"0={outfile}", "--repeat", str(repeat), "--time"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if r.returncode:
        raise RuntimeError(pkg + " rc=" + str(r.returncode) + (r.stderr or r.stdout)[-200:])
    log = r.stdout + r.stderr
    m = re.search(r"exec ms over (\d+) calls.*?mean ([0-9.]+)", log)
    warm = re.findall(r"exec ms over \d+ calls \((\d+) sample\):.*?mean ([0-9.]+)", log)
    return outfile, log, (float(m.group(2)) if m else 0.0)

report = {}
gate_parts = []
gate_dev = 0.0
for c in range(4):
    pkg = f"{BASE}/w7d_gc{c}"
    infile = pkg + "/run/x.f16"
    os.makedirs(pkg + "/run", exist_ok=True)
    open(infile, "wb").write(pack(x[c*512:(c+1)*512]))
    outfile, log, devmean = run_pkg(pkg, infile)
    part = unpack(open(outfile, "rb").read(), 512)
    gate_parts.append(part)
    gate_dev += devmean
w = np.load(BASE + "/gate.npy").astype(np.float64)
x64 = x.astype(np.float64)
gref = w[:, 0:512] @ x64[0:512] + w[:, 512:1024] @ x64[512:1024] + w[:, 1024:1536] @ x64[1024:1536] + w[:, 1536:2048] @ x64[1536:2048]
g = sum(gate_parts)
gd = float(np.abs(g - gref).max())
print("gate sum max_abs_diff:", round(gd, 6), "| device ms:", round(gate_dev, 3))

up_parts = []
up_dev = 0.0
for c in range(4):
    pkg = f"{BASE}/w7d_uc{c}"
    infile = pkg + "/run/x.f16"
    os.makedirs(pkg + "/run", exist_ok=True)
    open(infile, "wb").write(pack(x[c*512:(c+1)*512]))
    outfile, log, devmean = run_pkg(pkg, infile)
    up_parts.append(unpack(open(outfile, "rb").read(), 512))
    up_dev += devmean
u = sum(up_parts)
uref = (np.load(BASE + "/up.npy").astype(np.float64).reshape(512, 2048) @ x64)
ud = float(np.abs(u - uref).max())
print("up sum max_abs_diff:", round(ud, 6), "| device ms:", round(up_dev, 3))

act = (1.0 / (1.0 + np.exp(-g))) * g * u
pkg = f"{BASE}/w7d_down"
infile = pkg + "/run/act.f16"
os.makedirs(pkg + "/run", exist_ok=True)
open(infile, "wb").write(pack(act.astype("<f2")))
# the N-split package: 4 programs, each writes a y slice; run each
manifest = json.load(open(pkg + "/out/manifest.json"))
y = np.zeros(2048, dtype=np.float64)
down_dev = 0.0
for i, p in enumerate(manifest["programs"]):
    outfile = pkg + f"/run/y{i}.f16"
    cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
           "--anec", os.path.join(pkg, f"out/program-{i}.anec"), "--in", f"0={infile}",
           "--out", f"0={outfile}", "--repeat", "40", "--time"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if r.returncode:
        raise RuntimeError("down prog " + str(i) + " rc=" + str(r.returncode))
    log = r.stdout + r.stderr
    m = re.search(r"exec ms over \d+ calls.*?mean ([0-9.]+)", log)
    down_dev += float(m.group(1)) if m else 0.0
    off = p["outputs"][0].get("slice", {}).get("elementOffset", i*512)
    vals = unpack(open(outfile, "rb").read(), 512)
    y[off:off+512] = vals
dw = np.load(BASE + "/down.npy").astype(np.float64)
aref = (1.0 / (1.0 + np.exp(-gref))) * gref * uref
yref = dw @ aref
yd = float(np.abs(y - yref).max())
print("down y max_abs_diff:", round(yd, 6), "| device ms:", round(down_dev, 3))
mlp_ane = gate_dev + up_dev + down_dev
print("ANE MLP total device ms:", round(mlp_ane, 3))
json.dump({"gate": report_gd if False else gd, "up": ud, "down": yd,
           "ane_device_ms": round(mlp_ane, 3)}, open(BASE + "/w7_results.json", "w"), indent=2)
print("ALL-DONE")
