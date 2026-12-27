#!/usr/bin/env python3
"""Apply the criteria of the third row of lab entry 20261223T1652Z-jw16-first-fast-cluster-pin to one g3knob run
directory. Arms: N = ANE_SESSION_CPUS=2-5, O = unset, F = 6-9; plus the negative control in negative.tsv."""
import collections
import json
import pathlib
import statistics
import sys

SPLIT_MS = 1.26
DIGEST = "715b3244779915ac"


def cpus_by_thread(path):
    """({cpu: samples} of the busiest ane-session thread, {cpu: samples} of the python driver)."""
    rows = []
    try:
        text = path.read_text()
    except OSError:
        return {}, {}
    for line in text.splitlines():
        parts = line.split()
        if line.startswith("#") or len(parts) < 3:
            continue
        rows.append({w.split(":")[0]: (int(w.split(":")[1]), int(w.split(":")[2])) for w in parts[2:]})
    if not rows:
        return {}, {}
    growth = {t: rows[-1][t][1] - rows[0].get(t, (0, 0))[1] for t in rows[-1] if not t.startswith("P")}
    sub = max(growth, key=growth.get)
    drv = next((t for t in rows[-1] if t.startswith("P")), None)
    return (dict(collections.Counter(r[sub][0] for r in rows if sub in r)),
            dict(collections.Counter(r[drv][0] for r in rows if drv and drv in r)))


def main():
    out = pathlib.Path(sys.argv[1])
    legs = collections.defaultdict(list)
    ok = True
    print("leg\tarm\trc\tdigest\twall_mean_ms\twall_median_ms\tdevice_median_ms\tslow_share\tsubmitter_cpus\tdriver_cpus")
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, arm, rc, digest = f[0], f[1], f[3], f[4]
        ok &= rc == "rc=0" and digest == DIGEST
        try:
            stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"][1:]
        except (OSError, ValueError, KeyError):
            print(f"{key}\t{arm}\t{rc}\t{digest}\tNA")
            ok = False
            continue
        walls = [s[0] for s in stamps]
        devs = [s[1] for s in stamps]
        slow = sum(d > SPLIT_MS for d in devs) / len(devs)
        sub, drv = cpus_by_thread(out / "logs" / f"{key}.cpu")
        legs[arm].append({"wall_mean": statistics.mean(walls), "dev": statistics.median(devs), "slow": slow, "sub": sub, "drv": drv})
        fmt = lambda c: " ".join(f"cpu{k}:{n}" for k, n in sorted(c.items()))
        print(f"{key}\t{arm}\t{rc}\t{digest}\t{statistics.mean(walls):.4f}\t{statistics.median(walls):.3f}\t{statistics.median(devs):.3f}\t{100 * slow:.1f}%\t{fmt(sub)}\t{fmt(drv)}")
    print()
    n, o, f_ = legs["N"], legs["O"], legs["F"]
    for arm, ls in (("N", n), ("O", o), ("F", f_)):
        if ls:
            print(f"arm {arm}: {len(ls)} legs, wall mean per pass {statistics.mean(l['wall_mean'] for l in ls):.4f} ms, "
                  f"device median {statistics.mean(l['dev'] for l in ls):.4f} ms, slow share mean {100 * statistics.mean(l['slow'] for l in ls):.1f}%")
    neg_ok = False
    try:
        neg = dict(x.split("=", 1) for x in (out / "negative.tsv").read_text().strip().split("\t")[1:])
        neg_ok = neg["rc"] != "0" and neg["jobs"] == "0" and neg["message"] == "1"
        print(f"negative control: rc={neg['rc']} jobs={neg['jobs']} message lines={neg['message']}")
    except (OSError, ValueError, KeyError):
        pass
    verdicts = [
        ("1 every leg rc=0 with the recorded digest", ok),
        ("2 every N leg: submitter sampled only on cpus 2-5, slow share under 5 percent",
         bool(n) and all(l["sub"] and all(2 <= c <= 5 for c in l["sub"]) and l["slow"] < 0.05 for l in n)),
        ("3 the driver is not confined: sampled outside cpus 2-5 in at least one N leg",
         any(any(not 2 <= c <= 5 for c in l["drv"]) for l in n)),
        ("4 every O leg: submitter sampled on both clusters", bool(o) and all(any(c <= 5 for c in l["sub"]) and any(c >= 6 for c in l["sub"]) for l in o)),
        ("5 the F leg: submitter sampled only on cpus 6-9", bool(f_) and all(l["sub"] and all(6 <= c <= 9 for c in l["sub"]) for l in f_)),
        ("6 a CPU that does not exist stops the launch: non-zero exit, the message, no job", neg_ok),
        ("7 N mean wall per pass below O's (direction; the size is the A/B row's)",
         bool(n) and bool(o) and statistics.mean(l["wall_mean"] for l in n) < statistics.mean(l["wall_mean"] for l in o)),
    ]
    print()
    for text, passed in verdicts:
        print(f"{'PASS' if passed else 'FAIL'}: criterion {text}")
    print("VERDICT: " + ("ALL PASS" if all(p for _, p in verdicts) else "NOT MET"))


if __name__ == "__main__":
    main()
