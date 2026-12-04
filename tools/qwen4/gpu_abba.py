import numpy as np, subprocess, os, re, time, json
import mlx.core as mx

BASE = "/home/joshuawarren/qwen4-ane"
# the routed-expert GPU stand-in: 8 experts, gate/up/down at the Qwen4 shapes
experts = []
rng = np.random.default_rng(42)
for _ in range(8):
    g = rng.uniform(-0.05, 0.05, (512, 2048)).astype(np.float16)
    u = rng.uniform(-0.05, 0.05, (512, 2048)).astype(np.float16)
    d = rng.uniform(-0.05, 0.05, (2048, 512)).astype(np.float16)
    experts.append((mx.array(g), mx.array(u), mx.array(d)))
xg = mx.array(rng.uniform(-1, 1, (1, 2048)).astype(np.float16))

def gpu_iter():
    outs = []
    for g, u, d in experts:
        act = (1.0 / (1.0 + mx.exp(-(xg @ g.T)))) * (xg @ u.T)
        outs.append(act @ d.T)
    mx.eval(outs)

# warm
for _ in range(5):
    gpu_iter()
# calibrate the iteration count for ~1.5 ms
t0 = time.time()
for _ in range(20):
    gpu_iter()
per_iter = (time.time() - t0) / 20 * 1000
N_ITERS = max(1, int(round(330.0 / per_iter)))
print(f"gpu per-iter: {per_iter:.3f} ms -> {N_ITERS} iters per arm", flush=True)

def gpu_arm(tag):
    t0 = time.time()
    for _ in range(N_ITERS):
        gpu_iter()
    mx.eval(xg)
    dt = time.time() - t0
    print(f"[{tag}] gpu {N_ITERS} iters: {dt*1000:.1f} ms", flush=True)
    return dt

def ane_arm(tag):
    r = subprocess.run(["python3", BASE + "/ane_loop.py", "20"], capture_output=True,
                       text=True, timeout=300, cwd=BASE)
    if r.returncode:
        raise RuntimeError(f"{tag} ane_loop rc={r.returncode}: {(r.stderr or '')[-200:]}")
    lines = re.findall(r"pass (\d+): wall ([0-9.]+) ms device ([0-9.]+) ms", r.stdout)
    walls = [float(w) for _, w, _d in lines]
    devs = [float(d) for _, _w, d in lines]
    dt = sum(walls)
    print(f"[{tag}] ane 20 passes: wall {dt:.1f} ms (device sum {sum(devs):.2f} ms)", flush=True)
    return dt, sum(devs)

# warm the ane path too (2 passes)
subprocess.run(["python3", BASE + "/ane_loop.py", "2"], capture_output=True, text=True, timeout=120)

arms = []
for arm in ("seq", "conc", "seq", "conc"):
    if arm == "seq":
        t0 = time.time()
        g = gpu_arm(arm)
        a, ad = ane_arm(arm)
        wall = (time.time() - t0) * 1000
    else:
        proc = subprocess.Popen(["python3", BASE + "/ane_loop.py", "20"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.05)
        t0 = time.time()
        g = gpu_arm(arm)
        out, _err = proc.communicate(timeout=300)
        wall = (time.time() - t0) * 1000
        lines = re.findall(r"pass (\d+): wall ([0-9.]+) ms device ([0-9.]+) ms", out)
        ad = sum(float(d) for _, _w, d in lines)
        a = sum(float(w) for _, w, _d in lines)
        print(f"[{arm}] ane 20 passes: wall {a:.1f} ms (device sum {ad:.2f} ms)", flush=True)
    arms.append({"arm": arm, "wall_ms": round(wall, 1), "gpu_ms": round(g * 1000, 1), "ane_wall_ms": round(a, 1), "ane_device_ms": round(ad, 2)})

seqs = [a["wall_ms"] for a in arms if a["arm"] == "seq"]
concs = [a["wall_ms"] for a in arms if a["arm"] == "conc"]
seq_mean = sum(seqs) / len(seqs)
conc_mean = sum(concs) / len(concs)
save = (seq_mean - conc_mean) / seq_mean * 100
print(f"ABBA: sequential {seq_mean:.1f} ms vs concurrent {conc_mean:.1f} ms -> saving {save:.1f}%")
json.dump({"arms": arms, "seq_mean_ms": round(seq_mean, 1), "conc_mean_ms": round(conc_mean, 1),
           "saving_pct": round(save, 1), "gpu_iters": N_ITERS, "gpu_per_iter_ms": round(per_iter, 3)},
          open(BASE + "/abba_results.json", "w"), indent=2)
print("ABBA-DONE")
