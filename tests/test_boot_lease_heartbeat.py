"""Boot lease telemetry from mocked driver counters, with no device access."""

import importlib.util
import json
import sys
from collections import deque
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'boot_lease_heartbeat.py'
REGISTRY = Path(__file__).resolve().parents[1] / 'data' / 'lab-macs.json'
spec = importlib.util.spec_from_file_location('boot_lease_heartbeat', SCRIPT)
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)

NS = 1_000_000_000

# Synthetic lease labels, keyed by device-tree board rather than a hostname.
LEASE_HOSTS = {
    'apple,j293': 'host-a',
    'apple,j316c': 'host-b',
    'apple,j414c': 'host-c',
    'apple,j873g': 'host-d',
}


@pytest.fixture(autouse=True)
def receipt_log(tmp_path, monkeypatch):
    # No replay, even through the real CLI, may append to live receipts.
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    return tmp_path / 'state/omarchy-ane-g05/zero-collisions.jsonl'


def lab_registry():
    return json.loads(REGISTRY.read_text())


def _lab_devices(registry):
    by_board = {row['board']: (name, row['soc'], row['board'], row['model'])
                for name, row in registry.items()}
    missing = set(by_board) - set(LEASE_HOSTS)
    extra = set(LEASE_HOSTS) - set(by_board)
    if missing or extra:
        raise AssertionError(
            'LEASE_HOSTS boards must equal the lab Mac registry: '
            f'missing {sorted(missing)}, extra {sorted(extra)}')
    return [(host, *by_board[board]) for board, host in LEASE_HOSTS.items()]


LAB_DEVICES = _lab_devices(lab_registry())


def fixture_root(tmp_path, board=None, soc=None, model=None):
    """A minimal booted-machine root: boot_id plus, optionally, the device tree."""
    root = tmp_path / 'root'
    boot = root / 'proc/sys/kernel/random'
    boot.mkdir(parents=True)
    (boot / 'boot_id').write_text('boot-id')
    if board is not None:
        tree = root / 'proc/device-tree'
        tree.mkdir(parents=True)
        (tree / 'compatible').write_bytes(
            f'{board}\0apple,{soc}\0apple,arm-platform\0'.encode())
        (tree / 'model').write_bytes(model.encode() + b'\0')
    return root


def run_clock(times, wall):
    return Mock(clock_gettime=Mock(side_effect=times), time=Mock(return_value=wall), sleep=lambda s: None)


def test_heartbeat_weights_only_the_preceding_hour_per_engine(tmp_path):
    # At t=3720 the cutoff is 120, halfway through a busy interval. The
    # earlier 240 busy seconds are entirely outside the window.
    samples = deque()
    for t in [*range(-240, 3601, 240), 3720]:
        busy = min(t + 240, 480) + max(0, t - 3600) // 2
        samples.append((t, {'ane0': busy * NS, 'ane1': 42, 'mlx3': (t + 240) * NS // 4}))
    state = tmp_path / 'host.json'
    state.write_text(json.dumps({'host': 'board', 'lease': {'until': 0}}))
    payload = hb.heartbeat(samples, 'boot', state)
    assert payload['host'] == 'board'
    assert payload['lease_active'] is False
    assert payload['window_s'] == 3600
    assert payload['engines'] == {
        'ane0': {'real_work_busy_pct': 5.0, 'observed_s': 3600},  # (120 + 60) / 3600
        'ane1': {'real_work_busy_pct': 0.0, 'observed_s': 3600},
        'mlx3': {'real_work_busy_pct': 25.0, 'observed_s': 3600},
    }
    for engine in payload['engines'].values():
        assert isinstance(engine['real_work_busy_pct'], float)
    assert payload['boot_lane_collisions_by_engine_pair'] == {
        'ane0:ane1': 0, 'ane0:mlx3': 0, 'ane1:mlx3': 0,
    }


@pytest.mark.parametrize('host,name,soc,board,model', LAB_DEVICES, ids=[d[1] for d in LAB_DEVICES])
def test_planted_overlap_in_lab_heartbeat(tmp_path, monkeypatch, capsys, receipt_log,
                                         host, name, soc, board, model):
    root = fixture_root(tmp_path, board=board, soc=soc, model=model)
    state = tmp_path / f'{host}.json'
    owner = {'lane': 'gpu', 'engine': 'mlx3', 'acquired_at': 100, 'until': 200}
    overlap = {'lane': 'neural', 'engine': 'ane0', 'acquired_at': 120, 'until': 140}
    snapshot = json.dumps({'host': host, 'lease': owner, 'leases': [owner, overlap]})
    state.write_text(snapshot)
    monkeypatch.setattr('sys.argv', ['heartbeat', '--root', str(root), '--lease-file', str(state),
                                     '--lane', 'gpu', '--acquired-at', '100', '--once'])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', lambda *args: {'mlx3': 0, 'ane1': 0, 'ane0': 0})
    monkeypatch.setattr(hb, 'time', run_clock([0, 0, 15], 150))
    hb.main()
    payload = json.loads(capsys.readouterr().out)
    # The overlap ended before this beat. The duplicate owner in the
    # history isn't a second grant, nor was the owner's request rejected.
    assert payload['boot_lane_collisions_by_engine_pair'] == {
        'ane0:ane1': 0, 'ane0:mlx3': 1, 'ane1:mlx3': 0,
    }
    assert payload['lease_accepted'] is True
    assert payload['boot_lane_collisions'] == 0
    assert state.read_text() == snapshot

    # The collector should use this snapshot, not sum overlapping hours.
    prior = dict(payload, timestamp=145)
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--as-of', '150'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, [payload, prior]))))
    hb.main()
    feed = json.loads(capsys.readouterr().out)
    assert feed['multi_lane_collisions'] == 1
    assert not receipt_log.exists()
    devices = feed['devices']
    assert devices[name]['boot_lane_collisions_by_engine_pair'] == {
        'ane0:ane1': 0, 'ane0:mlx3': 1, 'ane1:mlx3': 0,
    }
    assert all(row['boot_lane_collisions_by_engine_pair'] is None
               for other, row in devices.items() if other != name)


def test_hourly_collisions_count_only_cross_lane_overlap_in_this_boot():
    # At 4000 the cutoff is 400. The first overlap straddles that cutoff.
    owner = {'lane': 'a', 'engine': 'ane0', 'acquired_at': 200, 'until': 900}
    other = {'lane': 'b', 'engine': 'mlx0', 'acquired_at': 300, 'until': 401}
    state = {'host': 'board', 'lease': owner, 'leases': [
        other, {**other, 'acquired_at': 500, 'until': 600},
        {**other, 'acquired_at': 250, 'until': 400},  # aged out
        {**other, 'acquired_at': 900, 'until': 950},  # touching handoff
        {**other, 'lane': 'a'},                       # same lane
        {**other, 'lane': 'c', 'host': 'elsewhere'},
        {**other, 'lane': 'd', 'boot_id': 'previous'},
        {**other, 'lane': 'e', 'acquired_at': 700, 'until': 700},
    ]}
    assert hb.CollisionWindow().hourly(state, 'boot', {}, 4000) == {'ane0:mlx0': 2}


def test_live_grants_are_counted_once_then_age_out():
    window = hb.CollisionWindow()
    engines = {'ane0': 0, 'mlx0': 0}
    owner = {'lane': 'ane0', 'acquired_at': 100, 'until': 500}
    other = {'lane': 'mlx0', 'acquired_at': 110, 'until': 500}
    state = {'host': 'board', 'lease': owner, 'leases': [other]}
    assert window.hourly(state, 'boot', engines, 105) == {'ane0:mlx0': 0}
    assert window.hourly(state, 'boot', engines, 120) == {'ane0:mlx0': 1}
    assert window.hourly(state, 'boot', engines, 130) == {'ane0:mlx0': 1}
    # Both disappeared after the last observation. A new grant after
    # that is not a second collision despite the original expiry at 500.
    state = {'host': 'board', 'lease': {**owner, 'acquired_at': 135}}
    assert window.hourly(state, 'boot', engines, 150) == {'ane0:mlx0': 1}
    assert window.hourly(state, 'boot', engines, 130 + hb.WINDOW_S) == {'ane0:mlx0': 0}


@pytest.mark.parametrize('contender', [hb.LeaseRequest('boot', 100.5),
                                      hb.LeaseRequest('other', 100.25)])
def test_second_lease_on_one_boot_lane_is_rejected_and_counted(tmp_path, monkeypatch, contender):
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=110)))
    state = tmp_path / 'host.json'
    owner = hb.LeaseRequest('boot', 100.25)
    snapshot = json.dumps({'host': 'board', 'lease': {**owner._asdict(), 'until': 120}})
    state.write_text(snapshot)

    first, second, repeat = [
        hb.heartbeat([(10, {})], 'boot-id', state, request=request)
        for request in (owner, contender, owner)
    ]
    assert first['lease_accepted'] is repeat['lease_accepted'] is True
    assert first['boot_lane_collisions'] == repeat['boot_lane_collisions'] == 0
    assert second['event'] == 'boot_lease_rejected'
    assert second['lease_accepted'] is False
    assert second['boot_lane_collisions'] == 1
    assert state.read_text() == snapshot


@pytest.mark.parametrize('lease', [None, {'lane': 'boot', 'acquired_at': 100, 'until': 110}])
def test_inactive_lease_is_not_a_collision(tmp_path, monkeypatch, lease):
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=110)))
    state = tmp_path / 'host.json'
    state.write_text(json.dumps({'host': 'board', 'lease': lease}))
    payload = hb.heartbeat([(10, {})], 'boot-id', state, request=hb.LeaseRequest('boot', 100))
    assert payload['lease_active'] is False
    assert payload['lease_accepted'] is False
    assert payload['boot_lane_collisions'] == 0


def test_cli_stops_after_one_collision_on_handoff(tmp_path, monkeypatch, capsys):
    root = fixture_root(tmp_path)
    state = tmp_path / 'host.json'
    monkeypatch.setattr('sys.argv', ['heartbeat', '--root', str(root),
                                     '--lease-file', str(state),
                                     '--lane', 'boot', '--acquired-at', '100'])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', lambda *args: {})

    grants = iter([100, 120])
    walls = iter([115, 130])

    def tick(seconds):
        lease = {'lane': 'boot', 'acquired_at': next(grants), 'until': 200}
        state.write_text(json.dumps({'host': 'board', 'lease': lease}))

    clock = Mock(clock_gettime=Mock(side_effect=[0, 0, 15, 30]), sleep=tick)
    clock.time = lambda: next(walls)
    monkeypatch.setattr(hb, 'time', clock)
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row['event'] for row in rows] == ['boot_lease_heartbeat', 'boot_lease_rejected']
    assert [row['boot_lane_collisions'] for row in rows] == [0, 1]


def test_reset_missing_sample_and_long_gap_do_not_earn_time():
    samples = [(0, {'ane0': 99}), (10, {'ane0': 1}), (20, {}),
               (30, {'ane0': 30 * NS}), (330, {'ane0': 330 * NS}),
               (366, {'ane0': 400 * NS})]  # clamp to 36 s, not 70 s
    assert hb.hourly(samples)['ane0'] == {'real_work_busy_pct': 1.0, 'observed_s': 36}
    assert hb.hourly(samples[:1])['ane0'] == {'real_work_busy_pct': 0.0, 'observed_s': 0}


def test_read_multiple_driver_counters(tmp_path):
    for device, value in [('accel/accel0/device/ane_stats', '123'),
                          ('accel/accel1/device/ane_stats', '456'),
                          ('accel/accel2/device/ane_stats', 'unknown'),
                          ('drm/card3/device/agx_stats', '789')]:
        path = tmp_path / device
        path.parent.mkdir(parents=True)
        path.write_text(f'jobs 11\nbusy_ns {value}\n')
    assert hb.counters(tmp_path) == {'ane0': 123, 'ane1': 456, 'mlx3': 789}


def test_recorder_is_boot_scoped_and_ignores_locks_and_duplicates(tmp_path):
    path = tmp_path / 'util.tsv'
    path.write_text('0\toldboot0\tk\t1\t0\t0\t0\t0\t123\t5\t-\n'
                    '1\t12345678\tk\t10\t1\t1\t1\t1\tbusy_ns\t456\t-\n'
                    '2\t12345678\tk\t10\t1\t1\t1\t1\t123\t5\t-\n'
                    '3\t12345678\tk\t25\t1\t1\t1\t1\t456\t6\t-\n')
    samples = list(hb.recorded_ane('12345678-abcd', 30, path))
    assert samples == [(10, {'ane0': 456}), (25, {'ane0': 456})]
    assert hb.hourly(samples)['ane0']['real_work_busy_pct'] == 0.0


@pytest.mark.parametrize('env_host, cli_host, lease_host, expected', [
    (None, None, None, 'host-unknown'),
    ('host-a', None, None, 'host-a'),
    ('host-a', 'host-b', None, 'host-b'),
    ('host-a', 'host-b', 'host-c', 'host-c'),
])
def test_once_logs_measured_interval(tmp_path, monkeypatch, capsys,
                                     env_host, cli_host, lease_host, expected):
    root = fixture_root(tmp_path)
    args = ['heartbeat', '--once', '--root', str(root)]
    if env_host is None:
        monkeypatch.delenv('BOOT_LEASE_HOST', raising=False)
    else:
        monkeypatch.setenv('BOOT_LEASE_HOST', env_host)
    if cli_host is not None:
        args.extend(['--host', cli_host])
    if lease_host is not None:
        state = tmp_path / 'lease.json'
        state.write_text(json.dumps({'host': lease_host, 'lease': None}))
        args.extend(['--lease-file', str(state)])
    monkeypatch.setattr('sys.argv', args)
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', Mock(side_effect=[{'mlx0': 0}, {'mlx0': 9 * NS}]))
    monkeypatch.setattr(hb, 'time', Mock(clock_gettime=Mock(side_effect=[100, 100, 115]),
                                         time=Mock(return_value=12345), sleep=lambda s: None))
    hb.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload['event'] == 'boot_lease_heartbeat'
    assert payload['engines']['mlx0']['real_work_busy_pct'] == pytest.approx(0.25)
    assert payload['host'] == expected


@pytest.mark.parametrize('host,name,soc,board,model', LAB_DEVICES, ids=[d[1] for d in LAB_DEVICES])
def test_collect_sampler_to_hourly_feed(tmp_path, monkeypatch, capsys, host, name, soc, board, model):
    """Run the actual streamed script and both CLIs; only replace the SSH hop."""
    mac = lab_registry()[name]
    root = fixture_root(tmp_path, mac['board'], mac['soc'], mac['model'])
    for index in (0, 1):
        stats = root / f'sys/class/accel/accel{index}/device/ane_stats'
        stats.parent.mkdir(parents=True)
        stats.write_text('busy_ns 1500000\njobs 4\nbroken 0\n')
    lease = tmp_path / 'lease.json'
    state = json.dumps({'host': host, 'lease': None})
    lease.write_text(state)
    popen = hb.subprocess.Popen

    def local_transport(cmd, **kwargs):
        assert cmd[0] == 'ssh'
        assert cmd[cmd.index('--') + 1:] == ['alias', 'python3', '-', '--interval', '1', '--once']
        return popen([sys.executable, *cmd[cmd.index('python3') + 1:], '--root', str(root)], **kwargs)

    monkeypatch.setattr(hb.subprocess, 'Popen', local_transport)
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias', '--once',
                                     '--interval', '1', '--lease-file', str(lease)])
    hb.main()
    line = capsys.readouterr().out
    beat = json.loads(line)
    assert beat['event'] == 'boot_lease_heartbeat'
    assert (beat['soc'], beat['board'], beat['model']) == (soc, board, model)
    assert beat['boot_id'] == 'boot-id'
    assert beat['host'] == host and beat['lease_active'] is False
    assert lease.read_text() == state
    assert set(beat['engines']) == {'ane0', 'ane1'}
    assert all(e['observed_s'] > 0 for e in beat['engines'].values())

    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed'])
    monkeypatch.setattr('sys.stdin', StringIO(line))
    hb.main()
    row = json.loads(capsys.readouterr().out)['devices'][name]
    assert row['heartbeat_timestamp'] == beat['timestamp']
    assert row['real_work_busy_percent'] == 0.0
    assert row['real_work_busy_ratio'] == 0.0


def test_max_probe_reads_literal_files_and_starts_over_after_boot(tmp_path, monkeypatch, capsys):
    name = '14-inch M2 Max'
    mac = lab_registry()[name]
    root = fixture_root(tmp_path, mac['board'], mac['soc'], mac['model'])
    stats = root / 'sys/class/drm/card0/device/agx_stats'
    stats.parent.mkdir(parents=True)
    state = tmp_path / 'host-c.json'
    state.write_text(json.dumps({'host': 'host-c', 'lease': None}))
    samples = iter([('old', 1, 0), ('new', 2, 1), ('new', 62, 37)])
    run = hb.subprocess.run

    def read_files(cmd, **kwargs):
        assert cmd[cmd.index('--') + 1:][:5] == ['alias', 'head', '-v', '-n', '100']
        assert kwargs['stdin'] == hb.subprocess.DEVNULL and kwargs['timeout'] > 0
        boot, uptime, busy = next(samples)
        (root / 'proc/sys/kernel/random/boot_id').write_text(boot + '\n')
        (root / 'proc/uptime').write_text(f'{uptime}.00 10.00\n')
        stats.write_text(f'jobs 4\nbusy_ns {busy * NS}\n')
        # Real head output includes NUL-delimited fields, missing files,
        # and a nonzero status for the absent ANE.
        files = cmd[cmd.index('100') + 1:]
        result = run(['head', '-v', '-n', '100', *[str(root) + p for p in files]], **kwargs)
        result.stdout = result.stdout.replace(str(root), '')
        return result

    monkeypatch.setattr(hb.subprocess, 'run', read_files)
    monkeypatch.setattr(hb, 'time', run_clock([], 5000))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias', '--transport', 'probe',
                                     '--lease-file', str(state), '--interval', '60', '--once'])
    hb.main()
    beat = json.loads(capsys.readouterr().out)
    assert beat['boot_id'] == 'new' and beat['host'] == 'host-c'
    assert beat['model'] == mac['model'] and beat['lease_active'] is False
    assert beat['engines'] == {'mlx0': {'real_work_busy_pct': 1.0, 'observed_s': 60}}
    assert hb.g05_feed([beat], now=5000)['devices'][name]['real_work_busy_ratio'] == 0.01


def test_probe_keeps_pair_history_until_reboot(tmp_path, monkeypatch, capsys):
    lease = tmp_path / 'host-c.json'
    grants = [{'lane': 'a', 'engine': 'ane0', 'acquired_at': 100, 'until': 200},
              {'lane': 'b', 'engine': 'mlx0', 'acquired_at': 110, 'until': 190}]
    samples = iter([('one', 10), ('one', 20), ('one', 30), ('two', 10), ('two', 20)])

    def read_files(cmd, **kwargs):
        boot, uptime = next(samples, (None, None))
        if not boot:
            raise hb.subprocess.TimeoutExpired(cmd, 20)
        active = grants if (boot, uptime) == ('one', 20) else []
        lease.write_text(json.dumps({'host': 'host-c', 'lease': None, 'leases': active}))
        stdout = ('==> /proc/device-tree/compatible <==\napple,j414c\0apple,t6021\0\n'
                  f'==> /proc/sys/kernel/random/boot_id <==\n{boot}\n==> /proc/uptime <==\n{uptime} 0\n'
                  '==> /sys/class/drm/card0/device/agx_stats <==\nbusy_ns 0\n')
        return hb.subprocess.CompletedProcess(cmd, 1, stdout=stdout)

    monkeypatch.setattr(hb.subprocess, 'run', read_files)
    monkeypatch.setattr(hb, 'time', run_clock([], 150))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', '14-inch M2 Max', 'alias',
                                     '--transport', 'probe', '--lease-file', str(lease)])
    with pytest.raises(SystemExit, match='probe timed out'):
        hb.main()
    rows = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert [row['boot_lane_collisions_by_engine_pair'] for row in rows] == [
        {'ane0:mlx0': 1}, {'ane0:mlx0': 1}, {},
    ]


@pytest.mark.parametrize('lost,retry', [(None, 'timed out'), (255, 'probe failed')],
                         ids=['timeout', 'ssh-exit-255'])
def test_probe_drops_an_unreachable_sample_and_keeps_the_observed_hour(
        tmp_path, monkeypatch, capsys, lost, retry):
    name = '14-inch M2 Max'
    mac = lab_registry()[name]
    root = fixture_root(tmp_path, mac['board'], mac['soc'], mac['model'])
    stats = root / 'sys/class/drm/card0/device/agx_stats'
    stats.parent.mkdir(parents=True)
    lease = tmp_path / 'host-c.json'
    lease.write_text(json.dumps({'host': 'host-c', 'lease': None}))
    # (uptime, busy seconds) or a lost probe; the observer gives up on the third loss in a row.
    samples = iter([(0, 0), (60, 30), 'lost', 'lost', (220, 30), 'lost', (280, 60)])
    run = hb.subprocess.run

    def read_files(cmd, **kwargs):
        item = next(samples, 'lost')
        if item == 'lost':
            if lost is None:
                raise hb.subprocess.TimeoutExpired(cmd, 20)
            return hb.subprocess.CompletedProcess(cmd, lost, stdout='', stderr='ssh: connection closed')
        uptime, busy = item
        (root / 'proc/uptime').write_text(f'{uptime}.00 10.00\n')
        stats.write_text(f'jobs 4\nbusy_ns {busy * NS}\n')
        files = cmd[cmd.index('100') + 1:]
        result = run(['head', '-v', '-n', '100', *[str(root) + p for p in files]], **kwargs)
        result.stdout = result.stdout.replace(str(root), '')
        return result

    monkeypatch.setattr(hb.subprocess, 'run', read_files)
    monkeypatch.setattr(hb, 'time', run_clock([], 5000))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias', '--transport', 'probe',
                                     '--lease-file', str(lease), '--interval', '60'])
    with pytest.raises(SystemExit, match=retry):
        hb.main()
    captured = capsys.readouterr()
    rows = [json.loads(line) for line in captured.out.splitlines()]
    assert [row['engines']['mlx0'] for row in rows] == [
        {'real_work_busy_pct': 30 / 36, 'observed_s': 60},
        {'real_work_busy_pct': 30 / 36, 'observed_s': 220},
        {'real_work_busy_pct': 60 / 36, 'observed_s': 280},
    ]
    # Two losses before the second row and one before the third kept the earlier
    # samples. The good sample between them reset the count, so the observer
    # gave up only after two further losses.
    assert captured.err.count('sample dropped, retrying in 60 s') == 5


@pytest.mark.parametrize('status,board,error', [(2, 'apple,j414c', 'probe failed'),
                                                (0, 'apple,j316c', 'expected a heartbeat'),
                                                (1, 'apple,j414c', 'incomplete heartbeat')])
def test_probe_refuses_failed_wrong_or_unmeasured_mac(monkeypatch, capsys, status, board, error):
    stdout = (f'==> /proc/device-tree/compatible <==\n{board}\0apple,t6021\0\n'
              '==> /proc/sys/kernel/random/boot_id <==\nboot\n==> /proc/uptime <==\n1.0 0.0\n')
    result = hb.subprocess.CompletedProcess([], status, stdout=stdout, stderr='')
    monkeypatch.setattr(hb.subprocess, 'run', Mock(return_value=result))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', '14-inch M2 Max', 'alias',
                                     '--transport', 'probe', '--once'])
    with pytest.raises(SystemExit, match=error):
        hb.main()
    assert capsys.readouterr().out == ''


def mock_ssh(monkeypatch, lines):
    proc = MagicMock()
    proc.__enter__.return_value = proc
    proc.stdout = lines
    proc.poll.return_value = None
    monkeypatch.setattr(hb.subprocess, 'Popen', MagicMock(return_value=proc))
    return proc


@pytest.mark.parametrize('bad', [None, {'board': 'apple,j293'}, {'soc': 't8103'},
                                 {'event': 'boot_lease_rejected'}])
def test_collect_never_substitutes_the_expected_identity(monkeypatch, capsys, bad):
    name = 'Mac mini M6'
    beat = hb.heartbeat([(0, {})], 'boot', device=lab_registry()[name])
    proc = mock_ssh(monkeypatch, [] if bad is None else [json.dumps({**beat, **bad})])
    proc.wait.return_value = 255
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias'])
    with pytest.raises(SystemExit, match='Mac mini M6'):
        hb.main()
    assert capsys.readouterr().out == ''
    if bad is not None:
        proc.terminate.assert_called_once()


def test_collect_stalled_sampler_releases_ssh_for_restart(monkeypatch):
    name = 'Mac mini M6'
    beat = hb.heartbeat([(0, {})], 'boot', device=lab_registry()[name])
    original = hb.signal.getsignal(hb.signal.SIGALRM)
    alarms = []
    monkeypatch.setattr(hb.signal, 'alarm', alarms.append)

    def stalled_stream():
        yield json.dumps(beat)
        # Simulate the deadline firing while waiting for the next line.
        hb.signal.getsignal(hb.signal.SIGALRM)(hb.signal.SIGALRM, None)

    proc = mock_ssh(monkeypatch, stalled_stream())
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias', '--interval', '60'])
    with pytest.raises(SystemExit, match='stalled'):
        hb.main()
    assert alarms == [150, 150, 0]
    assert hb.signal.getsignal(hb.signal.SIGALRM) == original
    proc.terminate.assert_called_once()


def test_collect_tracks_local_overlap_through_handoff_and_reboot(tmp_path, monkeypatch, capsys):
    name = 'Mac mini M6'
    samples = [(t, {'ane0': 0, 'ane1': 0}) for t in (0, 15)]
    beat = hb.heartbeat(samples, 'boot', device=lab_registry()[name])
    lease = tmp_path / 'lease.json'
    owner = {'lane': 'a', 'engine': 'ane0', 'acquired_at': 100, 'until': 200}
    other = {'lane': 'b', 'engine': 'ane1', 'acquired_at': 120, 'until': 140}

    def stream():
        lease.write_text(json.dumps({'host': 'host-d', 'lease': owner, 'leases': [other]}))
        yield json.dumps(dict(beat, timestamp=115))  # before the overlap, despite delivery at 160
        yield json.dumps(dict(beat, timestamp=130))
        lease.write_text(json.dumps({'host': 'host-d', 'lease': None}))
        yield json.dumps(dict(beat, timestamp=145))
        yield json.dumps(dict(beat, timestamp=155, boot_id='new-boot'))

    proc = mock_ssh(monkeypatch, stream())
    proc.wait.return_value = 0
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=160)))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias', '--lease-file', str(lease)])
    hb.main()
    rows = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert [row['boot_lane_collisions_by_engine_pair']['ane0:ane1'] for row in rows] == [0, 1, 1, 0]
    device = hb.g05_feed(rows[:-1], now=150)['devices'][name]
    assert device['boot_lane_collisions_by_engine_pair'] == {'ane0:ane1': 1}


def test_collect_checks_the_local_grant_on_each_heartbeat(tmp_path, monkeypatch, capsys):
    name = 'Mac mini M6'
    beat = hb.heartbeat([(0, {})], 'boot', device=lab_registry()[name])
    lease = tmp_path / 'lease.json'

    def stream():
        for start in (100, 120):
            grant = {'lane': 'boot', 'acquired_at': start, 'until': 200}
            lease.write_text(json.dumps({'host': 'host-d', 'lease': grant}))
            yield json.dumps(beat)

    proc = mock_ssh(monkeypatch, stream())
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=150)))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--collect', name, 'alias',
                                     '--lease-file', str(lease), '--lane', 'boot', '--acquired-at', '100'])
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert first['lease_accepted'] is True
    assert second['event'] == 'boot_lease_rejected' and second['boot_lane_collisions'] == 1
    proc.terminate.assert_called_once()


def test_g05_feed_from_four_boot_lease_heartbeats(tmp_path, monkeypatch, capsys, receipt_log):
    """One measured hour per lab Mac, all using the same anonymous host label."""
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=5000)))
    lines = []
    expected = {}
    # Concurrent work must not be summed. 55% also detects a lossy
    # round trip through the ratio (0.55 * 100 != 55).
    cases = {
        '13-inch M1': {'ane0': 55, 'ane1': 0, 'mlx0': 10},
        '16-inch M1 Max': {'ane0': 0, 'ane1': 0, 'mlx0': 0},
        '14-inch M2 Max': {'ane0': 20, 'ane1': 0, 'mlx0': 50},
        'Mac mini M6': {'ane0': 75, 'ane1': 100, 'mlx0': 0},
    }
    for _, name, soc, board, model in LAB_DEVICES:
        rates = cases[name]
        root = fixture_root(tmp_path / board, board, soc, model)
        samples = [(t, {engine: t * NS * pct // 100 for engine, pct in rates.items()})
                   for t in range(0, 3601, 60)]
        beat = hb.heartbeat(samples, 'boot', device=hb.device_identity(root))
        lines.append(json.dumps(beat))
        expected[name] = (soc, board, max(e['real_work_busy_pct'] for e in beat['engines'].values()))

    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(lines)))
    hb.main()
    feed = json.loads(capsys.readouterr().out)
    assert feed['goal'] == 'G05'
    assert feed['window_s'] == 3600
    assert type(feed['multi_lane_collisions']) is int
    assert feed['multi_lane_collisions'] == 0
    assert json.loads(receipt_log.read_text()) == feed
    assert feed['boot_lane_collisions'] == 0
    assert set(feed['devices']) == set(cases)
    for name, (soc, board, pct) in expected.items():
        row = feed['devices'][name]
        assert (row['soc'], row['board']) == (soc, board)
        assert row['heartbeat_timestamp'] == 5000
        assert row['real_work_busy_percent'] == pct == max(cases[name].values())
        assert row['real_work_busy_pct'] == pct
        assert row['real_work_busy_ratio'] == pct / 100
        assert row['boot_lane_collisions'] == 0
        assert row['boot_lane_collisions_by_engine_pair'] == {
            'ane0:ane1': 0, 'ane0:mlx0': 0, 'ane1:mlx0': 0,
        }


def g05_beat(name, timestamp, busy_pct=100.0):
    """A registered heartbeat whose busiest engine measured busy_pct."""
    beat = hb.heartbeat([(0, {'ane0': 0}), (60, {'ane0': 0})], 'private-boot',
                        device=lab_registry()[name], host='private-alias')
    beat['engines']['ane0']['real_work_busy_pct'] = busy_pct
    return dict(beat, timestamp=timestamp)


@pytest.mark.parametrize('missing', lab_registry())
def test_g05_ci_fails_for_the_same_mac_unreachable_two_hours(monkeypatch, capsys, missing, receipt_log):
    # Dispatch a little late. Neither a stale beat at the open boundary nor
    # a recovery in the partial hour should change the two completed hours.
    monkeypatch.setattr(hb, 'time', run_clock([], 10900))
    beats = [g05_beat(name, t) for name in lab_registry() if name != missing
             for t in (10800, 7200, 7199)]
    beats.extend([g05_beat(missing, 3600), g05_beat(missing, 10801),
                  dict(g05_beat(missing, 7500), soc='wrong'),
                  dict(g05_beat(missing, 6500), event='boot_lease_rejected')])
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-ci-input'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, beats))))
    hb.main()
    inputs = json.loads(capsys.readouterr().out)
    assert inputs['as_of'] == '10800'
    rows = [json.loads(line) for line in inputs['heartbeats'].splitlines()]
    assert len(rows) == 6
    assert 'private-' not in inputs['heartbeats'] and 'ane0' not in inputs['heartbeats']
    assert {row['board'] for row in rows} == {lab_registry()[name]['board']
                                              for name in lab_registry() if name != missing}
    for row in rows:
        # Only the busiest-engine aggregate travels; never raw engine counters.
        assert row['engines'] == {hb.AGGREGATE_ENGINE: {'real_work_busy_pct': 100.0,
                                                        'observed_s': hb.WINDOW_S}}

    # Replay the workflow inputs on a runner whose clock has moved on.
    monkeypatch.setattr(hb, 'time', run_clock([], 20000))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-gate', '--as-of', inputs['as_of']])
    monkeypatch.setattr('sys.stdin', StringIO(inputs['heartbeats']))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.err.strip() == f'G05: unreachable for two consecutive hours: {missing}'
    assert not receipt_log.exists()  # the CI replay has no collision telemetry
    devices = json.loads(output.out)['devices']
    assert set(devices) == set(lab_registry())
    # The replayed payload always carries every registered Mac's busy
    # percentage field; only its value is null without engines.
    assert all(hb.BUSY_PERCENT in row for row in devices.values())
    for name, row in devices.items():
        expected = 'unreachable' if name == missing else 'reachable'
        assert row['previous_reachability'] == row['reachability'] == expected
        assert row[hb.BUSY_PERCENT] == (None if name == missing else 100.0)


def test_g05_gate_allows_one_missed_hour_and_recovery(capsys):
    # Different Macs miss adjacent hours. A heartbeat with no counters
    # proves reachability even though there is no utilization measurement.
    first, second, *others = lab_registry()
    beats = [g05_beat(first, 7200), dict(g05_beat(second, 7201), engines={})]
    beats.extend(g05_beat(name, t) for name in others for t in (6000, 9000))
    hb.g05_gate(beats, now=10800)
    output = capsys.readouterr()
    assert not output.err
    devices = json.loads(output.out)['devices']
    assert devices[first]['previous_reachability'] == 'reachable'
    assert devices[first]['reachability'] == 'unreachable'
    assert devices[second]['previous_reachability'] == 'unreachable'
    assert devices[second]['reachability'] == 'reachable'
    assert devices[second]['real_work_busy_ratio'] is None
    assert hb.BUSY_PERCENT in devices[second]


def test_g05_gate_fails_when_a_busy_percent_field_is_missing(monkeypatch, capsys):
    # The hourly payload must keep every registered Mac's busy percentage
    # field (goal G05: the 16-inch M1 Max row). A regression that drops it
    # fails CI even while reachability looks perfect; a null value stays
    # legal because the CI replay carries no engines.
    beats = [g05_beat(name, t) for name in lab_registry() for t in (7200, 10800)]
    previous, report = hb.g05_hours(beats, now=10800)
    del report['devices']['16-inch M1 Max'][hb.BUSY_PERCENT]
    monkeypatch.setattr(hb, 'g05_hours', lambda *_: (previous, report))
    with pytest.raises(SystemExit) as exc:
        hb.g05_gate([], now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.err.strip() == ('G05: hourly report lacks ' + hb.BUSY_PERCENT
                                  + ' for: 16-inch M1 Max')
    assert set(json.loads(output.out)['devices']) == set(lab_registry())


def test_g05_gate_reports_every_silent_mac(capsys):
    with pytest.raises(SystemExit) as exc:
        hb.g05_gate([], now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert all(name in output.err for name in lab_registry())
@pytest.mark.parametrize('busy_pct', [0.0, 12.5, 89.999])
def test_g05_gate_fails_when_a_mac_reports_busy_below_90_percent(capsys, busy_pct):
    # A measured idle hour fails the gate too; only real work passes.
    name, *others = lab_registry()
    beats = [g05_beat(m, t) for m in others for t in (7200, 10800)]
    beats.append(g05_beat(name, 10800, busy_pct=busy_pct))
    with pytest.raises(SystemExit) as exc:
        hb.g05_gate(beats, now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.err.strip() == f'G05: real-work busy below 90%: {name}'
    devices = json.loads(output.out)['devices']
    assert devices[name]['reachability'] == 'reachable'
    assert devices[name]['real_work_busy_percent'] == busy_pct
    assert all(devices[m]['real_work_busy_percent'] == 100.0 for m in others)


def test_g05_gate_passes_when_every_mac_is_at_least_90_percent_busy(capsys):
    # 90.0 exactly meets the gate; the comparison is inclusive.
    beats = [g05_beat(name, t, busy_pct=90.0) for name in lab_registry() for t in (7200, 10800)]
    hb.g05_gate(beats, now=10800)
    output = capsys.readouterr()
    assert not output.err
    devices = json.loads(output.out)['devices']
    assert len(devices) == 4
    assert all(row['real_work_busy_percent'] == 90.0 for row in devices.values())


def test_g05_ci_inputs_carry_the_hourly_busy_percent_to_the_gate(monkeypatch, capsys, receipt_log):
    low, *others = lab_registry()
    beats = [g05_beat(name, 7200) for name in lab_registry()]
    beats.extend(g05_beat(name, 10800, busy_pct=(12.5 if name == low else 100.0))
                 for name in lab_registry())
    monkeypatch.setattr(hb, 'time', run_clock([], 10800))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-ci-input', '--as-of', '10800'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, beats))))
    hb.main()
    inputs = json.loads(capsys.readouterr().out)
    assert inputs['as_of'] == '10800.0'  # --as-of arrives as a float string
    rows = [json.loads(line) for line in inputs['heartbeats'].splitlines()]
    assert len(rows) == 8
    assert 'private-' not in inputs['heartbeats'] and 'ane0' not in inputs['heartbeats']
    pct_by_board = {lab_registry()[name]['board']: (12.5 if name == low else 100.0)
                    for name in lab_registry()}
    for row in rows:
        expected_pct = 100.0 if row['timestamp'] == 7200 else pct_by_board[row['board']]
        assert row['engines'] == {hb.AGGREGATE_ENGINE: {'real_work_busy_pct': expected_pct,
                                                        'observed_s': hb.WINDOW_S}}

    # The hosted runner replays the same JSONL and must fail on the low Mac.
    monkeypatch.setattr(hb, 'time', run_clock([], 20000))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-gate', '--as-of', inputs['as_of']])
    monkeypatch.setattr('sys.stdin', StringIO(inputs['heartbeats']))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.err.strip() == f'G05: real-work busy below 90%: {low}'
    assert not receipt_log.exists()  # the CI replay has no collision telemetry
    devices = json.loads(output.out)['devices']
    assert devices[low]['real_work_busy_percent'] == 12.5
    assert all(devices[name]['real_work_busy_percent'] == 100.0 for name in others)


def g05_busy_beat(name, timestamp, pct):
    beat = g05_beat(name, timestamp)
    beat['engines']['ane0']['real_work_busy_pct'] = pct
    return beat


def g05_busy_beats(percents, timestamp=9000):
    return [g05_busy_beat(name, timestamp, pct) for name, pct in percents.items()]


def test_g05_busy_gate_passes_when_every_lab_mac_is_at_least_90_percent(capsys):
    percents = dict(zip(lab_registry(), [90.0, 90, 99.5, 100.0]))
    hb.g05_busy_gate(g05_busy_beats(percents), now=10800)
    output = capsys.readouterr()
    assert not output.err
    devices = json.loads(output.out)['devices']
    assert {name: row['real_work_busy_percent'] for name, row in devices.items()} == percents


@pytest.mark.parametrize('below', lab_registry())
def test_g05_busy_gate_fails_when_any_lab_mac_is_below_90_percent(capsys, below):
    percents = dict.fromkeys(lab_registry(), 90.0)
    percents[below] = 89.5
    with pytest.raises(SystemExit) as exc:
        hb.g05_busy_gate(g05_busy_beats(percents), now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert f'{below}=89.5%' in output.err
    devices = json.loads(output.out)['devices']
    assert devices[below]['real_work_busy_percent'] == 89.5
    assert sum(row['real_work_busy_percent'] == 90.0 for row in devices.values()) == 3


def test_g05_busy_gate_failure_message_keeps_full_precision(capsys):
    # Six significant digits would round 89.9999999 up to "90%".
    name = next(iter(lab_registry()))
    percents = dict.fromkeys(lab_registry(), 100.0)
    percents[name] = 89.9999999
    with pytest.raises(SystemExit) as exc:
        hb.g05_busy_gate(g05_busy_beats(percents), now=10800)
    assert exc.value.code == 1
    assert f'{name}=89.9999999%' in capsys.readouterr().err


@pytest.mark.parametrize('missing', lab_registry())
def test_g05_busy_gate_fails_when_any_lab_mac_has_no_measurement(capsys, missing):
    beats = g05_busy_beats({name: 100.0 for name in lab_registry() if name != missing})
    beats.append(dict(g05_beat(missing, 9000), engines={}))
    with pytest.raises(SystemExit) as exc:
        hb.g05_busy_gate(beats, now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert f'{missing}=missing' in output.err
    assert json.loads(output.out)['devices'][missing]['real_work_busy_percent'] is None


def test_g05_busy_gate_uses_the_latest_measurement(capsys):
    first, *others = lab_registry()
    beats = g05_busy_beats(dict.fromkeys(lab_registry(), 100.0))
    beats.append(g05_busy_beat(first, 8000, 0.0))
    hb.g05_busy_gate(beats, now=10800)
    assert not capsys.readouterr().err

    beats = g05_busy_beats(dict.fromkeys(others, 100.0))
    beats.extend([g05_busy_beat(first, 8000, 100.0), g05_busy_beat(first, 9001, 89.5)])
    with pytest.raises(SystemExit) as exc:
        hb.g05_busy_gate(beats, now=10800)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert f'{first}=89.5%' in output.err
    assert json.loads(output.out)['devices'][first]['heartbeat_timestamp'] == 9001


def test_g05_busy_gate_cli_prints_the_report_before_exiting_nonzero(
        monkeypatch, capsys, receipt_log):
    beats = g05_busy_beats(dict.fromkeys(lab_registry(), 100.0))
    beats[0]['engines']['ane0']['real_work_busy_pct'] = 0.0
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate', '--as-of', '10800'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, beats))))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report['event'] == 'hourly_real_work_busy_ratio'
    assert 'real-work busy requirement (>=90%) unmet' in output.err
    assert not receipt_log.exists()


def g05_report(percents):
    return hb.g05_feed(g05_busy_beats(percents), now=10800)


def test_g05_busy_gate_validates_a_saved_report_payload(monkeypatch, capsys):
    percents = dict.fromkeys(lab_registry(), 100.0)
    report = g05_report(percents)
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate'])
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    hb.main()
    assert not capsys.readouterr().err

    _, name, *_ = lab_registry()
    report['devices'][name]['real_work_busy_percent'] = 89.9
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert f'{name}=89.9%' in output.err
    assert json.loads(output.out)['devices'][name]['real_work_busy_percent'] == 89.9


def test_g05_busy_gate_saved_report_checks_all_four_devices(monkeypatch, capsys):
    report = g05_report(dict.fromkeys(lab_registry(), 100.0))
    missing = next(iter(lab_registry()))
    del report['devices'][missing]
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate'])
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    assert f'{missing}=missing' in capsys.readouterr().err

    report = g05_report(dict.fromkeys(lab_registry(), 100.0))
    report['devices'][missing]['real_work_busy_percent'] = None
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    assert f'{missing}=missing' in capsys.readouterr().err


def test_g05_busy_gate_prints_a_sanitized_unserializable_report(monkeypatch, capsys):
    # A NaN percentage cannot round-trip with allow_nan=False. The report
    # must still print (as null there) before the gate exits non-zero.
    name = next(iter(lab_registry()))
    report = g05_report(dict.fromkeys(lab_registry(), 100.0))
    report['devices'][name]['real_work_busy_percent'] = float('nan')
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate'])
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    printed = json.loads(output.out)
    assert printed['devices'][name]['real_work_busy_percent'] is None
    assert f'{name}=missing' in output.err


@pytest.mark.parametrize('bad', [True, 'busy', float('nan'), 150, -1])
def test_g05_busy_gate_saved_report_rejects_invalid_percentages(monkeypatch, capsys, bad):
    name = next(iter(lab_registry()))
    report = g05_report(dict.fromkeys(lab_registry(), 100.0))
    report['devices'][name]['real_work_busy_percent'] = bad
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate'])
    monkeypatch.setattr('sys.stdin', StringIO(json.dumps(report)))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    assert f'{name}=' in capsys.readouterr().err


def test_g05_busy_gate_uses_the_latest_saved_report_payload(monkeypatch, capsys):
    names = list(lab_registry())
    old = g05_report(dict.fromkeys(names, 100.0))
    new = g05_report(dict.fromkeys(names, 100.0))
    new['timestamp'] = old['timestamp'] + 3600
    new['devices'][names[0]]['real_work_busy_percent'] = 50.0
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--g05-busy-gate'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, [old, new]))))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert f'{names[0]}=50.0%' in output.err
    assert json.loads(output.out)['timestamp'] == new['timestamp']


def test_hourly_g05_service_uses_the_busy_gate():
    service = (SCRIPT.parent / 'systemd' / 'omarchy-ane-g05.service').read_text()
    assert '--g05-feed --g05-busy-gate' in service


def test_g05_receipts_preserve_only_zero_hours(monkeypatch, capsys, receipt_log):
    samples = [(t, {'ane0': 0, 'ane1': 0, 'mlx0': 0}) for t in (0, 60)]
    beats = [hb.heartbeat(samples, 'boot', device=mac) for mac in lab_registry().values()]
    reports = []
    for end, count in [(3600, 0), (7200, 5), (10800, 0)]:
        beats[0][hb.PAIR_COUNTS]['ane0:ane1'] = 2 if count else 0
        beats[0][hb.PAIR_COUNTS]['ane0:mlx0'] = 1 if count else 0
        beats[1][hb.PAIR_COUNTS]['ane0:mlx0'] = 2 if count else 0
        lines = [json.dumps(dict(beat, timestamp=end)) for beat in beats]
        monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--as-of', str(end)])
        monkeypatch.setattr('sys.stdin', StringIO('\n'.join(lines)))
        hb.main()
        report = json.loads(capsys.readouterr().out)
        assert report['multi_lane_collisions'] == count
        reports.append(report)
    assert list(map(json.loads, receipt_log.read_text().splitlines())) == [reports[0], reports[2]]


def test_g05_counts_all_in_window_denials_without_replacing_measurements(tmp_path, monkeypatch):
    monkeypatch.setattr(hb, 'time', run_clock([], 5000))
    beats = []
    for host, name, _, _, _ in LAB_DEVICES:
        state = tmp_path / f'{host}.json'
        grant = {'lane': 'owner', 'acquired_at': 100, 'until': 6000}
        state.write_text(json.dumps({'host': host, 'lease': grant}))
        device = lab_registry()[name]
        admitted = hb.heartbeat([(0, {'ane0': 0}), (90, {'ane0': 90 * NS})],
                                'boot', state, device=device, request=hb.LeaseRequest('owner', 100))
        denied = hb.heartbeat([(0, {'ane0': 0}), (90, {'ane0': 0})],
                              'boot', state, device=device, request=hb.LeaseRequest('other', 101))
        beats.extend([dict(admitted, timestamp=4999), denied, dict(denied, timestamp=4998),
                      dict(denied, timestamp=1400), dict(denied, timestamp=5001),
                      dict(denied, soc='wrong'), dict(denied, boot_lane_collisions=True),
                      dict(denied, lease_active=False, boot_lane_collisions=0)])
    feed = hb.g05_feed(beats, now=5000)
    assert feed['boot_lane_collisions'] == 8
    assert feed['multi_lane_collisions'] == 0  # a denied grant never overlapped an owner
    for row in feed['devices'].values():
        assert row['boot_lane_collisions'] == 2
        assert row['heartbeat_timestamp'] == 4999
        assert row['real_work_busy_ratio'] == 0.025


def test_g05_no_closed_interval_is_not_measured_idle():
    mac = lab_registry()['16-inch M1 Max']
    for samples in ([(0, {})], [(0, {'ane0': 99}), (60, {'ane0': 1})]):
        beat = hb.heartbeat(samples, 'boot', device=mac)
        row = hb.g05_feed([beat], now=beat['timestamp'])['devices']['16-inch M1 Max']
        assert row['real_work_busy_ratio'] is None
        assert row['boot_lane_collisions_by_engine_pair'] is None


@pytest.mark.parametrize('bad_counts', [None, 1, {'ane0:mlx0': -1}, {'ane0:mlx0': True},
                                        {'ane0': 1}, {'mlx0:ane0': 1}])
def test_g05_missing_or_invalid_counts_do_not_hide_busy_ratio(bad_counts):
    device = lab_registry()['13-inch M1']
    beat = hb.heartbeat([(0, {'ane0': 0}), (15, {'ane0': 0})], 'boot', device=device)
    if bad_counts is None:
        del beat['boot_lane_collisions_by_engine_pair']  # pre-detector heartbeat
    else:
        beat['boot_lane_collisions_by_engine_pair'] = bad_counts
    row = hb.g05_feed([beat], now=beat['timestamp'])['devices']['13-inch M1']
    assert row['boot_lane_collisions_by_engine_pair'] is None
    assert row['real_work_busy_ratio'] == 0.0


@pytest.mark.parametrize('missing', LEASE_HOSTS)
def test_g05_missing_heartbeat_leaves_other_devices_intact(tmp_path, monkeypatch, capsys, missing):
    paths = []
    monkeypatch.setattr(hb, 'time', Mock(time=Mock(return_value=5000)))
    for host, name, soc, board, model in LAB_DEVICES:
        path = tmp_path / f'{host}.jsonl'
        paths.append(str(path))
        if board != missing:
            beat = hb.heartbeat([(0, {'ane0': 0}), (36, {'ane0': 36 * NS})],
                                'boot', device={'soc': soc, 'board': board})
            path.write_text(json.dumps(beat) + '\n')

    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', *paths])
    hb.main()
    devices = json.loads(capsys.readouterr().out)['devices']
    for _, name, _, board, _ in LAB_DEVICES:
        assert devices[name]['real_work_busy_percent'] == (None if board == missing else 1.0)
        assert devices[name]['real_work_busy_pct'] == (None if board == missing else 1.0)
        assert devices[name]['real_work_busy_ratio'] == (None if board == missing else 0.01)


def test_g05_only_latest_valid_hourly_snapshot_counts(monkeypatch, capsys):
    # A rejection, wrong board/SoC pair, malformed line, or older snapshot
    # arriving later must not overwrite a real heartbeat.
    _, name, soc, board, _ = LAB_DEVICES[0]
    beat = hb.heartbeat([(0, {'mlx0': 0}), (90, {'mlx0': 90 * NS})],
                        'boot', device={'soc': soc, 'board': board})
    idle = dict(beat, timestamp=5000, engines={'mlx0': {'real_work_busy_pct': 0.0, 'observed_s': 90}})
    rows = [dict(beat, timestamp=4999), dict(idle, timestamp=4998),
            dict(idle, event='boot_lease_rejected'), dict(idle, lease_accepted=False),
            dict(idle, soc='t9999'), dict(idle, window_s=60), dict(idle, timestamp=5001)]
    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed', '--as-of', '5000'])
    monkeypatch.setattr('sys.stdin', StringIO('\n'.join(map(json.dumps, rows)) + '\n{"event":'))
    hb.main()
    devices = json.loads(capsys.readouterr().out)['devices']
    assert devices[name]['real_work_busy_pct'] == 2.5
    assert devices[name]['real_work_busy_ratio'] == 0.025
    assert devices[name]['heartbeat_timestamp'] == 4999
    assert all(d['real_work_busy_ratio'] is None for n, d in devices.items() if n != name)


@pytest.mark.parametrize('duration', [None, 0, -1, True, '60', float('nan'), float('inf')])
def test_g05_unobserved_sample_cannot_replace_a_measurement(duration):
    device = lab_registry()['14-inch M2 Max']
    beat = hb.heartbeat([(0, {'mlx0': 0}), (60, {'mlx0': 36 * NS})], 'boot', device=device)
    bad = dict(beat, timestamp=5000, engines={'mlx0': {'real_work_busy_pct': 0, 'observed_s': duration}})
    row = hb.g05_feed([dict(beat, timestamp=4999), bad], now=5000)['devices']['14-inch M2 Max']
    assert row['heartbeat_timestamp'] == 4999
    assert row['real_work_busy_ratio'] == 0.01


@pytest.mark.parametrize('bad_pct', [999, -1, None, True, 'busy', float('nan'), float('inf')])
def test_g05_corrupt_percentage_cannot_hide_a_measurement(bad_pct):
    device = lab_registry()['13-inch M1']
    beat = hb.heartbeat([(0, {'ane0': 0}), (180, {'ane0': 180 * NS})], 'boot', device=device)
    bad = dict(beat, timestamp=5000, engines={'ane0': {'real_work_busy_pct': bad_pct, 'observed_s': 180}})
    feed = hb.g05_feed([bad, dict(beat, timestamp=4999)], now=5000)
    row = feed['devices']['13-inch M1']
    assert row['heartbeat_timestamp'] == 4999
    assert row['real_work_busy_ratio'] == 0.05


def test_g05_live_pipe_accepts_a_heartbeat_written_after_reader_start(monkeypatch, capsys):
    clock = Mock(time=Mock(return_value=5000))
    monkeypatch.setattr(hb, 'time', clock)
    device = lab_registry()['Mac mini M6']

    def producer():
        clock.time.return_value = 5015
        samples = [(0, {'ane0': 0}), (15, {'ane0': 9 * NS})]
        yield json.dumps(hb.heartbeat(samples, 'boot', device=device))

    monkeypatch.setattr('sys.argv', ['heartbeat', '--g05-feed'])
    monkeypatch.setattr('sys.stdin', producer())
    hb.main()
    feed = json.loads(capsys.readouterr().out)
    assert feed['timestamp'] == 5015
    assert feed['devices']['Mac mini M6']['real_work_busy_percent'] == 0.25
    assert feed['devices']['Mac mini M6']['real_work_busy_pct'] == 0.25
    assert feed['devices']['Mac mini M6']['real_work_busy_ratio'] == 0.0025


def test_g05_all_missing_or_stale_still_emits_every_mac():
    device = next(iter(lab_registry().values()))
    stale = dict(hb.heartbeat([(0, {'ane0': 0}), (60, {'ane0': 36 * NS})], 'boot', device=device),
                 timestamp=100)
    for rows in ([], [stale]):
        devices = hb.g05_feed(rows, now=5000)['devices']
        assert set(devices) == set(lab_registry())
        assert all(d['real_work_busy_pct'] is None for d in devices.values())
        assert all(d['real_work_busy_ratio'] is None for d in devices.values())


def test_lease_hosts_cover_every_registry_board():
    """Dropping a lab Mac from LEASE_HOSTS must fail, not shrink the suite."""
    registry = lab_registry()
    by_board = {row['board']: row for row in registry.values()}
    assert set(LEASE_HOSTS) == set(by_board)
    for board, row in by_board.items():
        assert row['dtb'] == f"{row['soc']}-{board.removeprefix('apple,')}"
    assert (by_board['apple,j293']['soc'], by_board['apple,j873g']['soc']) == ('t8103', 't8152')


@pytest.mark.parametrize('host,name,soc,board,model', LAB_DEVICES, ids=[d[1] for d in LAB_DEVICES])
def test_device_identity_from_the_booted_tree(tmp_path, host, name, soc, board, model):
    root = fixture_root(tmp_path, board=board, soc=soc, model=model)
    assert hb.device_identity(root) == {'soc': soc, 'board': board, 'model': model}


def test_device_identity_survives_a_missing_or_partial_tree(tmp_path):
    root = fixture_root(tmp_path)
    assert hb.device_identity(root) == {'soc': None, 'board': None, 'model': None}
    tree = root / 'proc/device-tree'
    tree.mkdir(parents=True)
    (tree / 'compatible').write_bytes(b'apple,t6021\0apple,arm-platform\0')
    assert hb.device_identity(root) == {'soc': 't6021', 'board': None, 'model': None}


@pytest.mark.parametrize('host,name,soc,board,model', LAB_DEVICES, ids=[d[1] for d in LAB_DEVICES])
def test_lab_device_heartbeat_is_healthy_without_collisions(tmp_path, monkeypatch, capsys,
                                                            host, name, soc, board, model):
    """The lease owner emits a healthy heartbeat attributed to the booted device."""
    root = fixture_root(tmp_path, board=board, soc=soc, model=model)
    state = tmp_path / f'{host}.json'
    grant = {'lane': 'w-ane', 'acquired_at': 100.0, 'until': 200.0}
    state.write_text(json.dumps({'host': host, 'lease': grant, 'cooldown': None, 'quarantined': {}}))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--root', str(root), '--lease-file', str(state),
                                     '--lane', 'w-ane', '--acquired-at', '100.0', '--once'])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', lambda *args: {})
    monkeypatch.setattr(hb, 'time', run_clock([0, 0, 15], 150))
    hb.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload['event'] == 'boot_lease_heartbeat'
    assert payload['lease_active'] is True
    assert payload['lease_accepted'] is True
    assert payload['boot_lane_collisions'] == 0
    assert (payload['host'], payload['soc'], payload['board'], payload['model']) == (host, soc, board, model)


@pytest.mark.parametrize('host,name,soc,board,model', LAB_DEVICES, ids=[d[1] for d in LAB_DEVICES])
def test_competing_lane_on_a_lab_device_is_rejected_without_healthy_status(
        tmp_path, monkeypatch, capsys, host, name, soc, board, model):
    """The healthy rows above only mean anything because a second lane's grant on
    the same device is still rejected and counted as one collision."""
    root = fixture_root(tmp_path, board=board, soc=soc, model=model)
    state = tmp_path / f'{host}.json'
    state.write_text(json.dumps({'host': host, 'lease': {'lane': 'w-owner', 'acquired_at': 100.0, 'until': 200.0}}))
    monkeypatch.setattr('sys.argv', ['heartbeat', '--root', str(root), '--lease-file', str(state),
                                     '--lane', 'w-contender', '--acquired-at', '110.0', '--once'])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', lambda *args: {})
    monkeypatch.setattr(hb, 'time', run_clock([0, 0, 15], 150))
    with pytest.raises(SystemExit) as exc:
        hb.main()
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['event'] == 'boot_lease_rejected'
    assert payload['lease_accepted'] is False
    assert payload['boot_lane_collisions'] == 1
    assert (payload['soc'], payload['board']) == (soc, board)
