import glob, json, sys, time, threading
from pathlib import Path
sys.path.insert(0, "tools")
import ane_chain

man = json.loads(Path("spec32.json").read_text())["programs"][:16]
def iv(v): return int(v, 16) if isinstance(v, str) else int(v)
paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))

def retained_sessions():
    out = []
    for p in paths:
        r = ane_chain.open_resident(p).open()
        for m in man:
            r.retain(Path(m["file"]).name, iv(m["runProg"]["bufs"]),
                     iv(m["runProg"]["text"]), iv(m["runProg"]["text_const"]),
                     iv(m["runProg"]["kern"]), iv(m["runProg"]["kern_slot"]))
        out.append(r)
    return out

res = {"S": [], "D": []}
for leg in range(6):
    for arm in (("S", "D") if leg % 2 == 0 else ("D", "S")):
        eng = retained_sessions()
        t0 = time.perf_counter_ns()
        if arm == "S":
            for e in eng:
                e.close()
        else:
            ts = [threading.Thread(target=e.close) for e in eng]
            for t in ts: t.start()
            for t in ts: t.join()
        res[arm].append((time.perf_counter_ns() - t0) / 1e6)
print(json.dumps(res, indent=1))
