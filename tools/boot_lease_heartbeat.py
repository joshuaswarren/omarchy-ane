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

For a Mac restricted to literal reads, use --collect '14-inch M2 Max'
laptop-c --transport probe --lease-file /path/to/host-c.json. This polls
procfs and sysfs over SSH; the collector timestamps each bounded read and
uses the Mac's uptime for counter deltas. A timed-out or unreachable probe
drops that sample and keeps the observed hour; three in a row end the
observer for systemd to restart. See tools/systemd/omarchy-ane-heartbeat@.service
for the per-host collector configuration.

On the collector, run once per hour:
    python3 tools/boot_lease_heartbeat.py --g05-feed logs/*.jsonl
This prints one G05 dashboard snapshot from heartbeat logs (stdin if no
files). Each Mac's real_work_busy_percent is the busiest observed engine's
percentage in its latest hourly heartbeat. real_work_busy_pct remains an
alias for existing readers. real_work_busy_ratio is that percentage divided
by 100, not a sum of possibly concurrent work. All three are null without a
measurement in the hour and 0.0 for measured idle.
Use the pair counts from that same snapshot, never the sum of successive
heartbeats. Missing or pre-detector snapshots have null pair counts.
multi_lane_collisions totals the detected cross-lane overlaps across
those snapshots. A zero means none detected, not full fleet coverage.
For each zero, append the same JSON line as a receipt to
$XDG_STATE_HOME/omarchy-ane-g05/zero-collisions.jsonl (default state
directory: ~/.local/state). Set XDG_STATE_HOME separately for replays.

Reachability is independent of utilization: a matching heartbeat, even
without engine counters, means reachable. For CI, supply both hours:
    python3 tools/boot_lease_heartbeat.py --g05-feed --g05-gate
The gate compares the last two complete UTC hours (or two hours ending
at --as-of). It prints the report, then exits 1 if the same Mac was
unreachable in both, if any Mac's hourly real-work busy percent is
below 90, or if the payload lacks any registered Mac's
real_work_busy_percent field. A retry does not count as another interval.
On the collector, enable tools/systemd/omarchy-ane-g05-ci.service alongside
the hourly timer. It dispatches registered Mac identities, last-seen
timestamps and hourly busy percentages. GitHub can refuse the dispatch when
the token's REST budget is spent, so the unit restarts every eight minutes,
six starts at most in 55 minutes. A seventh start is refused, so a unit that
fails six times stays failed. Use the local feed, not the CI replay, for
per-engine detail and denials.

The collector's own hourly report is gated on useful work separately:
    python3 tools/boot_lease_heartbeat.py --g05-feed --g05-busy-gate
It prints the latest report, then exits 1 unless every registered lab Mac
has a real_work_busy_percent of at least G05_BUSY_MIN_PCT for that hour.
Missing telemetry does not pass. Feed it heartbeat logs (as above) or a
saved hourly G05 report payload; --g05-busy-gate validates the newest
payload, so tools/systemd/omarchy-ane-g05.service gates its own journal
line even without the CI replay inputs.

boot_lane_collisions counts observed denials, not concurrent engines or
routine lease handoffs. Send grant-specific checks (including rejections)
to the same logs as the passive observers. For the systemd reporter use
systemd-cat -t omarchy-ane-heartbeat before the check command.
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
MAX_DROPPED_PROBES = 3
PAIR_COUNTS = 'boot_lane_collisions_by_engine_pair'
G05_BUSY_MIN_PCT = 90.0
AGGREGATE_ENGINE = 'g05-busy'
BUSY_PERCENT = 'real_work_busy_percent'
ENGINE_STATS = (('ane', 'accel', 'accel', 'ane_stats'), ('mlx', 'drm', 'card', 'agx_stats'))


def busy_ns(stats):
    for line in stats.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == 'busy_ns' and fields[1].isdigit():
            return int(fields[1])


def counters(root=Path('/sys/class')):
    """Read the cumulative busy_ns contract for each independent device."""
    result = {}
    for engine, kind, prefix, stats in ENGINE_STATS:
        for path in (root / kind).glob(f'{prefix}[0-9]*/device/{stats}'):
            index = path.parents[1].name[len(prefix):]
            if not index.isdigit():  # exclude DRM connectors
                continue
            try:
                value = busy_ns(path.read_text())
                if value is not None:
                    result[engine + index] = value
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

    def read(name):
        try:
            return (tree / name).read_bytes().decode(errors='replace')
        except OSError:
            return ''

    return parse_identity(read('compatible'), read('model'))


def parse_identity(compatible, model):
    identity = {'soc': None, 'board': None, 'model': model.split('\0')[0].strip() or None}
    for entry in compatible.split('\0'):
        if entry.startswith('apple,t') and entry[len('apple,t'):].isdigit():
            identity['soc'] = entry[len('apple,'):]
        elif entry.startswith('apple,j') and identity['board'] is None:
            identity['board'] = entry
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


def append_sample(samples, now, values):
    samples.append((now, values))
    # Retain the left endpoint of the interval crossing the cutoff.
    while len(samples) > 1 and samples[1][0] <= now - WINDOW_S:
        samples.popleft()


def check_device(name, expected, device):
    if any(device.get(key) != expected[key] for key in ('board', 'soc')):
        raise SystemExit(f'expected a heartbeat from {name}')


def collect_probes(args, request, cmd, expected):
    """Poll literal paths only. No remote interpreter, wildcards or shell scripts."""
    name, _ = args.collect
    # The lab Macs use accel0/1 and DRM card numbers up to 3. Missing
    # devices are normal (notably an unbound ANE on a GPU-only boot).
    paths = {f'/sys/class/{kind}/{prefix}{i}/device/{stats}': f'{engine}{i}'
             for engine, kind, prefix, stats in ENGINE_STATS for i in range(4)}
    cmd = [*cmd, 'head', '-v', '-n', '100', '/proc/sys/kernel/random/boot_id',
           '/proc/device-tree/compatible', '/proc/device-tree/model', '/proc/uptime', *paths]
    samples = deque()
    collisions = CollisionWindow()
    previous_boot = None
    dropped = 0
    while True:
        try:
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=20, check=False)
        except subprocess.TimeoutExpired:
            result, problem = None, f'heartbeat probe timed out for {name}'
        else:
            # head returns 1 for absent files but still labels each file it read.
            problem = (f'heartbeat probe failed for {name}: {result.stderr.strip()}'
                       if result.returncode not in (0, 1) else '')
        if problem:
            # A stalled or broken SSH link (exit 255) is not a reading from the Mac:
            # drop that sample and keep the observed hour. Three in a row still end
            # the observer, so systemd restarts one that cannot reach the Mac.
            if result is not None and result.returncode != 255:
                raise SystemExit(problem) from None
            dropped += 1
            if dropped == MAX_DROPPED_PROBES:
                raise SystemExit(problem) from None
            print(f'{problem}; sample dropped, retrying in {args.interval} s',
                  file=sys.stderr, flush=True)
            time.sleep(args.interval)
            continue
        dropped = 0
        files = {}
        for block in result.stdout.split('==> ')[1:]:
            path, _, data = block.partition(' <==\n')
            files[path] = data
        device = parse_identity(files.get('/proc/device-tree/compatible', ''),
                                files.get('/proc/device-tree/model', ''))
        check_device(name, expected, device)
        boot = files.get('/proc/sys/kernel/random/boot_id', '').strip()
        try:
            uptime = float(files.get('/proc/uptime', '').partition(' ')[0])
        except ValueError:
            raise SystemExit(f'invalid uptime for {name}') from None
        values = {engine: value for path, engine in paths.items()
                  if (value := busy_ns(files.get(path, ''))) is not None}
        if not boot or not math.isfinite(uptime) or uptime < 0 or not values:
            raise SystemExit(f'incomplete heartbeat probe for {name}')
        if boot != previous_boot:
            samples.clear()
            previous_boot = boot
        append_sample(samples, uptime, values)
        if len(samples) > 1:
            emit(heartbeat(samples, boot, args.lease_file, request=request, device=device,
                           host=args.host, collisions=collisions))
            if args.once:
                return
        time.sleep(args.interval)


def collect(args, request):
    """Sample over SSH; keep the authoritative lease on the collector."""
    name, alias = args.collect
    expected = lab_macs().get(name)
    if expected is None:
        raise SystemExit(f'unknown lab Mac: {name}')
    # Remote commands contain only fixed arguments and the validated interval.
    cmd = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
           '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=2',
           '--', alias]
    if args.transport == 'probe':
        return collect_probes(args, request, cmd, expected)
    cmd.extend(['python3', '-', '--interval', str(args.interval)])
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
                        or type(payload.get('timestamp')) not in (int, float)):
                    raise SystemExit(f'expected a heartbeat from {name}')
                check_device(name, expected, payload)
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
    seen = {}
    denials = {board: [] for board in by_board}
    for beat in heartbeats:
        if not isinstance(beat, dict) or beat.get('window_s') != WINDOW_S:
            continue
        board = beat.get('board')
        if not isinstance(board, str) or board not in by_board or beat.get('soc') != by_board[board]:
            continue
        # A piped producer may start writing after this reader starts.
        timestamp = beat.get('timestamp')
        end = time.time() if now is None else now
        if type(timestamp) not in (int, float) or not end - WINDOW_S < timestamp <= end:
            continue
        # Count every denied grant, even if a newer measurement arrived
        # first. A denial is never itself evidence of utilization.
        if beat.get('event') == 'boot_lease_rejected':
            count = beat.get('boot_lane_collisions')
            if beat.get('lease_accepted') is False and type(count) is int and count == 1:
                denials[board].append(timestamp)
            continue
        if beat.get('event') != 'boot_lease_heartbeat' or beat.get('lease_accepted') is False:
            continue
        if board in latest and timestamp <= latest[board][0]:
            continue
        engines = beat.get('engines')
        if not isinstance(engines, dict):
            continue
        # A counter reset or missing driver does not make a Mac unreachable.
        seen[board] = max(timestamp, seen.get(board, timestamp))
        # hourly() already charges unobserved seconds as zero. Never scale
        # the percentage up by coverage or give credit for holding a lease.
        # No counters (or a reset without a closed interval) is not idle.
        pcts = (engine.get('real_work_busy_pct') for engine in engines.values()
                if isinstance(engine, dict) and type(engine.get('observed_s')) in (int, float)
                and 0 < engine['observed_s'] < math.inf)
        valid = (pct for pct in pcts if type(pct) in (int, float) and 0 <= pct <= 100)
        pct = max(valid, default=None)
        if pct is not None:
            latest[board] = (timestamp, pct, pair_counts(beat))

    now = time.time() if now is None else now
    devices = {}
    for name, mac in registry.items():
        timestamp, pct, counts = latest.get(mac['board'], (None, None, None))
        if timestamp is not None and timestamp <= now - WINDOW_S:
            timestamp = pct = counts = None
        collisions = sum(now - WINDOW_S < t <= now for t in denials[mac['board']])
        reachable = seen.get(mac['board'], -math.inf) > now - WINDOW_S
        devices[name] = {'soc': mac['soc'], 'board': mac['board'],
                         'reachability': 'reachable' if reachable else 'unreachable',
                         'last_seen_timestamp': seen[mac['board']] if reachable else None,
                         'heartbeat_timestamp': timestamp,
                         BUSY_PERCENT: pct, 'real_work_busy_pct': pct,
                         'real_work_busy_ratio': pct / 100 if pct is not None else None,
                         'boot_lane_collisions': collisions, PAIR_COUNTS: counts}
    return {'goal': 'G05', 'event': 'hourly_real_work_busy_ratio', 'timestamp': now,
            'window_s': WINDOW_S, 'devices': devices,
            'multi_lane_collisions': sum(sum(row[PAIR_COUNTS].values()) for row in devices.values()
                                         if row[PAIR_COUNTS] is not None),
            'boot_lane_collisions': sum(row['boot_lane_collisions'] for row in devices.values())}


def g05_hours(heartbeats, now=None):
    """Replay adjacent hours from one collector snapshot, not CI run history."""
    if now is None:
        now = int(time.time()) // WINDOW_S * WINDOW_S
    beats = list(heartbeats)
    return g05_feed(beats, now - WINDOW_S), g05_feed(beats, now)


def g05_ci_input(heartbeats, now=None):
    """Send at most eight observations; never private journal lines, raw
    counters or engine names, only the busiest-engine busy percentage."""
    hours = g05_hours(heartbeats, now)
    rows = []
    for hour in hours:
        for device in hour['devices'].values():
            if device['last_seen_timestamp'] is None:
                continue
            engines = {}
            if device[BUSY_PERCENT] is not None:
                engines[AGGREGATE_ENGINE] = {'real_work_busy_pct': device[BUSY_PERCENT],
                                             'observed_s': WINDOW_S}
            rows.append(json.dumps({'event': 'boot_lease_heartbeat', 'window_s': WINDOW_S,
                                    'board': device['board'], 'soc': device['soc'],
                                    'timestamp': device['last_seen_timestamp'], 'engines': engines}))
    return {'as_of': str(hours[-1]['timestamp']), 'heartbeats': '\n'.join(rows)}


def g05_gate(heartbeats, now=None):
    previous, report = g05_hours(heartbeats, now)
    missing = []
    unreachable = []
    busy = []
    for name, device in report['devices'].items():
        device['previous_reachability'] = previous['devices'][name]['reachability']
        # A row without the field is a payload regression, not a Mac with
        # no measurement: the busy rule must not silently skip it.
        if BUSY_PERCENT not in device:
            missing.append(name)
        if device['previous_reachability'] == device['reachability'] == 'unreachable':
            unreachable.append(name)
        pct = device.get(BUSY_PERCENT)
        if pct is not None and pct < G05_BUSY_MIN_PCT:
            busy.append(name)
    print(json.dumps(report, allow_nan=False), flush=True)
    if missing:
        print('G05: hourly report lacks ' + BUSY_PERCENT + ' for: ' + ', '.join(missing),
              file=sys.stderr)
    if unreachable:
        print('G05: unreachable for two consecutive hours: ' + ', '.join(unreachable), file=sys.stderr)
    if busy:
        print(f'G05: real-work busy below {G05_BUSY_MIN_PCT:g}%: ' + ', '.join(busy), file=sys.stderr)
    if missing or unreachable or busy:
        raise SystemExit(1)


def g05_report_payload(line):
    """True when a JSON line is a saved hourly G05 report, not a heartbeat."""
    return (isinstance(line, dict) and line.get('goal') == 'G05'
            and line.get('event') == 'hourly_real_work_busy_ratio'
            and isinstance(line.get('devices'), dict))


def g05_busy_failures(report):
    """Name every registered Mac whose latest busy percentage is under the gate."""
    devices = report.get('devices') if isinstance(report, dict) else None
    failures = []
    for name in lab_macs():
        device = devices.get(name) if isinstance(devices, dict) else None
        pct = device.get('real_work_busy_percent') if isinstance(device, dict) else None
        if type(pct) not in (int, float) or (isinstance(pct, float) and not math.isfinite(pct)):
            failures.append(f'{name}=missing')
        elif not 0 <= pct <= 100:
            failures.append(f'{name}=invalid')
        elif pct < G05_BUSY_MIN_PCT:
            # No fixed precision: 89.9999999 must not print as "90%".
            failures.append(f'{name}={pct}%')
    return failures


def g05_json_safe(value):
    """Replace non-finite floats with null so a bad report still prints."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: g05_json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [g05_json_safe(item) for item in value]
    return value


def check_g05_busy_report(report):
    failures = g05_busy_failures(report)
    try:
        print(json.dumps(report, allow_nan=False), flush=True)
    except (TypeError, ValueError):
        print(json.dumps(g05_json_safe(report), allow_nan=False, default=str), flush=True)
    if failures:
        print(f'G05: real-work busy requirement (>={G05_BUSY_MIN_PCT:g}%) unmet: '
              + ', '.join(failures), file=sys.stderr)
        raise SystemExit(1)


def g05_busy_gate(heartbeats, now=None):
    """Print the latest hourly report and require the busy minimum on every Mac."""
    check_g05_busy_report(g05_feed(heartbeats, now))


def emit_g05_feed(report):
    line = json.dumps(report, allow_nan=False)
    print(line)
    if report['multi_lane_collisions'] == 0:
        state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
        receipts = state / 'omarchy-ane-g05' / 'zero-collisions.jsonl'
        receipts.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with receipts.open('a', encoding='utf-8') as log:
            log.write(line + '\n')


def emit(payload):
    print(json.dumps(payload), flush=True)
    if payload.get('lease_accepted') is False:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--collect', nargs=2, metavar=('DEVICE', 'SSH_ALIAS'),
                      help='sample a registered Mac over SSH and read lease state locally')
    parser.add_argument('--transport', choices=('stream', 'probe'),
                        help='SSH collection: stream the sampler (default) or probe literal files')
    mode.add_argument('--g05-feed', nargs='*', type=Path, metavar='JSONL',
                      help='report all lab Macs from heartbeat logs or stdin, without sampling')
    ci = parser.add_mutually_exclusive_group()
    ci.add_argument('--g05-gate', action='store_true',
                    help='fail --g05-feed for a Mac unreachable in both complete hours '
                         f'or busy below {G05_BUSY_MIN_PCT:g} percent')
    ci.add_argument('--g05-busy-gate', action='store_true',
                    help='fail --g05-feed unless every lab Mac is at least '
                         f'{G05_BUSY_MIN_PCT:g}% busy')
    ci.add_argument('--g05-ci-input', action='store_true',
                    help='reduce --g05-feed logs to public reachability and busy workflow inputs')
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
    if args.transport and not args.collect:
        parser.error('--transport requires --collect')
    if args.g05_feed is not None:
        if args.lease_file is not None or args.lane is not None or args.acquired_at is not None:
            parser.error('--g05-feed reads heartbeat logs, not lease requests')
        if args.as_of is not None and not math.isfinite(args.as_of):
            parser.error('--as-of must be finite')
        beats = read_heartbeats(args.g05_feed)
        # CI inputs and replays must not append zero-collision receipts.
        if args.g05_gate:
            return g05_gate(beats, args.as_of)
        if args.g05_busy_gate:
            lines = list(beats)
            reports = [line for line in lines if g05_report_payload(line)]
            if reports:
                def report_order(pair):
                    index, report = pair
                    stamp = report.get('timestamp')
                    numeric = type(stamp) in (int, float) and math.isfinite(stamp)
                    return (numeric, stamp if numeric else 0, index)

                return check_g05_busy_report(max(enumerate(reports), key=report_order)[1])
            return g05_busy_gate(lines, args.as_of)
        if args.g05_ci_input:
            print(json.dumps(g05_ci_input(beats, args.as_of), allow_nan=False))
            return
        emit_g05_feed(g05_feed(beats, args.as_of))
        return
    if args.g05_gate or args.g05_busy_gate or args.g05_ci_input:
        parser.error('--g05-gate, --g05-busy-gate and --g05-ci-input require --g05-feed')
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
        append_sample(samples, now, counters(args.root / 'sys/class'))
        payload = heartbeat(samples, boot_id, args.lease_file, request=request, device=device,
                            host=args.host, collisions=collisions)
        emit(payload)
        if args.once:
            return


if __name__ == '__main__':
    main()
