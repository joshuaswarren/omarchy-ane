import numpy as np, subprocess, json, os, time

STRIDE = 32
def pack_slice(values):
    values = np.asarray(values, dtype="<f2")
    n = values.shape[0]
    out = np.zeros((n * STRIDE,), dtype="<f2")
    out[:n * STRIDE:STRIDE] = values
    return out.tobytes()

def unpack_slice(raw, n):
    surface = np.frombuffer(raw, dtype="<f2")
    return surface[:n * STRIDE:STRIDE].astype(np.float64)

RUNNER = "/home/joshuawarren/qwen4-ane/ane-run-new"
BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)

def run_pkg(pkg, name_map, out_name, out_n):
    """Run every program of the package in manifest order.
    name_map: dict tensor-name -> file path (pre-produced)."""
    manifest = json.load(open(os.path.join(pkg, "out/manifest.json")))
    rundir = os.path.join(pkg, "run")
    os.makedirs(rundir, exist_ok=True)
    times = []
    for i, p in enumerate(manifest["programs"]):
        cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
               "--anec", os.path.join(pkg, f"out/program-{i}.anec")]
        for inp in p["inputs"]:
            nm = inp["name"]
            path = name_map[nm]
            cmd += ["--in", f"{inp['index']}={path}"]
        outpath = os.path.join(rundir, f"{i}.out.channel.f16")
        cmd += ["--out", f"0={outpath}", "--repeat", "1", "--time"]
        t0 = time.time()
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        times.append(time.time() - t0)
        open(os.path.join(rundir, f"log-{i}.txt"), "w").write(r.stdout + r.stderr)
        if r.returncode:
            raise RuntimeError(f"prog {i} rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}")
        name_map[p["outputs"][0]["name"]] = outpath
    n = out_n
    surface = np.frombuffer(open(name_map[out_name], "rb").read(), dtype="<f2")
    return surface[:n * STRIDE:STRIDE].astype(np.float64), times

def run_matmul(nm, K, N, nchunks):
    pkg = f"{BASE}/mm_{nm}"
    os.makedirs(os.path.join(pkg, "run"), exist_ok=True)
    name_map = {}
    for i in range(nchunks):
        nmf = f"{pkg}/run/x{i}.f16"
        open(nmf, "wb").write(pack_slice(x[i * 512:(i + 1) * 512]))
        name_map["x"] = nmf if i == 0 else name_map["x"]
    # the compiler slices x per matmul program: matmul j reads x[j*512:(j+1)*512]
    manifest = json.load(open(os.path.join(pkg, "out/manifest.json")))
    for i, p in enumerate(manifest["programs"]):
        for inp in p["inputs"]:
            if inp["name"] == "x":
                off = inp.get("slice", {}).get("elementOffset", 0)
                nmf = f"{pkg}/run/x{off}.f16"
                if not os.path.exists(nmf):
                    open(nmf, "wb").write(pack_slice(x[off:off + 512]))
                name_map["x"] = nmf
        break
    # per-program x slices: matmul j reads x slice j*512
    xmaps = {}
    for j in range(nchunks):
        xmaps[j] = f"{pkg}/run/x{j * 512}.f16"
    name_map = {"x": xmaps[0]}
    # custom walk: matmuls 0..nchunks-1 each use their own slice
    rundir = os.path.join(pkg, "run")
    os.makedirs(rundir, exist_ok=True)
    manifest = json.load(open(os.path.join(pkg, "out/manifest.json")))
    times = []
    partial = np.zeros(N, dtype=np.float64)
    slices = []
    for i, p in enumerate(manifest["programs"]):
        op = p.get("operation")
        cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
               "--anec", os.path.join(pkg, f"out/program-{i}.anec")]
        if op == "matmul":
            off = 0
            cnt = 512
            for inp in p["inputs"]:
                if inp["name"] == "x":
                    sl = inp.get("slice", {})
                    off = sl.get("elementOffset", 0)
                    cnt = sl.get("elementCount", 512)
            xslice_file = os.path.join(rundir, f"x{off}.f16")
            if not os.path.exists(xslice_file):
                open(xslice_file, "wb").write(pack_slice(x[off:off + cnt]))
            cmd += ["--in", f"0={xslice_file}"]
        else:
            for slot, inp in enumerate(p["inputs"]):
                cmd += ["--in", f"{slot}={name_map[inp['name']]}"]
        outpath = os.path.join(rundir, f"{i}.out.f16")
        cmd += ["--out", f"0={outpath}", "--repeat", "1", "--time"]
        t0 = time.time()
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        times.append(time.time() - t0)
        open(os.path.join(rundir, f"log-{i}.txt"), "w").write(r.stdout + r.stderr)
        if r.returncode:
            raise RuntimeError(f"prog {i} rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}")
        outname = p["outputs"][0]["name"]
        outoff = p["outputs"][0].get("slice", {}).get("elementOffset", 0)
        name_map[outname] = outpath
        vals = np.frombuffer(open(outpath, "rb").read(), dtype="<f2")[:N * STRIDE:STRIDE].astype(np.float64)
        if op == "matmul":
            slices.append((outoff, vals))
        else:
            partial = vals
    # two shapes: gate/up end with an add chain writing the full product;
    # down splits N across matmul programs whose y slices concatenate
    if slices and not partial.any():
        full = np.zeros(N, dtype=np.float64)
        for off, vals in slices:
            full[off:off + len(vals)] = vals
        return full, times
    return partial, times

report = {}
for nm, N, nchunks, xin in (("gate", 512, 4, 2048), ("up", 512, 4, 2048), ("down", 2048, 4, 512)):
    got, times = run_matmul(nm, 0, N, nchunks)
    xs = np.load(BASE + "/x.npy").astype(np.float64)[:xin]
    ref = np.load(f"{BASE}/{nm}.npy").astype(np.float64) @ xs
    diff = float(np.max(np.abs(got - ref)))
    rel = float(diff / (np.abs(ref).max() + 1e-9))
    report[nm] = {"max_abs_diff": diff, "rel": rel, "wall_sum_ms": round(1000 * sum(times), 2)}
    print(nm, "max_abs_diff:", round(diff, 5), "rel:", round(rel, 6), "wall_sum_ms:", report[nm]["wall_sum_ms"])
json.dump(report, open(BASE + "/jw16_results.json", "w"), indent=2)
print("ALL-DONE")
