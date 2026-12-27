#!/usr/bin/env python3
"""Apply the registered criteria of lab entry 20261223T2005Z-jw16-tq-bar-shadow to one g3bar2 run directory (the
second run: the audit is mode 2 and the driver has no skipped_nonzero count)."""
import json
import pathlib
import random
import re
import statistics
import sys

MLP_DIGEST = "715b3244779915ac"
ORIG_ID = "f6797638b173faee1b73c9af1f1210ec76251faf"
MEMBERS = 20
SKIP = 5
MIN_GAIN = 0.05        # criterion 4: mode 1 at least this far below mode 0 in wall per pass
MIN_ENQUEUE_US = 5.0   # criterion 5: one enqueue at least this much shorter at mode 1
ENC_BAND = 0.005       # criterion 6
MIN_VERIFIED = 100000  # criterion 2


def tq(text):
    if not text or text == "none":
        return None
    f = text.strip().split(",")
    return {f[i]: int(f[i + 1]) for i in range(0, len(f) - 1, 2)}


def delta(a, b, key):
    return None if a is None or b is None else b[key] - a[key]


def ring_pass_span(path, t0):
    rows = []
    try:
        text = path.read_text()
    except OSError:
        return None
    for line in text.splitlines():
        p = line.split()
        if line.startswith("#") or len(p) < 6:
            continue
        _seq, sub, start, end, tasks, rc = (int(v) for v in p[:6])
        if sub >= t0 and rc == 0 and tasks == 1:
            rows.append((sub, start, end))
    rows.sort()
    spans, busy, gaps, group = [], [], [], []
    for cur in rows:
        if group and cur[0] - group[-1][2] > 60_000:
            if len(group) == MEMBERS:
                spans.append((group[-1][2] - group[0][0]) / 1e3)
                busy.append(sum(e - s for _q, s, e in group) / 1e3)
                gaps.extend((b[0] - a[2]) / 1e3 for a, b in zip(group, group[1:]))
            group = []
        group.append(cur)
    if not spans:
        return None
    return {"span_us": round(statistics.median(spans), 1), "busy_us": round(statistics.median(busy), 1),
            "gap_us": round(statistics.median(gaps), 2), "passes": len(spans)}


def boot_rel(a, b, draws=10000, seed=20261223):
    rng = random.Random(seed)
    point = statistics.median(b) / statistics.median(a) - 1
    vals = sorted(statistics.median([rng.choice(b) for _ in b]) / statistics.median([rng.choice(a) for _ in a]) - 1
                  for _ in range(draws))
    return point, vals[int(0.025 * draws)], vals[int(0.975 * draws) - 1]


def pair_summary(out, key):
    """Medians over the legs of one g3pair run: the time of one enqueue is list dispatch minus serial d1."""
    try:
        legs = json.loads((out / key / "pair" / "legs.json").read_text())
    except (OSError, ValueError):
        return None
    ser = [l for l in legs if l["arm"] == "serial" and "d1" in l]
    lst = [l for l in legs if l["arm"] == "list" and "dispatch" in l]
    if not ser or not lst:
        return None
    med = statistics.median
    return {"enqueue_us": round(med([l["dispatch"] for l in lst]) - med([l["d1"] for l in ser]), 2),
            "serial_exec_us": med([l["exec_us_med"] for l in ser]), "list_exec_us": med([l["exec_us_med"] for l in lst]),
            "serial_span_us": med([l["span"] for l in ser]), "list_span_us": med([l["span"] for l in lst]),
            "e1": med([l["e1"] for l in ser]), "e2": med([l["e2"] for l in ser]),
            "wall_us": med([l["wall_us_med"] for l in legs]),
            "digests": sorted({d for l in legs for d in l["digests"]})}


def main():
    out = pathlib.Path(sys.argv[1])
    mlp, enc, pair = [], [], []
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        kv = dict(x.split("=", 1) for x in f if "=" in x)
        if f[0] == "mlp":
            key = f"mlp_{f[1]}_{f[2]}_{f[3]}"
            try:
                stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"]
            except (OSError, ValueError, KeyError):
                stamps = []
            wall = [s[0] for s in stamps[SKIP:]]
            mlp.append({"key": key, "phase": f[1], "mode": f[2], "rc": kv.get("rc"), "digest": f[5], "passes": len(stamps),
                        "jobs": int(kv.get("jobs", -1)), "busy_ns": int(kv.get("busy_ns", -1)), "wall": wall,
                        "wall_med": statistics.median(wall) if wall else None,
                        "tq0": tq(kv.get("tq0")), "tq1": tq(kv.get("tq1")),
                        "ring": ring_pass_span(out / "logs" / f"{key}.timeline", int(kv.get("t0_ns", 0)))})
        elif f[0] == "enc":
            med = kv.get("median_ms")
            enc.append({"phase": f[1], "mode": f[2], "rc": kv.get("rc"), "digest": f[5],
                        "median_ms": float(med) if med not in (None, "NA") else None,
                        "tq0": tq(kv.get("tq0")), "tq1": tq(kv.get("tq1"))})
        elif f[0] == "pair":
            pair.append({"phase": f[1], "mode": f[2], "rc": kv.get("rc"), "text": f"P1={kv.get('P1')} P2={kv.get('P2')}",
                         "sum": pair_summary(out, f"pair_{f[1]}_{f[2]}")})

    print("mlp leg\trc\tdigest\tpasses\tjobs\twall_med_ms\tring\twritten/job\tskipped/job")
    for l in mlp:
        w, s = delta(l["tq0"], l["tq1"], "written"), delta(l["tq0"], l["tq1"], "skipped")
        wj = "-" if w is None or l["jobs"] <= 0 else f"{w / l['jobs']:.2f}"
        sj = "-" if s is None or l["jobs"] <= 0 else f"{s / l['jobs']:.2f}"
        print(f"{l['key']}\t{l['rc']}\t{l['digest']}\t{l['passes']}\t{l['jobs']}\t{l['wall_med']}\t{l['ring']}\t{wj}\t{sj}")
    print("\nenc run\trc\tdigests\tmedian_ms")
    for e in enc:
        print(f"{e['phase']} {e['mode']}\t{e['rc']}\t{e['digest']}\t{e['median_ms']}")
    print("\npair run\trc\tsummary")
    for p in pair:
        print(f"{p['phase']} {p['mode']}\t{p['rc']}\t{p['sum']}\t{p['text']}")

    verdicts = []
    enc_digests = {e["digest"] for e in enc}
    pair_digests = {d for p in pair if p["sum"] for d in p["sum"]["digests"]}
    ok1 = (bool(mlp) and all(l["rc"] == "0" and l["digest"] == MLP_DIGEST and l["passes"] == 200 for l in mlp)
           and bool(enc) and all(e["rc"] == "0" for e in enc) and len(enc_digests) == 1 and "none" not in next(iter(enc_digests))
           and bool(pair) and all(p["rc"] == "0" and p["text"] == "P1=PASS P2=PASS" for p in pair) and len(pair_digests) == 1)
    verdicts.append((f"1 every run exits 0 with the same bytes: MLP {MLP_DIGEST}, one encoder digest ({sorted(enc_digests)}), "
                     f"one fixture digest ({sorted(pair_digests)})", ok1))

    try:
        a0, a1 = tq((out / "tq-audit-before.txt").read_text()), tq((out / "tq-audit-after.txt").read_text())
    except OSError:
        a0 = a1 = None
    ver, vnz, mis = delta(a0, a1, "verified"), delta(a0, a1, "verified_nonzero"), delta(a0, a1, "mismatch")
    print(f"\naudit (mode 2): verified {ver} words, of them non-zero {vnz}, mismatch {mis}, written {delta(a0, a1, 'written')}")
    ok2 = mis == 0 and ver is not None and ver >= MIN_VERIFIED and vnz is not None and vnz > 0
    verdicts.append((f"2 audit: no mismatch in at least {MIN_VERIFIED} words read back, some of them non-zero", ok2))

    b2 = [l for l in mlp if l["phase"] == "B" and l["mode"] in ("mode0", "mode1") and l["key"] != "mlp_B_mode0_1"]
    m0 = [l for l in b2 if l["mode"] == "mode0"]
    m1 = [l for l in b2 if l["mode"] == "mode1"]
    ok3 = (len(m0) == 8 and len(m1) == 8
           and all(delta(l["tq0"], l["tq1"], "skipped") == 0 for l in m0)
           and all((delta(l["tq0"], l["tq1"], "skipped") or 0) > 0 for l in m1)
           and all(delta(l["tq0"], l["tq1"], "written") + delta(l["tq0"], l["tq1"], "skipped") == 32 * l["jobs"] for l in b2))
    verdicts.append(("3 accounting: mode 0 legs skip nothing, mode 1 legs skip words, written plus skipped is 32 per job", ok3))

    ok4 = False
    if len(m0) == 8 and len(m1) == 8 and all(l["wall_med"] for l in b2):
        w0, w1 = [l["wall_med"] for l in m0], [l["wall_med"] for l in m1]
        point, lo, hi = boot_rel(w0, w1)
        print(f"\nMLP chain, wall per pass, leg medians ms: mode 0 {w0}\n                                          mode 1 {w1}")
        print(f"mode 1 against mode 0: {point * 100:+.2f} percent (95 percent interval {lo * 100:+.2f} to {hi * 100:+.2f})")
        p0 = statistics.median([w for l in m0 for w in l["wall"]])
        p1 = statistics.median([w for l in m1 for w in l["wall"]])
        print(f"pooled passes: mode 0 {p0} ms, mode 1 {p1} ms, {100 * (p1 / p0 - 1):+.2f} percent")
        ok4 = point <= -MIN_GAIN and hi < 0
        r0 = [l["ring"]["span_us"] for l in m0 if l["ring"]]
        r1 = [l["ring"]["span_us"] for l in m1 if l["ring"]]
        if len(r0) == 8 and len(r1) == 8:
            rp, rlo, rhi = boot_rel(r0, r1)
            print(f"ring pass span us: mode 0 {r0}\n                   mode 1 {r1}")
            print(f"mode 1 against mode 0, ring pass span: {rp * 100:+.2f} percent (95 percent interval {rlo * 100:+.2f} to {rhi * 100:+.2f})")
            g0 = statistics.median([l["ring"]["gap_us"] for l in m0])
            g1 = statistics.median([l["ring"]["gap_us"] for l in m1])
            b0 = statistics.median([l["ring"]["busy_us"] for l in m0])
            b1 = statistics.median([l["ring"]["busy_us"] for l in m1])
            print(f"ring, end of one member to submit of the next: mode 0 {g0} us, mode 1 {g1} us; "
                  f"sum of start-to-end per pass: mode 0 {b0} us, mode 1 {b1} us")
    verdicts.append((f"4 speed: MLP wall per pass at mode 1 at least {MIN_GAIN * 100:.0f} percent below mode 0, interval below 0", ok4))

    ps = {(p["phase"], p["mode"]): p["sum"] for p in pair if p["sum"]}
    e0, e1 = ps.get(("B", "mode0")), ps.get(("B", "mode1"))
    ok5 = False
    if e0 and e1:
        print(f"\none ane_tm_enqueue (fixture pair, list submit-to-start minus serial): "
              f"installed module {ps.get(('A', 'orig'), {}).get('enqueue_us')} us, audit {ps.get(('B', 'audit'), {}).get('enqueue_us')} us, "
              f"mode 0 {e0['enqueue_us']} us, mode 1 {e1['enqueue_us']} us")
        print(f"fixture CHAIN, session exec us: mode 0 serial {e0['serial_exec_us']} list {e0['list_exec_us']}; "
              f"mode 1 serial {e1['serial_exec_us']} list {e1['list_exec_us']}")
        ok5 = e0["enqueue_us"] - e1["enqueue_us"] >= MIN_ENQUEUE_US
    verdicts.append((f"5 one enqueue is at least {MIN_ENQUEUE_US} us shorter at mode 1 than at mode 0", ok5))

    eb0 = [e["median_ms"] for e in enc if e["phase"] == "B" and e["mode"] == "mode0" and e["median_ms"]]
    eb1 = [e["median_ms"] for e in enc if e["phase"] == "B" and e["mode"] == "mode1" and e["median_ms"]]
    ea = [e["median_ms"] for e in enc if e["phase"] == "A" and e["median_ms"]]
    ok6 = False
    if len(eb0) == 2 and len(eb1) == 2 and ea:
        rel = statistics.mean(eb1) / statistics.mean(eb0) - 1
        rel_a = statistics.mean(eb0) / ea[0] - 1
        print(f"\nencoder medians ms: installed module {ea}, mode 0 {eb0}, mode 1 {eb1}; mode 1 against mode 0 {rel * 100:+.3f} percent, "
              f"mode 0 against the installed module {rel_a * 100:+.3f} percent")
        ok6 = abs(rel) <= ENC_BAND and abs(rel_a) <= ENC_BAND
    verdicts.append((f"6 encoder: mode 1 within {ENC_BAND * 100:.1f} percent of mode 0, and mode 0 within that of the installed module", ok6))

    try:
        post, runlog = (out / "post-state.txt").read_text(), (out / "run.log").read_text()
        delta_text = (out / "dmesg-delta.txt").read_text()
    except OSError:
        post = runlog = ""
        delta_text = None
    bad = None if delta_text is None else len(re.findall(
        r"Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError|TQ_BAR1",
        delta_text, re.IGNORECASE))
    ok7 = (bad == 0 and f"loaded build id: {ORIG_ID}" in post and "wedged: 0" in post
           and "leftover ane-session processes: 0" in post and "restore: OK" in runlog and "parameters unchanged" in runlog
           and any(l["phase"] == "C" and l["rc"] == "0" and l["digest"] == MLP_DIGEST for l in mlp))
    verdicts.append(("7 the installed module is back with its parameters, a leg on it gives the digest, no bad kernel line", ok7))

    print()
    for name, ok in verdicts:
        print(f"criterion {name}: {'PASS' if ok else 'FAIL'}")
    print("ALL PASS" if all(ok for _n, ok in verdicts) else "NOT ALL PASS")


if __name__ == "__main__":
    main()
