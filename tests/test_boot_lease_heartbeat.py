"""Boot lease telemetry from mocked driver counters, with no device access."""

import importlib.util
import json
from collections import deque
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'boot_lease_heartbeat.py'
spec = importlib.util.spec_from_file_location('boot_lease_heartbeat', SCRIPT)
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)

NS = 1_000_000_000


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


def test_once_logs_measured_interval(monkeypatch, capsys):
    monkeypatch.setattr('sys.argv', ['heartbeat', '--once'])
    monkeypatch.setattr(hb, 'recorded_ane', lambda *args: [])
    monkeypatch.setattr(hb, 'counters', Mock(side_effect=[{'mlx0': 0}, {'mlx0': 9 * NS}]))
    monkeypatch.setattr(hb, 'time', Mock(clock_gettime=Mock(side_effect=[100, 100, 115]),
                                         time=Mock(return_value=12345)))
    monkeypatch.setattr(hb, 'Path', Mock(return_value=Mock(read_text=lambda: 'boot-id')))
    hb.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload['event'] == 'boot_lease_heartbeat'
    assert payload['engines']['mlx0']['real_work_busy_pct'] == pytest.approx(0.25)
