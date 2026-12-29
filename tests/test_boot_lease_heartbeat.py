"""Boot lease telemetry from mocked driver counters, with no device access."""

import importlib.util
import json
from collections import deque
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_loader
from pathlib import Path
from unittest.mock import Mock

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'tools' / 'boot_lease_heartbeat.py'
spec = importlib.util.spec_from_file_location('boot_lease_heartbeat', SCRIPT)
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)

spec = spec_from_loader('lab_mac_registry', SourceFileLoader('lab_mac_registry', str(REPO / 'tools' / 'test_ane_probe.py')))
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)

NS = 1_000_000_000

# The two lab Macs the boot lease heartbeat must report for (G05), straight
# from the lab Mac registry (LAB_MACS in tools/test_ane_probe.py) under their
# canonical host-lease names: jwm1 is the 13-inch M1 (T8103, apple,j293), m6
# the Mac mini M6 (T8152, apple,j873g).
LEASE_HOSTS = {'13-inch M1': 'jwm1', 'Mac mini M6': 'm6'}
LAB_DEVICES = [(LEASE_HOSTS[name], name, row['soc'], row['board'], row['model'])
               for name, row in lab.LAB_MACS.items() if name in LEASE_HOSTS]


def test_lab_devices_come_from_the_registry():
    """The boot-lease devices (G05) are registry rows, not test inventions:
    each fixture identity is its LAB_MACS row, under a canonical lease host
    name (jwm1 the 13-inch M1, m6 the Mac mini M6)."""
    assert [name for _, name, *_ in LAB_DEVICES] == ['13-inch M1', 'Mac mini M6']
    for host, name, soc, board, model in LAB_DEVICES:
        row = lab.LAB_MACS[name]
        assert (soc, board, model) == (row['soc'], row['board'], row['model'])
        assert host and host != board and host != soc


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


def test_once_logs_measured_interval(tmp_path, monkeypatch, capsys):
    root = fixture_root(tmp_path)
    monkeypatch.setattr('sys.argv', ['heartbeat', '--once', '--root', str(root)])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', Mock(side_effect=[{'mlx0': 0}, {'mlx0': 9 * NS}]))
    monkeypatch.setattr(hb, 'time', Mock(clock_gettime=Mock(side_effect=[100, 100, 115]),
                                         time=Mock(return_value=12345), sleep=lambda s: None))
    hb.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload['event'] == 'boot_lease_heartbeat'
    assert payload['engines']['mlx0']['real_work_busy_pct'] == pytest.approx(0.25)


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
    """End to end on each lab Mac's identity: the sole owner's requested heartbeat
    is a healthy boot_lease_heartbeat — lease accepted, zero boot lane collisions —
    and the payload attributes itself to the device, not just a host name."""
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
