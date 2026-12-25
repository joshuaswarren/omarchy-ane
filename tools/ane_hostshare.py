#!/usr/bin/env python3
"""Host share of a repeated one-program ANE loop, and the ceiling it puts on a list submit.

A probe loop runs one program N times and prints one line per run:
  RUN fixture=F hops=N jobs=J wall_us=W busy_us=B call_med_us=M call_min_us=L
wall_us and busy_us are per job (wall time of the loop over N, and the driver's busy_ns delta over J jobs).
The cost a batched submit could remove is the part of a call the device is not busy: host = wall - busy.
Posting n calls in one round trip pays that once instead of n times, so the most it saves is (n-1)/n of the share.
That is an upper bound: it assumes the whole host cost is removable. The probe also prints driver answers:
  ABI batch2 ret=R errno=E        (ane_exec_batch, 2 calls)
  ABI sync_out_fence ret=R errno=E (ane_exec_sync with ANE_SUBMIT_SYNC_OUT_FENCE)

usage: ane_hostshare.py --summarize FILE...
"""
import errno
import math
import re
import statistics
import sys

LISTS = (2, 4, 8, 16)
RUN = re.compile(r"^RUN fixture=(\S+) hops=(\d+) jobs=(\d+) wall_us=([\d.]+) busy_us=([\d.]+) "
                 r"call_med_us=([\d.]+) call_min_us=([\d.]+)$")
ABI = re.compile(r"^ABI (\S+) ret=(-?\d+) errno=(\d+)$")


class HostShareError(Exception):
    pass


def parse(lines):
    runs, abi = [], {}
    for ln in lines:
        ln = ln.strip()
        if ln.split(maxsplit=1)[:1] == ["RUN"]:
            # A RUN record is measurement evidence even if a field is
            # malformed or the row was truncated. Do not summarize around it.
            m = RUN.fullmatch(ln)
            if not m:
                raise HostShareError(f"unparseable RUN line: {ln}")
            f, hops, jobs, wall, busy, med, lo = m.groups()
            try:
                run = {"fixture": f, "hops": int(hops), "jobs": int(jobs), "wall": float(wall),
                       "busy": float(busy), "med": float(med), "min": float(lo)}
            except ValueError:
                raise HostShareError(f"unparseable RUN line: {ln}") from None
            for key, field in (("wall", "wall_us"), ("busy", "busy_us"),
                               ("med", "call_med_us"), ("min", "call_min_us")):
                if not math.isfinite(run[key]):
                    raise HostShareError(f"{f}: RUN {field} is not finite")
            runs.append(run)
            continue
        m = ABI.match(ln)
        if m:
            abi[m.group(1)] = (int(m.group(2)), errno.errorcode.get(int(m.group(3)), m.group(3)))
    return {"runs": runs, "abi": abi}


def summarize(lines):
    runs = parse(lines)["runs"]
    out = {}
    for r in runs:
        if r["jobs"] != r["hops"]:
            raise HostShareError(f"{r['fixture']}: jobs {r['jobs']} != calls {r['hops']}; busy time is not attributable")
        if r["wall"] <= 0:
            raise HostShareError(f"{r['fixture']}: wall {r['wall']} us/job is not positive")
        if r["busy"] > r["wall"]:
            raise HostShareError(f"{r['fixture']}: busy {r['busy']} us/job above wall {r['wall']} us/job")
        out.setdefault(r["fixture"], []).append(r)
    res = {}
    for f, rs in out.items():
        if len(rs) < 3:
            raise HostShareError(f"{f}: {len(rs)} run(s); need at least 3")
        shares = [(r["wall"] - r["busy"]) / r["wall"] for r in rs]
        wall = statistics.median(r["wall"] for r in rs)
        busy = statistics.median(r["busy"] for r in rs)
        share = statistics.median(shares)
        res[f] = {"runs": len(rs), "wall_us": wall, "busy_us": busy, "host_us": statistics.median(r["wall"] - r["busy"] for r in rs),
                  "host_share": share, "share_min": min(shares), "share_max": max(shares),
                  "call_med_us": statistics.median(r["med"] for r in rs),
                  "ceiling": {n: (n - 1) / n * share for n in LISTS}}
    return res


def render(res, abi):
    rows = []
    for f, s in sorted(res.items()):
        rows.append(f"{f}: {s['runs']} runs  wall {s['wall_us']:.1f} us/job  busy {s['busy_us']:.1f} us/job  "
                    f"host {s['host_us']:.1f} us  host share {s['host_share']*100:.1f}% "
                    f"(runs {s['share_min']*100:.1f}-{s['share_max']*100:.1f}%)")
        rows.append("  list-submit ceiling: " + "  ".join(f"n={n} {s['ceiling'][n]*100:.1f}%" for n in LISTS))
    for k, (ret, name) in sorted(abi.items()):
        rows.append(f"ABI {k}: ret {ret} {name}")
    return "\n".join(rows)


def main(argv):
    if len(argv) < 3 or argv[1] != "--summarize":
        print(__doc__, file=sys.stderr)
        return 2
    lines = []
    for p in argv[2:]:
        with open(p, encoding="utf-8") as fh:
            lines += fh.read().splitlines()
    try:
        res = summarize(lines)
    except HostShareError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    if not res:
        print("refused: no RUN lines", file=sys.stderr)
        return 2
    print(render(res, parse(lines)["abi"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
