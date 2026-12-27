#!/usr/bin/env python3
"""Apply the registered criteria of lab entry 20261223T1935Z-jw16-chain-list-20 to one g3list run directory.

Arms: S = ane-session from origin/main (20 SUBMITs per pass), L = ane-session from g3/session-list-cap (one
SUBMIT_BATCH per pass), C = the patched binary with ANE_SESSION_CHAIN_SERIAL=1. Blocks: A = 16 legs with
ANE_SESSION_CPUS=2-5 (the registered comparison), B = 8 legs with the variable unset (reported, no criterion),
C = the control block, 4 legs with ANE_SESSION_CPUS=2-5.
"""
import json
import pathlib
import random
import statistics
import sys

DIGEST = "715b3244779915ac"
MEMBERS = 20
SKIP = 5          # passes dropped at the head of every leg (the arming CHAIN and warm-up)
LEGS = 28
MIN_GAIN = 0.02   # criterion 3: L at least this far below S
CTRL_BAND = 0.03  # criterion 4: C within this of S


def ring(path, t0):
    """Ring entries of one leg: (submit, start, end, tasks) with submit >= t0, oldest first."""
    rows = []
    try:
        text = path.read_text()
    except OSError:
        return rows
    for line in text.splitlines():
        p = line.split()
        if line.startswith("#") or len(p) < 6:
            continue
        seq, sub, start, end, tasks, rc = (int(v) for v in p[:6])
        if sub >= t0 and rc == 0:
            rows.append((sub, start, end, tasks))
    rows.sort()
    return rows


def ring_summary(rows):
    """Per pass, from the ring: span (first submit to last end) and device time (sum of start-to-end), in us."""
    if not rows:
        return None
    tasks = sorted({r[3] for r in rows})
    spans, busy, gaps = [], [], []
    if tasks == [MEMBERS]:
        for sub, start, end, _t in rows:
            spans.append((end - sub) / 1e3)
            busy.append((end - start) / 1e3)
    elif tasks == [1]:
        group = [rows[0]]
        for prev, cur in zip(rows, rows[1:]):
            if cur[0] - prev[2] > 60_000:      # the pipe round trip between two passes is far above 60 us
                if len(group) == MEMBERS:
                    spans.append((group[-1][2] - group[0][0]) / 1e3)
                    busy.append(sum(e - s for _q, s, e, _t in group) / 1e3)
                    gaps.extend((b[0] - a[2]) / 1e3 for a, b in zip(group, group[1:]))
                group = []
            group.append(cur)
    out = {"tasks": tasks, "entries": len(rows), "passes": len(spans)}
    if spans:
        out["span_us"] = round(statistics.median(spans), 1)
        out["busy_us"] = round(statistics.median(busy), 1)
    if gaps:
        out["gap_us"] = round(statistics.median(gaps), 2)
    return out


def boot_rel(a, b, draws=10000, seed=20261223):
    """Median of leg medians, relative difference (b - a) / a, with a percentile interval over resampled legs."""
    rng = random.Random(seed)
    point = statistics.median(b) / statistics.median(a) - 1
    vals = []
    for _ in range(draws):
        ra = [rng.choice(a) for _ in a]
        rb = [rng.choice(b) for _ in b]
        vals.append(statistics.median(rb) / statistics.median(ra) - 1)
    vals.sort()
    return point, vals[int(0.025 * draws)], vals[int(0.975 * draws) - 1]


def main():
    out = pathlib.Path(sys.argv[1])
    legs = []
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, arm = f[0], f[1]
        kv = dict(x.split("=", 1) for x in f[2:] if "=" in x)
        digest = f[3]
        try:
            stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"]
        except (OSError, ValueError, KeyError):
            stamps = []
        wall = [s[0] for s in stamps[SKIP:]]
        dev = [s[1] for s in stamps[SKIP:]]
        legs.append({
            "key": key, "arm": arm, "rc": kv.get("rc"), "digest": digest, "jobs": int(kv.get("jobs", -1)),
            "busy_ns": int(kv.get("busy_ns", -1)), "passes": len(stamps),
            "wall": wall, "wall_med": statistics.median(wall) if wall else None,
            "dev_med": statistics.median(dev) if dev else None,
            "ring": ring_summary(ring(out / "logs" / f"{key}.timeline", int(kv.get("t0_ns", 0)))),
            "index": int(key[:2]), "block": kv.get("block"), "cpus": kv.get("cpus"),
        })

    print("leg\tblock\tarm\trc\tdigest\tpasses\tjobs\twall_med_ms\tsession_exec_med_ms\tring")
    for l in legs:
        print(f"{l['key']}\t{l['block']}\t{l['arm']}\t{l['rc']}\t{l['digest']}\t{l['passes']}\t{l['jobs']}\t{l['wall_med']}\t{l['dev_med']}\t{l['ring']}")

    verdicts = []
    ok1 = bool(legs) and len(legs) == LEGS and all(l["rc"] == "0" and l["digest"] == DIGEST and l["passes"] == 200 for l in legs)
    verdicts.append(("1 every leg rc 0, 200 passes, output digest " + DIGEST, ok1))

    def path_ok(l):
        r = l["ring"]
        if not r:
            return False
        if l["arm"] == "L":
            return r["tasks"] == [MEMBERS] and l["jobs"] == l["passes"]
        return r["tasks"] == [1] and l["jobs"] == MEMBERS * l["passes"]
    ok2 = bool(legs) and all(path_ok(l) for l in legs)
    verdicts.append(("2 path: L legs one ring entry of 20 tasks per pass, S and C legs 20 entries of 1 task", ok2))

    def arm_block(arm, block, field="wall_med"):
        return [l[field] for l in legs if l["arm"] == arm and l["block"] == block and l[field]]

    def span(arm, block):
        return [l["ring"]["span_us"] for l in legs
                if l["arm"] == arm and l["block"] == block and l["ring"] and "span_us" in l["ring"]]

    s_main, l_main = arm_block("S", "A"), arm_block("L", "A")
    c_ctrl = arm_block("C", "C")
    ok3 = False
    if len(s_main) == 8 and len(l_main) == 8:
        point, lo, hi = boot_rel(s_main, l_main)
        print("\nblock A (ANE_SESSION_CPUS=2-5), wall per pass seen by the python driver")
        print(f"S leg medians ms: {s_main}\nL leg medians ms: {l_main}")
        print(f"L against S, median of leg medians: {point * 100:+.2f} percent (95 percent interval {lo * 100:+.2f} to {hi * 100:+.2f})")
        pooled_s = statistics.median([w for l in legs if l["arm"] == "S" and l["block"] == "A" for w in l["wall"]])
        pooled_l = statistics.median([w for l in legs if l["arm"] == "L" and l["block"] == "A" for w in l["wall"]])
        print(f"pooled passes: S {pooled_s} ms, L {pooled_l} ms, {100 * (pooled_l / pooled_s - 1):+.2f} percent")
        ok3 = point <= -MIN_GAIN and hi < 0
        sa, la = span("S", "A"), span("L", "A")
        if len(sa) == 8 and len(la) == 8:
            rp, rlo, rhi = boot_rel(sa, la)
            print(f"block A, ring pass span us: S {sa}\n                            L {la}")
            print(f"L against S, ring pass span: {rp * 100:+.2f} percent (95 percent interval {rlo * 100:+.2f} to {rhi * 100:+.2f})")
    sb, lb = arm_block("S", "B"), arm_block("L", "B")
    if len(sb) == 4 and len(lb) == 4:
        point, lo, hi = boot_rel(sb, lb)
        print("\nblock B (ANE_SESSION_CPUS unset), no criterion")
        print(f"S leg medians ms: {sb}\nL leg medians ms: {lb}")
        print(f"L against S, median of leg medians: {point * 100:+.2f} percent (95 percent interval {lo * 100:+.2f} to {hi * 100:+.2f})")
        print(f"ring pass span us: S {span('S', 'B')} L {span('L', 'B')}")
    verdicts.append((f"3 speed, block A: L at least {MIN_GAIN * 100:.0f} percent below S in wall per pass and the interval below 0", ok3))

    if len(c_ctrl) == 2 and len(s_main) == 8:
        rel = statistics.median(c_ctrl) / statistics.median(s_main) - 1
        print(f"\nblock C: C leg medians ms: {c_ctrl}, its L legs {arm_block('L', 'C')}; C against the S legs of block A {rel * 100:+.2f} percent")
        ok4 = abs(rel) <= CTRL_BAND
    else:
        ok4 = False
    verdicts.append((f"4 control: C within {CTRL_BAND * 100:.0f} percent of the S legs of block A", ok4))

    busy_s = [l["ring"]["busy_us"] for l in legs if l["arm"] == "S" and l["block"] == "A" and l["ring"] and "busy_us" in l["ring"]]
    busy_l = [l["ring"]["busy_us"] for l in legs if l["arm"] == "L" and l["block"] == "A" and l["ring"] and "busy_us" in l["ring"]]
    gap_s = [l["ring"]["gap_us"] for l in legs if l["arm"] == "S" and l["block"] == "A" and l["ring"] and "gap_us" in l["ring"]]
    if busy_s and busy_l:
        bs, bl = statistics.median(busy_s), statistics.median(busy_l)
        if gap_s:
            print(f"\nblock A, ring: end of one member to submit of the next in S: {statistics.median(gap_s)} us")
        print(f"block A, ring, start to end: S {bs} us summed over 20 entries, L {bl} us in one entry; "
              f"in-kernel time between two members of a batch: {(bl - bs) / (MEMBERS - 1):.2f} us")

    try:
        post = (out / "post-state.txt").read_text()
    except OSError:
        post = ""
    try:
        delta = (out / "dmesg-delta.txt").read_text()
    except OSError:
        delta = None
    import re
    bad = None if delta is None else len(re.findall(
        r"Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError", delta, re.I))
    ok5 = bad == 0 and "loaded version: 0.5.15.be0e5dc" in post and "dvfs_level=5" in post and "leftover ane-session processes: 0" in post
    verdicts.append(("5 no bad kernel line, module and clock level as before, no session left", ok5))

    print()
    for name, ok in verdicts:
        print(f"criterion {name}: {'PASS' if ok else 'FAIL'}")
    print("ALL PASS" if all(ok for _n, ok in verdicts) else "NOT ALL PASS")


if __name__ == "__main__":
    main()
