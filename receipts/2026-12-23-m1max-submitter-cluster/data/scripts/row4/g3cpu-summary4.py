#!/usr/bin/env python3
"""Summarise one g3cpu-probe4 row directory (adds the spinner and the busy share of every CPU over the leg): per leg, the share of passes in the slow state, the number of state
changes, and how the pass state lines up with the CPU of the session's busiest thread during that pass."""
import bisect
import collections
import json
import pathlib
import statistics
import sys

SPLIT_MS = 1.26  # device ms per pass: fast state near 1.19, slow state near 1.33 (row 2)


def cpu_samples(path):
    """Return (times, rows); rows[i] = {tid: (cpu, ticks)} with the parent under its P<pid> key."""
    times, rows = [], []
    if not path.exists():
        return times, rows
    for line in path.read_text().splitlines():
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        row = {}
        for word in parts[2:]:
            tid, cpu, ticks, _state = word.split(":")
            row[tid] = (int(cpu), int(ticks))
        times.append(int(parts[0]))
        rows.append(row)
    return times, rows


def main():
    out = pathlib.Path(sys.argv[1])
    print("leg\tmask\tspin\tother_busy_cpus\tsampler\trc\tdigest\tpasses\twall_median_ms\tdevice_median_ms\tslow_share\tstate_changes\tfast_median\tslow_median\tbusy_per_job_us\tsubmitter_cpu_share\tslow_share_by_cpu\tdriver_cpu_share")
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, mask, sampler, rc, digest = f[0], f[1], f[2].split("=")[1], f[3], f[4]
        kv = dict(x.split("=", 1) for x in f[5:] if "=" in x)
        jobs, busy = int(kv["jobs"]), int(kv["busy_ns"])
        spin = kv.get("spin", "none")
        other = "NA"
        try:
            s0 = dict((w.split(":")[0], (int(w.split(":")[1]), int(w.split(":")[2]))) for w in (out / "logs" / f"{key}.stat0").read_text().split())
            s1 = dict((w.split(":")[0], (int(w.split(":")[1]), int(w.split(":")[2]))) for w in (out / "logs" / f"{key}.stat1").read_text().split())
            util = {}
            for cpu in s0:
                b, i = s1[cpu][0] - s0[cpu][0], s1[cpu][1] - s0[cpu][1]
                util[cpu] = 100 * b / (b + i) if b + i else 0
            other = " ".join(f"{c[3:]}:{u:.0f}%" for c, u in sorted(util.items(), key=lambda kv: int(kv[0][3:])))
        except (OSError, ValueError, KeyError):
            pass
        try:
            stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"][1:]
        except (OSError, ValueError, KeyError):
            print(f"{key}\t{mask}\t{sampler}\t{rc}\t{digest}\t0")
            continue
        devs = [s[1] for s in stamps]
        walls = [s[0] for s in stamps]
        slow = [d > SPLIT_MS for d in devs]
        changes = sum(1 for a, b in zip(slow, slow[1:]) if a != b)
        fast_vals = [d for d in devs if d <= SPLIT_MS]
        slow_vals = [d for d in devs if d > SPLIT_MS]
        times, rows = cpu_samples(out / "logs" / f"{key}.cpu")
        sub_share = by_cpu = drv_share = "NA"
        if times and len(stamps[0]) > 2:
            # the submitter is the session thread whose ticks grew most over the leg
            first, last = rows[0], rows[-1]
            growth = {t: last[t][1] - first.get(t, (0, 0))[1] for t in last if not t.startswith("P")}
            submitter = max(growth, key=growth.get)
            driver = next((t for t in last if t.startswith("P")), None)
            cpu_count, drv_count = collections.Counter(), collections.Counter()
            per_cpu = collections.defaultdict(lambda: [0, 0])
            for (wall, _dev, end), is_slow in zip(stamps, slow):
                lo = bisect.bisect_left(times, end - int(wall * 1e6))
                hi = bisect.bisect_right(times, end)
                cpus = [rows[i][submitter][0] for i in range(lo, hi) if submitter in rows[i]]
                if not cpus and lo < len(rows) and submitter in rows[min(lo, len(rows) - 1)]:
                    cpus = [rows[min(lo, len(rows) - 1)][submitter][0]]
                if not cpus:
                    continue
                cpu = collections.Counter(cpus).most_common(1)[0][0]
                cpu_count[cpu] += 1
                per_cpu[cpu][0] += 1
                per_cpu[cpu][1] += is_slow
                if driver:
                    dc = [rows[i][driver][0] for i in range(lo, hi) if driver in rows[i]]
                    if dc:
                        drv_count[collections.Counter(dc).most_common(1)[0][0]] += 1
            total = sum(cpu_count.values()) or 1
            sub_share = " ".join(f"cpu{c}:{100 * n / total:.0f}%" for c, n in sorted(cpu_count.items()))
            by_cpu = " ".join(f"cpu{c}:{100 * s / n:.0f}%of{n}" for c, (n, s) in sorted(per_cpu.items()))
            dtotal = sum(drv_count.values()) or 1
            drv_share = " ".join(f"cpu{c}:{100 * n / dtotal:.0f}%" for c, n in sorted(drv_count.items()))
        fm = f"{statistics.median(fast_vals):.3f}" if fast_vals else "NA"
        sm = f"{statistics.median(slow_vals):.3f}" if slow_vals else "NA"
        print(f"{key}\t{mask}\t{spin}\t{other}\t{sampler}\t{rc}\t{digest}\t{len(devs)}\t{statistics.median(walls):.3f}\t{statistics.median(devs):.3f}\t"
              f"{100 * sum(slow) / len(slow):.1f}%\t{changes}\t{fm}\t{sm}\t{busy / jobs / 1000 if jobs else 0:.2f}\t{sub_share}\t{by_cpu}\t{drv_share}")


if __name__ == "__main__":
    main()
