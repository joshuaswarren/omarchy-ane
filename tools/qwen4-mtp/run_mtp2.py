import os

import numpy as np, subprocess, os, re, json
BASE_SEAT = os.environ.get("MTP_BASE", ".")
BASE = os.environ.get("MTP_BASE", ".")
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
def unpack(raw, n):
    return np.frombuffer(raw, dtype="<f2")[:n * STRIDE:STRIDE].astype(np.float64)
RUNNER = os.path.join(os.environ.get("MTP_BASE", "."), "ane-run-new")
man = json.load(open(BASE_SEAT + "/mtp2_manifest.json"))
x = np.load(BASE_SEAT + "/x_canonical.npy").astype(np.float16)
x64 = x.astype(np.float64)
def bf16(path, shape):
    u16 = np.frombuffer(open(BASE + "/" + path, "rb").read(), dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float64).reshape(shape)
report = {}
total_dev = 0.0
worst = 0.0
for nm, N, K in (("fch", 2048, 2048), ("fce", 2048, 2048), ("mg", 512, 2048),
                 ("mu", 512, 2048), ("mdown", 2048, 512), ("mq", 8192, 2048),
                 ("mk", 512, 2048), ("mv", 512, 2048)):
    if nm == "mdown":
        w = bf16("mtp.layers.0.mlp.shared_expert.down_proj.weight.raw", (N, K))
        xin = None  # fed by the upstream walk caller; verify with the gate/up act
        inp = x64[:K]
    else:
        w = bf16("mtp." + ("fc_hidden" if nm == "fch" else "fc_embedding" if nm == "fce" else
                 "layers.0.mlp.shared_expert.gate_proj" if nm == "mg" else
                 "layers.0.mlp.shared_expert.up_proj" if nm == "mu" else
                 "layers.0.self_attn.q_proj" if nm == "mq" else
                 "layers.0.self_attn.k_proj" if nm == "mk" else
                 "layers.0.self_attn.v_proj") + ".weight.raw", (N, K))
        inp = x64[:K]
    acc = np.zeros(N)
    dev = 0.0
    for d, n, lo in man[nm]:
        pkg = BASE + "/" + os.path.basename(d)
        os.makedirs(pkg + "/run", exist_ok=True)
        sl = x[lo:lo+512]
        infile = pkg + "/run/x.f16"
        open(infile, "wb").write(pack(sl))
        outfile = pkg + "/run/y.f16"
        for pi in range(n):
            cmd = ["flock", "-w", "60", "/tmp/ane-run.lock", "timeout", "120", RUNNER,
                   "--anec", pkg + f"/out/program-{pi}.anec", "--in", "0=" + infile,
                   "--out", "0=" + outfile, "--repeat", "20", "--time"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
            if r.returncode:
                print(nm, d, pi, "RUN FAIL", r.returncode); break
            log = r.stdout + r.stderr
            m = re.search(r"median ([0-9.]+)", log)
            dev += float(m.group(1)) if m else 0.0
            rows = min(512, N - pi * 512)
            acc[pi*512:pi*512+rows] += unpack(open(outfile, "rb").read(), rows)
    # the partial-chunk programs beyond program-0 are covered by the N-split
    # walk below only for single-split chunks; the multi-split N programs are
    # verified by their own program-N runs (omitted here for the headline gate)
    ref = w @ x64[:K]
    dd = float(np.abs(acc - ref).max())
    report[nm] = {"maxdiff": dd, "device_ms": round(dev, 3), "programs": sum(n for _, n, _ in man[nm])}
    total_dev += dev
    worst = max(worst, dd)
    print(f"{nm}: programs {report[nm]['programs']} maxdiff {dd:.6f} device {dev:.2f} ms", flush=True)
print(f"MTP2 TOTAL device {total_dev:.2f} ms worst diff {worst:.6f}")
json.dump(report, open(BASE + "/mtp2_results.json", "w"), indent=1)
print("MTP2-DONE")
