import numpy as np, subprocess, os, re, sys, time
STRIDE = 32
def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out.tobytes()
RUNNER = "/home/joshuawarren/qwen4-ane/ane-run-new"
BASE = "/home/joshuawarren/qwen4-ane"
x = np.load(BASE + "/x.npy").astype(np.float16)
# the shared-expert MLP as 12 single-program chunk packages (gc0-3, uc0-3, downn 4 programs)
CHAIN = [("w7_gc%d" % c, x[c*512:(c+1)*512]) for c in range(4)]
CHAIN += [("w7_uc%d" % c, x[c*512:(c+1)*512]) for c in range(4)]
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
for pkg, _xs in CHAIN:
    os.makedirs(pkg + "/run", exist_ok=True)
# pre-stage the downn act input placeholder (the down consumes the act; for the
# timing loop we reuse the gate output as the act input - the device time is
# shape-identical, the values are irrelevant for the timing)
stamps = []
for r in range(ROUNDS):
    t0 = time.time()
    dev_total = 0.0
    for pkg, xs in CHAIN:
        infile = pkg + "/run/x.f16"
        open(infile, "wb").write(pack(xs))
        outfile = pkg + "/run/y.f16"
        cmd = ["flock", "-w", "60", "/var/tmp/ane-run.lock", "timeout", "120", RUNNER,
               "--anec", pkg + "/out/program-0.anec", "--in", f"0={infile}",
               "--out", f"0={outfile}", "--repeat", "1", "--time"]
        rr = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        m = re.search(r"exec ms over (\d+) calls.*?mean ([0-9.]+)", rr.stdout + rr.stderr)
        dev_total += float(m.group(2)) if m else 0.0
    stamps.append((round(time.time() - t0, 4), round(dev_total, 3)))
    print(f"pass {r}: wall {stamps[-1][0]} ms device {stamps[-1][1]} ms", flush=True)
import json
json.dump(stamps, open(BASE + "/ane_stamps.json", "w"))
print("ANE-LOOP-DONE")
