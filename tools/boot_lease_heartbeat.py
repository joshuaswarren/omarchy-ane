#!/usr/bin/env python3
"""Emit a read-only Linux boot-lease heartbeat as JSON lines.

Run on the engine host, e.g. python3 tools/boot_lease_heartbeat.py
--lease-file /path/to/host.json --interval 15. The lease snapshot is read
again at each heartbeat; this observer never acquires or renews a lease.

For a lease-specific heartbeat pass --lane and --acquired-at from the
original grant. All contenders must use the same authoritative host file.
A mismatch emits boot_lease_rejected and exits 1. Sum boot_lane_collisions
over these JSON lines to count requests denied by a live owner; a missing
or expired lease is also rejected but is not a collision.

Separately, boot_lane_collisions_by_engine_pair counts pairs of grants on
different lanes and engines that overlapped in the trailing hour. Keys are
sorted engine names joined by ":" (e.g. "ane0:mlx0"). The host snapshot may
include a "leases" list of current or recent grants alongside "lease", the
sole authority for requests. Each grant has lane, engine (e.g. ane0),
acquired_at and until (Unix seconds). A lane named after a sampled engine
needs no engine field. Supply recent grants to cover time before startup;
the reporter retains observed intervals, not projected time until expiry.

Use driver busy time, not queue depth, lock ownership or process lifetime.
MLX uses the AGX GPU: its counter measures the whole engine, not attribution
of submissions to a particular library. Unobserved seconds earn no busy time;
observed_s distinguishes a cold start or a gap from a measured idle hour.

Every payload carries the device-tree identity (SoC, board, and model).
The lease file's host label is authoritative. Without a lease file, use
--host or BOOT_LEASE_HOST to report a synthetic label.

To run the observer from the collector without installing it on the Mac:
    python3 tools/boot_lease_heartbeat.py --collect 'Mac mini M6' host-d \\
        --lease-file /path/to/host-d.json --interval 60
Use the collector's SSH alias in place of host-d. The Mac samples its own
counters and identifies itself. Only the collector reads the lease file.
Keep both clocks synchronized: lease checks use the collector's clock, but
the report uses the Mac's sample timestamp, not the time SSH delivered it.

On the collector, run once per hour:
    python3 tools/boot_lease_heartbeat.py --g05-feed logs/*.jsonl
This prints one G05 dashboard snapshot from heartbeat logs (stdin if no
files). Each Mac's real_work_busy_ratio is the busiest engine's fraction
of the trailing hour, not a sum of possibly concurrent work. A Mac with
no heartbeat in the hour has a null ratio; a measured idle Mac has 0.0.
Use the pair counts from that same snapshot, never the sum of successive
heartbeats. Missing or pre-detector snapshots have null counts.
"""

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
from collections import deque
from contextlib import nullcontext
from itertools import combinations, pairwise
from pathlib import Path
from typing import NamedTuple

WINDOW_S = 3600
MAX_GAP_S = 300
DEFAULT_HOST = 'host-unknown'
PAIR_COUNTS = 'boot_lane_collisions_by_engine_pair'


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


class LeaseRequest(NamedTuple):
    lane: str
    acquired_at: float


class CollisionWindow:
    """Last observed end of each grant on this host and boot."""

    def __init__(self):
        self.scope = None
        self.ends = {}

    def hourly(self, state, boot_id, engines, now):
        host = state.get('host')
        if self.scope != (host, boot_id):
            self.scope = (host, boot_id)
            self.ends.clear()
        cutoff = now - WINDOW_S
        self.ends = {grant: end for grant, end in self.ends.items() if end > cutoff}

        leases = [state.get('lease')]
        if isinstance(state.get('leases'), list):
            leases.extend(state['leases'])
        for lease in leases:
            if not isinstance(lease, dict):
                continue
            if lease.get('host', host) != host or lease.get('boot_id', boot_id) != boot_id:
                continue
            lane = lease.get('lane')
            if not isinstance(lane, str) or not lane.strip():
                continue
            engine = lease.get('engine', lane if lane in engines else None)
            if not isinstance(engine, str) or not engine.strip() or ':' in engine:
                continue
            start, until = lease.get('acquired_at'), lease.get('until')
            if not all(type(t) in (int, float) and -math.inf < t < math.inf for t in (start, until)):
                continue
            # A replaced lease may have been released early. Never carry
            # its advertised expiry forward past the last observation.
            end = min(until, now)
            if start < end and end > cutoff:
                grant = (engine, lane, start)
                self.ends[grant] = max(self.ends.get(grant, start), end)

        names = set(engines) | {engine for engine, _, _ in self.ends}
        counts = {f'{a}:{b}': 0 for a, b in combinations(sorted(names), 2)}
        for first, second in combinations(self.ends, 2):
            a, lane_a, start_a = first
            b, lane_b, start_b = second
            if a == b or lane_a == lane_b:
                continue
            if max(start_a, start_b) < min(self.ends[first], self.ends[second]):
                counts[':'.join(sorted((a, b)))] += 1
        return counts


def device_identity(root=Path('/')):
    """SoC, board and model of the machine, from its booted device tree.

    compatible is a NUL-separated list, most specific first: the board is its
    apple,jNNN row, the SoC its apple,tNNNN row. Missing or unreadable fields
    stay None instead of raising: a heartbeat must still emit on a host whose
    device tree cannot be read, or it cannot report the problem.
    """
    tree = root / 'proc/device-tree'
    identity = {'soc': None, 'board': None, 'model': None}
    try:
        compatible = (tree / 'compatible').read_bytes().decode(errors='replace').split('\0')
    except OSError:
        compatible = []
    for entry in compatible:
        if entry.startswith('apple,t') and entry[len('apple,t'):].isdigit():
            identity['soc'] = entry[len('apple,'):]
        elif entry.startswith('apple,j') and identity['board'] is None:
            identity['board'] = entry
    try:
        model = (tree / 'model').read_bytes().split(b'\0')[0].decode(errors='replace').strip()
        identity['model'] = model or None
    except OSError:
        pass
    return identity


def heartbeat(samples, boot_id, lease_file=None, *, request=None, device=None,
              host=DEFAULT_HOST, collisions=None):
    if request is not None and lease_file is None:
        raise ValueError('a lease request requires a host lease file')
    now = time.time()
    payload = {'event': 'boot_lease_heartbeat', 'timestamp': now,
               'host': host, 'boot_id': boot_id,
               'window_s': WINDOW_S, 'engines': hourly(samples)}
    if device is not None:
        payload.update(device)
    return attach_lease(payload, lease_file, request, now, collisions)


def attach_lease(payload, lease_file, request, now, collisions=None):
    state = {'host': payload['host']}
    if lease_file is not None:
        state = json.loads(lease_file.read_text())
        lease = state.get('lease')
        payload['host'] = state['host']
        active = lease is not None and lease['until'] > now
        payload['lease_active'] = active
        if request is not None:
            # A lane name can be reused. Match the grant, not just the lane
            # or its mutable expiry, against this single host-lease snapshot.
            accepted = (active and lease.get('lane') == request.lane
                        and lease.get('acquired_at') == request.acquired_at)
            payload['lease_accepted'] = accepted
            payload['boot_lane_collisions'] = int(active and not accepted)
            if not accepted:
                payload['event'] = 'boot_lease_rejected'
    if collisions is None:
        collisions = CollisionWindow()
    # Align the window with the busy counters, even when collection lags.
    payload[PAIR_COUNTS] = collisions.hourly(state, payload['boot_id'], payload['engines'],
                                             payload['timestamp'])
    return payload


def read_heartbeats(paths):
    """Stream JSONL, tolerating a missing host log or a partially written line."""
    for path in paths or [None]:
        try:
            with path.open(errors='replace') if path else nullcontext(sys.stdin) as lines:
                for line in lines:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
        except FileNotFoundError:
            continue


def pair_counts(beat):
    """Keep malformed or missing pair telemetry distinct from measured zeros."""
    counts = beat.get(PAIR_COUNTS)
    if not isinstance(counts, dict):
        return None
    for pair, count in counts.items():
        names = pair.split(':')
        if len(names) != 2 or not names[0] or names[0] >= names[1]:
            return None
        if type(count) is not int or count < 0:
            return None
    return counts


def lab_macs():
    return json.loads((Path(__file__).resolve().parents[1] / 'data/lab-macs.json').read_text())


def collect(args, request):
    """Stream this sampler over SSH; keep the authoritative lease on the collector."""
    name, alias = args.collect
    expected = lab_macs().get(name)
    if expected is None:
        raise SystemExit(f'unknown lab Mac: {name}')
    # Only the validated numeric interval and fixed flags enter the remote command.
    cmd = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
           '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=2',
           '--', alias, 'python3', '-', '--interval', str(args.interval)]
    if args.once:
        cmd.append('--once')
    # SSH keepalives only test sshd. Bound the wait for a *complete* line
    # even if the sampler stalls halfway through writing one.
    idle_s = 2 * args.interval + 30
    collisions = CollisionWindow()

    def stalled(signum, frame):
        raise SystemExit(f'heartbeat stream stalled for {name}')

    with open(__file__, 'rb') as source, subprocess.Popen(
            cmd, stdin=source, stdout=subprocess.PIPE, text=True) as ssh:
        previous = signal.signal(signal.SIGALRM, stalled)
        try:
            received = False
            signal.alarm(idle_s)
            for line in ssh.stdout:
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    raise SystemExit(f'invalid heartbeat from {name}') from None
                if (not isinstance(payload, dict) or payload.get('event') != 'boot_lease_heartbeat'
                        or not isinstance(payload.get('boot_id'), str)
                        or not isinstance(payload.get('engines'), dict)
                        or type(payload.get('timestamp')) not in (int, float)
                        or any(payload.get(key) != expected[key] for key in ('board', 'soc'))):
                    raise SystemExit(f'expected a heartbeat from {name}')
                payload['host'] = args.host
                emit(attach_lease(payload, args.lease_file, request, time.time(), collisions))
                received = True
                signal.alarm(idle_s)
            if ssh.wait() != 0 or not received:
                raise SystemExit(f'heartbeat stream failed for {name}')
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
            if ssh.poll() is None:
                ssh.terminate()


def g05_feed(heartbeats, now=None):
    """Use each board's newest hourly measurement, never average overlapping windows."""
    registry = lab_macs()
    by_board = {mac['board']: mac['soc'] for mac in registry.values()}
    latest = {}
    for beat in heartbeats:
        if (not isinstance(beat, dict) or beat.get('event') != 'boot_lease_heartbeat'
                or beat.get('lease_accepted') is False or beat.get('window_s') != WINDOW_S):
            continue
        board = beat.get('board')
        if not isinstance(board, str) or board not in by_board or beat.get('soc') != by_board[board]:
            continue
        # A piped producer may start writing after this reader starts.
        timestamp = beat.get('timestamp')
        end = time.time() if now is None else now
        if type(timestamp) not in (int, float) or not end - WINDOW_S < timestamp <= end:
            continue
        if board in latest and timestamp <= latest[board][0]:
            continue
        engines = beat.get('engines')
        if not isinstance(engines, dict):
            continue
        # hourly() already charges unobserved seconds as zero. Never scale
        # the percentage up by coverage or give credit for holding a lease.
        pcts = (engine.get('real_work_busy_pct') for engine in engines.values() if isinstance(engine, dict))
        valid = (pct for pct in pcts if type(pct) in (int, float) and 0 <= pct <= 100)
        # An explicit empty counter set earns zero; a corrupt reading
        # must not supersede the last usable measurement.
        pct = max(valid, default=None if engines else 0.0)
        if pct is not None:
            latest[board] = (timestamp, pct / 100, pair_counts(beat))

    now = time.time() if now is None else now
    devices = {}
    for name, mac in registry.items():
        timestamp, ratio, counts = latest.get(mac['board'], (None, None, None))
        if timestamp is not None and timestamp <= now - WINDOW_S:
            timestamp = ratio = counts = None
        devices[name] = {'soc': mac['soc'], 'board': mac['board'],
                         'heartbeat_timestamp': timestamp, 'real_work_busy_ratio': ratio,
                         PAIR_COUNTS: counts}
    return {'goal': 'G05', 'event': 'hourly_real_work_busy_ratio', 'timestamp': now,
            'window_s': WINDOW_S, 'devices': devices}


def emit(payload):
    print(json.dumps(payload), flush=True)
    if payload.get('lease_accepted') is False:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--collect', nargs=2, metavar=('DEVICE', 'SSH_ALIAS'),
                      help='sample a registered Mac over SSH and read lease state locally')
    mode.add_argument('--g05-feed', nargs='*', type=Path, metavar='JSONL',
                      help='report all lab Macs from heartbeat logs or stdin, without sampling')
    parser.add_argument('--as-of', type=float, help='Unix timestamp for replaying --g05-feed (default: now)')
    parser.add_argument('--lease-file', type=Path, help='host-lease JSON state (read only)')
    parser.add_argument('--host', default=os.getenv('BOOT_LEASE_HOST') or DEFAULT_HOST,
                        help=f'host label without a lease file (default: BOOT_LEASE_HOST or {DEFAULT_HOST})')
    parser.add_argument('--lane', help='requesting lease lane')
    parser.add_argument('--acquired-at', type=float, help='acquired_at from the requesting lease')
    parser.add_argument('--interval', type=int, default=15, help='seconds between samples')
    parser.add_argument('--once', action='store_true', help='exit after one measured interval')
    parser.add_argument('--root', type=Path, default=Path('/'),
                        help='system root for /proc and /sys reads (integration tests)')
    args = parser.parse_args()
    if args.g05_feed is not None:
        if args.lease_file is not None or args.lane is not None or args.acquired_at is not None:
            parser.error('--g05-feed reads heartbeat logs, not lease requests')
        if args.as_of is not None and not math.isfinite(args.as_of):
            parser.error('--as-of must be finite')
        print(json.dumps(g05_feed(read_heartbeats(args.g05_feed), args.as_of), allow_nan=False))
        return
    if args.as_of is not None:
        parser.error('--as-of requires --g05-feed')
    if not 0 < args.interval < MAX_GAP_S:
        parser.error(f'--interval must be between 1 and {MAX_GAP_S - 1} seconds')
    request = None
    if args.lane is not None or args.acquired_at is not None:
        if args.lease_file is None or not (args.lane or '').strip() or args.acquired_at is None:
            parser.error('--lane, --acquired-at and --lease-file are required together for a request')
        request = LeaseRequest(args.lane, args.acquired_at)
    if args.collect is not None:
        if args.root != Path('/'):
            parser.error('--root is for local sampling only')
        return collect(args, request)
    boot_id = (args.root / 'proc/sys/kernel/random/boot_id').read_text().strip()
    device = device_identity(args.root)
    collisions = CollisionWindow()
    samples = deque(recorded_ane(boot_id, time.clock_gettime(time.CLOCK_BOOTTIME)))
    samples.append((time.clock_gettime(time.CLOCK_BOOTTIME), counters(args.root / 'sys/class')))
    while True:
        time.sleep(args.interval)
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        samples.append((now, counters(args.root / 'sys/class')))
        # Retain the left endpoint of the interval crossing the cutoff.
        while samples[1][0] <= now - WINDOW_S:
            samples.popleft()
        payload = heartbeat(samples, boot_id, args.lease_file, request=request, device=device,
                            host=args.host, collisions=collisions)
        emit(payload)
        if args.once:
            return


if __name__ == '__main__':
    main()
