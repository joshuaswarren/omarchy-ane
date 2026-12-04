import numpy as np, subprocess, os, re, json, sys, time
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

def walk_component(name, N):
    pkg = f"{BASE}/mtf_{name}"
    os.makedirs(pkg + "/run", exist_ok=True)
    manifest = json.load(open(pkg + "/out/manifest.json"))
    name_map = {"x": pkg + "/run/x.f16"}
    buffers = {}
    dev = 0.0
    med = 0.0
    nprog = 0
    for i, p in enumerate(manifest["programs"]):
        op = p.get("operation")
        cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
               "--anec", os.path.join(pkg, f"out/program-{i}.anec")]
        if op == "matmul":
            off, cnt = 0, 512
            for inp in p["inputs"]:
                if inp["name"] == "x":
                    sl = inp.get("slice", {})
                    off = sl.get("elementOffset", 0)
                    cnt = sl.get("elementCount", 512)
            xf = os.path.join(pkg, f"run/x{off}.f16")
            if not os.path.exists(xf):
                open(xf, "wb").write(pack(x[off:off + cnt]))
            cmd += ["--in", f"0={xf}"]
        else:
            for slot, inp in enumerate(p["inputs"]):
                cmd += ["--in", f"{slot}={name_map[inp['name']]}"]
        outp = os.path.join(pkg, f"run/{i}.out.f16")
        cmd += ["--out", f"0={outp}", "--repeat", "40", "--time"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if r.returncode:
            raise RuntimeError(f"{name} prog {i} rc={r.returncode}: {(r.stderr or r.stdout)[-200:]}")
        log = r.stdout + r.stderr
        m = re.search(r"exec ms over (\d+) calls.*?mean ([0-9.]+)", log)
        md = re.search(r"median ([0-9.]+)", log)
        dev += float(m.group(2)) if m else 0.0
        med += float(md.group(1)) if md else 0.0
        nprog += 1
        outname = p["outputs"][0]["name"]
        outoff = p["outputs"][0].get("slice", {}).get("elementOffset", 0)
        name_map[outname] = outp
        # materialize the output as a FULL N-channel surface file so the
        # downstream add programs read the complete 2048-lane channel
        buf = buffers.setdefault(outname, np.zeros(N * STRIDE, dtype="<f2"))
        vals = np.frombuffer(open(outp, "rb").read(), dtype="<f2")
        lane = vals[::STRIDE]
        n = min(len(lane), N - outoff)
        buf[outoff * STRIDE:(outoff + n) * STRIDE:STRIDE] = lane[:n]
        full = os.path.join(pkg, f"run/full-{outname}.f16")
        open(full, "wb").write(buf.tobytes())
        name_map[outname] = full
    final_key = None
    for k in name_map:
        if "product" == k or (k.startswith("y") and "." not in k and "$" not in k):
            final_key = k
            break
    if final_key is None:
        final_key = manifest["programs"][-1]["outputs"][0]["name"]
    yraw = open(name_map[final_key], "rb").read()
    return np.frombuffer(yraw, dtype="<f2")[:N * STRIDE:STRIDE].astype(np.float64), dev, med, nprog

def bf16_np(path, shape):
    raw = open(path, "rb").read()
    u16 = np.frombuffer(raw, dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float64).reshape(shape)

specs = [("fch", 2048, "mtp.fc_hidden.weight.raw", (2048, 2048)),
         ("fce", 2048, "mtp.fc_embedding.weight.raw", (2048, 2048)),
         ("mg", 512, "mtp.layers.0.mlp.shared_expert.gate_proj.weight.raw", (512, 2048)),
         ("mu", 512, "mtp.layers.0.mlp.shared_expert.up_proj.weight.raw", (512, 2048)),
         ("mdown", 2048, "mtp.layers.0.mlp.shared_expert.down_proj.weight.raw", (2048, 512)),
         ("mq", 8192, "mtp.layers.0.self_attn.q_proj.weight.raw", (8192, 2048)),
         ("mk", 512, "mtp.layers.0.self_attn.k_proj.weight.raw", (512, 2048)),
         ("mv", 512, "mtp.layers.0.self_attn.v_proj.weight.raw", (512, 2048))]
results = {}
total_dev = 0.0
maxdiff = 0.0
for name, N, tpath, shape in specs:
    ref_w = bf16_np(BASE + "/" + tpath, shape)
    y, dev, med, nprog = walk_component(name, N)
    xin_ref = x64[:ref_w.shape[1]]
    ref = ref_w @ xin_ref

    d = float(np.abs(y - ref).max())
    total_dev += dev
    maxdiff = max(maxdiff, d)
    results[name] = {"programs": nprog, "maxdiff": d, "device_ms": round(dev, 3)}
    print(f"{name}: programs {nprog} maxdiff {d:.6f} device {dev:.2f} ms")
    w0 = ref_w[:, 0]
    for k in range(-4, 9):
        got = np.zeros(N, dtype=np.float64)
        lo = max(0, k); hi = min(N, N + k)
        got[lo - k:hi - k] = w0[lo:hi]
        dd = float(np.abs(y - got).max())
        print(f"  vs w0 shifted {k}: maxdiff {dd:.5f}")
print(f"MTP HEAD TOTAL: {total_dev:.2f} ms, max component diff {maxdiff:.6f}")
json.dump(results, open(BASE + "/mtf_results.json", "w"), indent=2)
print("MTF-DONE")
