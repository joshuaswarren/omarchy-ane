import importlib.util, json, sys, time
mod_path, arm = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("ac", mod_path)
ac = importlib.util.module_from_spec(spec); spec.loader.exec_module(ac)
s = json.loads(open("chain32.json").read())
N = 3
walls, digests = [], []
if arm == "serial":
    for i in range(N):
        t0 = time.monotonic()
        rep = ac.ChainRunner(s, ac.open_resident).run()
        walls.append((time.monotonic()-t0)*1e3)
        digests.append([e["digest"] for e in sorted(rep, key=lambda e: e["step"])])
else:
    r = ac.ChainRunner(s, ac.open_resident)
    try:
        for i in range(N):
            t0 = time.monotonic()
            rep = r.run(keep_open=i+1 < N)
            walls.append((time.monotonic()-t0)*1e3)
            n = len(s["steps"])
            digests.append([e["digest"] for e in sorted(rep[-n:], key=lambda e: e["step"])])
    finally:
        r.close()
print(json.dumps({"arm": arm, "walls": walls, "digests": digests}))
