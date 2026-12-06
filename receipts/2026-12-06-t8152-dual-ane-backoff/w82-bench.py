import os, sys, threading, time

PATH = {0: "/sys/kernel/debug/ane/resident", 1: "/sys/kernel/debug/ane1/resident"}

def retain(fd, fw, iova_bufs=0x30000000, iova_text=0x30010000, text_const=0x280, iova_kern=0x30020000, kern_slot=1):
    os.write(fd, f"retain {fw} {iova_bufs:#x} {iova_text:#x} {text_const:#x} {iova_kern:#x} {kern_slot}".encode())
    r = os.read(fd, 256).decode().strip()
    return int(r, 16)

def call(fd, h):
    os.write(fd, f"call {h:x}".encode())
    r = os.read(fd, 256).decode().strip()
    ns = int(r.split("ns=")[1].split()[0]) if r.startswith("ns=") else -1
    dg = r.split("digest=")[1].split()[0] if "digest=" in r else r
    return ns, dg

def run(eng, fw, secs, out, label=""):
    fd = os.open(PATH[eng], os.O_RDWR)
    h = retain(fd, fw)
    calls, tot_ns, digs = 0, 0, set()
    t0 = time.time()
    while time.time() - t0 < secs:
        ns, dg = call(fd, h)
        if ns < 0:
            out[label or f"ane{eng}"] = {"err": dg}; os.close(fd); return
        calls += 1; tot_ns += ns; digs.add(dg)
    wall = time.time() - t0
    os.close(fd)
    out[label or f"ane{eng}"] = {"calls": calls, "wall": round(wall,3), "calls_per_s": round(calls/wall,1),
                               "mean_ns": round(tot_ns/calls), "digests": sorted(digs)}

def safe_run(eng, fw, secs, out, errors):
    try:
        run(eng, fw, secs, out)
    except Exception as e:
        errors.append(f"ane{eng}: {e!r}")

if __name__ == "__main__":
    mode = sys.argv[1]; fw = sys.argv[2] if len(sys.argv)>2 else "w82-q0.anep"
    secs = float(sys.argv[3]) if len(sys.argv)>3 else 5.0
    out = {}; errors = []
    if mode == "single0": safe_run(0, fw, secs, out, errors)
    elif mode == "single1": safe_run(1, fw, secs, out, errors)
    elif mode == "dual":
        t0 = time.time()
        ts = [threading.Thread(target=safe_run, args=(0, fw, secs, out, errors)),
              threading.Thread(target=safe_run, args=(1, fw, secs, out, errors))]
        [t.start() for t in ts]; [t.join() for t in ts]
        out["wall_total"] = round(time.time()-t0,3)
    print(out)
    for e in errors: print("worker error:", e, file=sys.stderr)
    if errors or any(isinstance(v, dict) and "err" in v for v in out.values()):
        sys.exit(1)
