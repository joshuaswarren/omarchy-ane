import numpy as np, subprocess, os, re, time, threading
import mlx.core as mx
import json

BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()

# the GPU routed-expert stand-in: 8 experts x [2048->512 gate,up; 512->2048 down]
rng = np.random.default_rng(11)
experts = [(mx.array(rng.uniform(-0.05, 0.05, (512, 2048)).astype(np.float16)),
            mx.array(rng.uniform(-0.05, 0.05, (512, 2048)).astype(np.float16)),
            mx.array(rng.uniform(-0.05, 0.05, (2048, 512)).astype(np.float16))) for _ in range(8)]
xg = mx.array(x.astype(np.float16))

def gpu_layer():
    outs = []
    for g, u, d in experts:
        gt = xg @ g.T
        ut = xg @ u.T
        act = (1.0 / (1.0 + mx.exp(-gt))) * gt * ut
        outs.append(act @ d.T)
    mx.eval(outs)

RUNNER = "/home/joshuawarren/qwen4-ane/ane-run-new"
def ane_shared_expert_pass():
    """The verified ane-run path: 8 chunk programs + the 4-program down N-split."""
    dev = 0.0
    parts = []
    for c in range(4):
        for nm in ("w7_gc", "w7_uc"):
            pkg = BASE + f"/{nm}{c}"
            infile = pkg + "/run/x.f16"
            os.makedirs(pkg + "/run", exist_ok=True)
            open(infile, "wb").write(pack(x[c*512:(c+1)*512]))
            outfile = pkg + "/run/y.f16"
            cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
                   "--anec", pkg + "/out/program-0.anec", "--in", f"0={infile}",
                   "--out", f"0={outfile}", "--repeat", "1", "--time"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            log = r.stdout + r.stderr
            m = re.search(r"exec ms over (\d+) calls.*?mean ([0-9.]+)", log)
            dev += float(m.group(2)) if m else 0.0
            parts.append(np.frombuffer(open(outfile, "rb").read(), dtype="<f2"))
    g = np.stack(parts[0::2]).sum(axis=0).astype(np.float64)
    u = np.stack(parts[1::2]).sum(axis=0).astype(np.float64)
    act = (1.0 / (1.0 + np.exp(-(g.astype(np.float64))))) * g.astype(np.float64) * u.astype(np.float64)
    act16 = act.astype(np.float16)
    infile = BASE + "/w7_downn/run/act.f16"
    os.makedirs(os.path.dirname(infile), exist_ok=True)
    open(infile, "wb").write(pack(act16))
    y = np.zeros(2048, dtype="<f2")
    for i in range(4):
        pkg = BASE + "/w7_downn"
        outfile = pkg + f"/run/y{i}.f16"
        cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
               "--anec", pkg + f"/out/program-{i}.anec", "--in", f"0={infile}",
               "--out", f"0={outfile}", "--repeat", "1", "--time"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        log = r.stdout + r.stderr
        m = re.search(r"exec ms over (\d+) calls.*?mean ([0-9.]+)", log)
        dev += float(m.group(2)) if m else 0.0
        y[i*512:(i+1)*512] = np.frombuffer(open(outfile, "rb").read(), dtype="<f2")[:512*STRIDE:STRIDE]
    return y.astype(np.float64), dev

# warm both
gpu_layer()
ane_shared_expert_pass()

ROUNDS = 10
# 1. sequential: per round, the GPU layer then the ANE shared expert
t0 = time.time()
seq_dev = 0.0
for _ in range(ROUNDS):
    gpu_layer()
    _y, d = ane_shared_expert_pass()
    seq_dev += d
seq_wall = time.time() - t0
# 2. concurrent: the ANE chain in a thread while the GPU runs its layer
conc_dev = 0.0
conc_lock = threading.Lock()
def ane_worker(n):
    global conc_dev
    dtotal = 0.0
    for _ in range(n):
        _y, d = ane_shared_expert_pass()
        dtotal += d
    with conc_lock:
        conc_dev += dtotal
t0 = time.time()
th = threading.Thread(target=ane_worker, args=(ROUNDS,))
th.start()
for _ in range(ROUNDS):
    gpu_layer()
th.join()
conc_wall = time.time() - t0
print(f"sequential {ROUNDS} rounds: wall {seq_wall:.2f} s (ANE device {seq_dev/ROUNDS:.2f} ms/round)")
print(f"concurrent {ROUNDS} rounds: wall {conc_wall:.2f} s (ANE device {conc_dev/ROUNDS:.2f} ms/round)")
save = (seq_wall - conc_wall) / seq_wall * 100
print(f"40-layer hybrid overlap: sequential {seq_wall/ROUNDS*1000:.0f} ms vs concurrent {conc_wall/ROUNDS*1000:.0f} ms per 10-round batch -> {save:.1f}% wall saving")
json.dump({"seq_wall_s": round(seq_wall, 3), "conc_wall_s": round(conc_wall, 3),
           "saving_pct": round(save, 1), "rounds": ROUNDS},
          open(BASE + "/hybrid40_results.json", "w"), indent=2)
print("HYBRID-DONE")
