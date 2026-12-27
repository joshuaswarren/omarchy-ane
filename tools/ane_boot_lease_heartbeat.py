#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Boot lease heartbeat with the hourly real-work busy ratio of each engine.

Every beat prints one JSON line that says which boot is alive and how busy each
engine was over the preceding 3600 s:

    {"kind": "boot-lease-heartbeat", "boot_id": "...", "uptime_s": 5000.0,
     "engines": {"ane0": {"real_work_busy_pct": 12.5, "window_s": 3600.0, ...}}}

real_work_busy_pct is delta(busy_ns) / delta(time) of the counters the drivers
export, so it is time the engine executed jobs. A held lock or a queued ticket
does not count. It does not tell one job from another: filler jobs and desktop
rendering count too.

    ane<N>   /sys/class/accel/accel<N>/device/ane_stats
    gpu<N>   /sys/class/drm/renderD<128+N>/device/agx_stats (the engine MLX uses)

real_work_busy_pct is null, never 0.0, when it was not measured. "status" says why:

    ok               measured
    warming-up       one sample so far, and the boot is older than the window
    counter-stalled  jobs completed but busy_ns never moved
    no-counter       the device is there but exports no busy_ns

window_s is the time the value really covers. It is shorter than 3600 until an
hour of samples exists. stalled_s is the part of it where jobs completed while
busy_ns stood still; above 0 the percentage is a lower bound.
"""

import argparse
import itertools
import json
import os
import pathlib
import re
import sys
import time

WINDOW_S = 3600.0
INTERVAL_S = 60.0
FEEDS = (
    ("ane", "class/accel", re.compile(r"accel(\d+)$"), 0, "ane_stats"),
    ("gpu", "class/drm", re.compile(r"renderD(\d+)$"), 128, "agx_stats"),
)
DEFAULT_STATE = "~/.local/state/omarchy-ane/boot-lease-heartbeat.json"


def parse_stats(text):
    """Return [busy_ns, jobs] from `key value` lines, or None without busy_ns."""
    values = dict(line.split(None, 1) for line in text.splitlines() if " " in line)
    try:
        return [int(values["busy_ns"]), int(values.get("jobs", 0))]
    except (KeyError, ValueError):
        return None


def read_engines(sysfs):
    """Return {engine: [busy_ns, jobs] or None} for every engine present."""
    engines = {}
    for prefix, directory, pattern, base, node in FEEDS:
        for device in sorted(pathlib.Path(sysfs, directory).glob("*")):
            match = pattern.match(device.name)
            if not match:
                continue
            stats = device / "device" / node
            # Other vendors' GPUs have render nodes too, but no agx_stats.
            if prefix == "gpu" and not stats.exists():
                continue
            try:
                counters = parse_stats(stats.read_text())
            except OSError:
                counters = None
            engines[f"{prefix}{int(match.group(1)) - base}"] = counters
    return engines


def window_points(points, now, window=WINDOW_S, slack=2 * INTERVAL_S):
    """Return the points that bound and fill the window ending at now.

    The left edge is the newest point at or before the window start. A point
    more than `slack` before it is dropped: after a sampler gap it would turn
    the hourly value into a longer average.
    """
    start = now - window
    before = [p for p in points if start - slack <= p[0] <= start]
    return before[-1:] + [p for p in points if start < p[0] <= now]


def busy_ratio(points, now, window=WINDOW_S):
    """Return the heartbeat fields of one engine from [uptime, busy_ns, jobs] points."""
    # The counters start at 0 at boot, so a boot inside the window is a point.
    if now <= window:
        points = [[0.0, 0, 0]] + points
    used = window_points(points, now, window)
    result = {"real_work_busy_pct": None, "window_s": 0.0, "stalled_s": 0.0, "jobs": 0}
    if len(used) < 2 or used[-1][0] <= used[0][0]:
        return {**result, "status": "warming-up"}

    busy = jobs = 0
    stalled = 0.0
    for (t0, busy0, jobs0), (t1, busy1, jobs1) in itertools.pairwise(used):
        # A driver reload restarts both counters at 0.
        if busy1 < busy0 or jobs1 < jobs0:
            busy0 = jobs0 = 0
        busy += busy1 - busy0
        jobs += jobs1 - jobs0
        if jobs1 > jobs0 and busy1 == busy0:
            stalled += t1 - t0
    span = used[-1][0] - used[0][0]
    result.update(window_s=round(span, 1), stalled_s=round(stalled, 1), jobs=jobs)
    if jobs and not busy:
        return {**result, "status": "counter-stalled"}
    pct = min(100.0 * busy / (span * 1e9), 100.0)
    return {**result, "real_work_busy_pct": round(pct, 4), "status": "ok"}


def load_samples(path, boot_id):
    """Return this boot's [uptime, engines] samples; another boot's do not count."""
    try:
        state = json.loads(path.read_text())
        return state["samples"] if state["boot_id"] == boot_id else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_samples(path, boot_id, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"boot_id": boot_id, "samples": samples}))
    os.replace(tmp, path)


def beat(state, engines, boot_id, uptime, wall):
    """Record one sample and return the heartbeat payload."""
    samples = [s for s in load_samples(state, boot_id) if s[0] < uptime]
    samples.append([uptime, engines])
    samples = window_points(samples, uptime)
    save_samples(state, boot_id, samples)

    report = {}
    for name, counters in engines.items():
        if counters is None:
            report[name] = {"real_work_busy_pct": None, "status": "no-counter"}
            continue
        points = [[t, *seen[name]] for t, seen in samples if seen.get(name)]
        report[name] = busy_ratio(points, uptime)
    return {
        "kind": "boot-lease-heartbeat",
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(wall)),
        "boot_id": boot_id,
        "uptime_s": round(uptime, 1),
        "engines": report,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="print one beat and exit")
    parser.add_argument("--state", default=DEFAULT_STATE, help="sample file (default: %(default)s)")
    parser.add_argument("--sysfs", default="/sys", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    state = pathlib.Path(args.state).expanduser()
    boot_id = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    while True:
        uptime = time.clock_gettime(time.CLOCK_BOOTTIME)
        payload = beat(state, read_engines(args.sysfs), boot_id, uptime, time.time())
        print(json.dumps(payload), flush=True)
        if args.once:
            return 0
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
