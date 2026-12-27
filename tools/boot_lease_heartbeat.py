#!/usr/bin/env python3
"""Emit a read-only Linux boot-lease heartbeat as JSON lines.

Run on the engine host, e.g. python3 tools/boot_lease_heartbeat.py
--lease-file /path/to/host.json --interval 15. The lease snapshot is read
again at each heartbeat; this observer never acquires or renews a lease.

Use driver busy time, not queue depth, lock ownership or process lifetime.
MLX uses the AGX GPU: its counter measures the whole engine, not attribution
of submissions to a particular library. Unobserved seconds earn no busy time;
observed_s distinguishes a cold start or a gap from a measured idle hour.
"""

import argparse
import json
import socket
import time
from collections import deque
from itertools import pairwise
from pathlib import Path

WINDOW_S = 3600
MAX_GAP_S = 300


def counters(root=Path('/sys/class')):
    """Read the cumulative busy_ns contract for each independent device."""
    result = {}
    for engine, kind, prefix, stats in [('ane', 'accel', 'accel', 'ane_stats'),
                                        ('mlx', 'drm', 'card', 'agx_stats')]:
        for path in (root / kind).glob(f'{prefix}[0-9]*/device/{stats}'):
            index = path.parents[1].name[len(prefix):]
            if not index.isdigit():  # exclude DRM connectors
                continue
            try:
                for line in path.read_text().splitlines():
                    fields = line.split()
                    if len(fields) == 2 and fields[0] == 'busy_ns' and fields[1].isdigit():
                        result[engine + index] = int(fields[1])
                        break
            except OSError:  # unbound between discovery and read
                continue
    return result


def recorded_ane(boot_id, now, path=Path('/var/lib/omarchy-util/util.tsv')):
    """Warm-start accel0 from the host recorder (boot8, uptime, busy_ns).

    Older rows store the numeric counter in column 9; with key/value sysfs
    the recorder puts the key there and the counter in column 10.
    """
    last = now - WINDOW_S - MAX_GAP_S
    try:
        with path.open(errors='replace') as rows:
            for row in rows:
                fields = row.split('\t')
                if len(fields) < 11 or fields[1] != boot_id[:8]:
                    continue
                value = fields[9] if fields[8] == 'busy_ns' else fields[8]
                if fields[3].isdigit() and value.isdigit():
                    t = int(fields[3])
                    if last < t < now:
                        yield t, {'ane0': int(value)}
                        last = t
    except OSError:
        return  # optional recorder; start with live counters only


def hourly(samples):
    """Time-weight closed counter intervals ending at the newest sample."""
    now, current = samples[-1]
    cutoff = now - WINDOW_S
    busy = dict.fromkeys(current, 0.0)
    observed = dict.fromkeys(current, 0.0)
    for (start, prev), (end, values) in pairwise(samples):
        dt = end - start
        if not 0 < dt < MAX_GAP_S or end <= cutoff:
            continue
        overlap = end - max(start, cutoff)
        for engine in current.keys() & prev.keys() & values.keys():
            delta = values[engine] - prev[engine]
            if delta < 0:  # driver reload/reset
                continue
            # Prorate the interval straddling the cutoff, capping at
            # wall time (some drivers fold a job in on completion).
            busy[engine] += min(delta / 1e9 / dt, 1.0) * overlap
            observed[engine] += overlap
    return {name: {'real_work_busy_pct': 100.0 * busy[name] / WINDOW_S,
                   'observed_s': observed[name]} for name in current}


def heartbeat(samples, boot_id, lease_file=None):
    now = time.time()
    payload = {'event': 'boot_lease_heartbeat', 'timestamp': now,
               'host': socket.gethostname(), 'boot_id': boot_id,
               'window_s': WINDOW_S, 'engines': hourly(samples)}
    if lease_file is not None:
        state = json.loads(lease_file.read_text())
        lease = state.get('lease')
        payload['host'] = state['host']
        payload['lease_active'] = lease is not None and lease['until'] > now
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lease-file', type=Path, help='host-lease JSON state (read only)')
    parser.add_argument('--interval', type=int, default=15, help='seconds between samples')
    parser.add_argument('--once', action='store_true', help='exit after one measured interval')
    args = parser.parse_args()
    if not 0 < args.interval < MAX_GAP_S:
        parser.error(f'--interval must be between 1 and {MAX_GAP_S - 1} seconds')
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    samples = deque(recorded_ane(boot_id, time.clock_gettime(time.CLOCK_BOOTTIME)))
    samples.append((time.clock_gettime(time.CLOCK_BOOTTIME), counters()))
    while True:
        time.sleep(args.interval)
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        samples.append((now, counters()))
        # Retain the left endpoint of the interval crossing the cutoff.
        while samples[1][0] <= now - WINDOW_S:
            samples.popleft()
        print(json.dumps(heartbeat(samples, boot_id, args.lease_file)), flush=True)
        if args.once:
            return


if __name__ == '__main__':
    main()
