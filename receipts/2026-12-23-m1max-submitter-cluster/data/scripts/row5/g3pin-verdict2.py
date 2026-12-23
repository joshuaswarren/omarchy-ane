#!/usr/bin/env python3
"""Apply the criteria of lab entry 20261223T1652Z-jw16-first-fast-cluster-pin (protocol change of 17:35Z) to one
g3pin-ab2 run directory.

Arms: N = this morning's ane-session confined to cpus 2-5 by a wrapper (the branch's default mask on this chip);
O = the same binary started plainly (its own pin, cpus 2-9); M = mask 4,5 with memory traffic on cpus 2 and 3.
Prints one line per leg, the arm means, a bootstrap interval over legs for the wall difference, and PASS or FAIL
for each criterion.
"""
import collections
import json
import pathlib
import random
import statistics
import sys

SPLIT_MS = 1.26
DIGEST = "715b3244779915ac"
ENC = "5fdcffd63b7127fb-c05bc26754851723"


def submitter_cpus(path):
    """CPUs the busiest ane-session thread was sampled on, with sample counts."""
    rows = []
    try:
        text = path.read_text()
    except OSError:
        return {}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        rows.append({w.split(":")[0]: (int(w.split(":")[1]), int(w.split(":")[2])) for w in parts[2:]})
    if not rows:
        return {}
    growth = {t: rows[-1][t][1] - rows[0].get(t, (0, 0))[1] for t in rows[-1] if not t.startswith("P")}
    sub = max(growth, key=growth.get)
    return dict(collections.Counter(r[sub][0] for r in rows if sub in r))


def boot(a, b, n=10000, seed=20261223):
    """95 percent interval of (mean(a) - mean(b)) / mean(b), legs resampled with replacement."""
    rng = random.Random(seed)
    vals = []
    for _ in range(n):
        ra = [rng.choice(a) for _ in a]
        rb = [rng.choice(b) for _ in b]
        vals.append((statistics.mean(ra) - statistics.mean(rb)) / statistics.mean(rb))
    vals.sort()
    return vals[int(0.025 * n)], vals[int(0.975 * n) - 1]


def main():
    out = pathlib.Path(sys.argv[1])
    legs = collections.defaultdict(list)
    ok_rc = ok_digest = True
    print("leg\tarm\trc\tdigest\twall_median_ms\tdevice_median_ms\tslow_share\tsubmitter_cpus")
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, arm, rc, digest = f[0], f[1], f[3], f[4]
        ok_rc &= rc == "rc=0"
        ok_digest &= digest == DIGEST
        try:
            stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"][1:]
        except (OSError, ValueError, KeyError):
            print(f"{key}\t{arm}\t{rc}\t{digest}\tNA")
            ok_rc = False
            continue
        walls = [s[0] for s in stamps]
        devs = [s[1] for s in stamps]
        slow = sum(d > SPLIT_MS for d in devs) / len(devs)
        cpus = submitter_cpus(out / "logs" / f"{key}.cpu")
        legs[arm].append({"key": key, "wall": statistics.median(walls), "dev": statistics.median(devs),
                          "wall_mean": statistics.mean(walls), "slow": slow, "cpus": cpus})
        print(f"{key}\t{arm}\t{rc}\t{digest}\t{statistics.median(walls):.3f}\t{statistics.median(devs):.3f}\t{100 * slow:.1f}%\t"
              + " ".join(f"cpu{c}:{n}" for c, n in sorted(cpus.items())))
    print()
    for arm in "NOM":
        if legs[arm]:
            w = [l["wall"] for l in legs[arm]]
            d = [l["dev"] for l in legs[arm]]
            wm = [l["wall_mean"] for l in legs[arm]]
            print(f"arm {arm}: {len(w)} legs, wall mean per pass: mean {statistics.mean(wm):.4f} ms (min {min(wm):.3f}, max {max(wm):.3f}); "
                  f"wall median per pass: mean {statistics.mean(w):.4f} ms (min {min(w):.3f}, max {max(w):.3f}); "
                  f"device: mean {statistics.mean(d):.4f} ms; slow share: mean {100 * statistics.mean(l['slow'] for l in legs[arm]):.1f}% "
                  f"(max {100 * max(l['slow'] for l in legs[arm]):.1f}%)")
    print()
    enc_ok = True
    enc_meds = []
    try:
        for line in (out / "encoder.tsv").read_text().splitlines():
            f = line.split("\t")
            kv = dict(x.split("=", 1) for x in f if "=" in x)
            enc_ok &= kv.get("rc") == "0" and f[2] == ENC
            enc_meds.append(float(kv["median_ms"]))
            print(f"encoder {f[0]}: rc={kv.get('rc')} hashes {f[2]} median {kv['median_ms']} ms")
    except (OSError, ValueError, KeyError):
        enc_ok = False
    enc_ok = enc_ok and len(enc_meds) == 2 and abs(enc_meds[1] - enc_meds[0]) / enc_meds[0] < 0.005
    n, o = legs["N"], legs["O"]
    verdicts = []
    verdicts.append(("1 every leg rc=0, MLP digest and encoder hashes as recorded, encoder medians within 0.5 percent",
                     ok_rc and ok_digest and enc_ok))
    pinned = bool(n) and all(l["cpus"] and all(2 <= c <= 5 for c in l["cpus"]) for l in n)
    low = bool(n) and all(l["slow"] < 0.05 for l in n)
    verdicts.append(("2 every N leg: submitter sampled only on cpus 2-5 and slow share under 5 percent", pinned and low))
    if n and o:
        no = boot([l["wall_mean"] for l in n], [l["wall_mean"] for l in o])
        dn = statistics.mean(l["wall_mean"] for l in n)
        do = statistics.mean(l["wall_mean"] for l in o)
        print(f"wall mean per pass, N against O: {100 * (dn - do) / do:+.2f} percent (95 percent interval over legs {100 * no[0]:+.2f} to {100 * no[1]:+.2f})")
        dvn = statistics.mean(l["dev"] for l in n)
        dvo = statistics.mean(l["dev"] for l in o)
        dv = boot([l["dev"] for l in n], [l["dev"] for l in o])
        print(f"device median per pass, N against O: {100 * (dvn - dvo) / dvo:+.2f} percent (95 percent interval over legs {100 * dv[0]:+.2f} to {100 * dv[1]:+.2f})")
        verdicts.append(("3 N mean wall per pass below O, 95 percent interval below zero", no[1] < 0))
    else:
        verdicts.append(("3 N mean wall per pass below O, 95 percent interval below zero", False))
    m = legs["M"]
    if m:
        print("M legs (mask 4,5, memory traffic on cpus 2 and 3): slow share "
              + ", ".join(f"{100 * l['slow']:.1f}%" for l in m) + "; device median "
              + ", ".join(f"{l['dev']:.3f}" for l in m) + " ms (not a criterion)")
    print()
    for text, passed in verdicts:
        print(f"{'PASS' if passed else 'FAIL'}: criterion {text}")
    print("VERDICT: " + ("ALL PASS" if all(p for _, p in verdicts) else "NOT MET"))


if __name__ == "__main__":
    main()
