import numpy as np, sys, os, time, json
sys.path.insert(0, "/home/joshuawarren/qwen4-ane/binding")
sys.path.insert(0, "/home/joshuawarren/qwen4-ane/binding/ane")
from binding_patched import SparseChannelModel

BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)  # [2048]

loaded = []
for c in range(4):
    loaded.append(("g", SparseChannelModel(f"{BASE}/w7d_gc{c}/out/program-0.anec", dev_id=0, lib_path=BASE + "/binding/libane_python.so")))
    loaded.append(("u", SparseChannelModel(f"{BASE}/w7d_uc{c}/out/program-0.anec", dev_id=0, lib_path=BASE + "/binding/libane_python.so")))
for i in range(4):
    loaded.append(("d", SparseChannelModel(f"{BASE}/w7d_down/out/program-{i}.anec", dev_id=0, lib_path=BASE + "/binding/libane_python.so")))
print("loaded", len(loaded), "programs", flush=True)

def mlp_pass():
    chunks = []
    for c in range(4):
        gi = x[c*512:(c+1)*512].astype(np.float16)
        g = loaded[2*c][1].predict([gi])[0]
        u = loaded[2*c+1][1].predict([gi])[0]
        chunks.append((g, u))
    # the down programs consume silu(SUM g) * SUM u over all K-chunk partials,
    # not a per-chunk activation
    g = sum(c[0].astype(np.float32) for c in chunks)
    u = sum(c[1].astype(np.float32) for c in chunks)
    act = ((1.0 / (1.0 + np.exp(-g))) * g * u).astype(np.float16)
    y = np.zeros(2048, dtype=np.float16)
    for i, (kind, m) in enumerate(loaded[8:]):
        y[i*512:(i+1)*512] = m.predict([act])[0]
    return y

for _ in range(3):
    y = mlp_pass()
gate = np.load(BASE + "/gate.npy").astype(np.float64)
up = np.load(BASE + "/up.npy").astype(np.float64)
down = np.load(BASE + "/down.npy").astype(np.float64)
x64 = x.astype(np.float64)
gref = gate @ x64; uref = up @ x64
aref = (1/(1+np.exp(-gref))) * gref * uref
yref = down @ aref
t0 = time.time()
N = 30
for _ in range(N):
    y = mlp_pass()
dt = (time.time() - t0) / N * 1000
d = float(np.abs(y.astype(np.float64) - yref).max())
print(f"persistent2 (sparse binding): {dt:.3f} ms/pass wall ({N} passes)")
print("max abs diff vs f64:", d)
json.dump({"persistent2_wall_ms": round(dt, 3), "max_abs_diff": d}, open(BASE + "/persistent2_results.json", "w"), indent=2)
print("PERSISTENT2-DONE")
