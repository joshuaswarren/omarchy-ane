"""Tests for the boot lease heartbeat, driven by a mocked sysfs utilization feed."""

import importlib.util
import json
import pathlib

import pytest

TOOL = pathlib.Path(__file__).resolve().parents[1] / "tools" / "ane_boot_lease_heartbeat.py"
spec = importlib.util.spec_from_file_location("ane_boot_lease_heartbeat", TOOL)
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)

LATE = 100_000.0  # an uptime well past the first hour


class Feed:
    """A fake /sys whose counters the test sets, plus the heartbeat state file."""

    def __init__(self, root):
        self.sysfs = root / "sys"
        self.state = root / "state" / "hb.json"

    def set(self, engine, busy_s=None, jobs=0):
        kind, index = engine[:3], int(engine[3:])
        path, node = {
            "ane": (f"class/accel/accel{index}", "ane_stats"),
            "gpu": (f"class/drm/renderD{128 + index}", "agx_stats"),
        }[kind]
        device = self.sysfs / path / "device"
        device.mkdir(parents=True, exist_ok=True)
        if busy_s is not None:
            (device / node).write_text(f"busy_ns {int(busy_s * 1e9)}\njobs {jobs}\nbroken 0\n")

    def beat(self, uptime, boot_id="boot-a"):
        return hb.beat(self.state, hb.read_engines(self.sysfs), boot_id, uptime, 0)


@pytest.fixture
def feed(tmp_path):
    return Feed(tmp_path)


def test_each_engine_reports_its_own_hourly_float(feed):
    for minute in range(61):
        feed.set("ane0", 500 + 15 * minute, 10 * minute)
        feed.set("ane1", 0, 0)
        feed.set("gpu0", 900 + 45 * minute, 7 * minute)
        payload = feed.beat(LATE + 60 * minute)
    engines = json.loads(json.dumps(payload))["engines"]
    assert {n: e["real_work_busy_pct"] for n, e in engines.items()} == {
        "ane0": 25.0, "ane1": 0.0, "gpu0": 75.0}
    for engine in engines.values():
        assert isinstance(engine["real_work_busy_pct"], float)
        assert (engine["status"], engine["window_s"]) == ("ok", 3600.0)


def test_idle_hour_after_a_busy_hour_is_zero(feed):
    for minute in range(121):
        feed.set("ane0", 60 * min(minute, 60), min(minute, 60))
        payload = feed.beat(LATE + 60 * minute)
        if minute == 60:
            assert payload["engines"]["ane0"]["real_work_busy_pct"] == 100.0
    assert payload["engines"]["ane0"]["real_work_busy_pct"] == 0.0
    assert len(json.loads(feed.state.read_text())["samples"]) == 61


def test_stalled_counter_is_null_not_zero(feed):
    feed.set("gpu0", 110412, 1000)
    feed.beat(LATE)
    feed.set("gpu0", 110412, 19000)
    gpu = feed.beat(LATE + 60)["engines"]["gpu0"]
    assert gpu["real_work_busy_pct"] is None
    assert (gpu["status"], gpu["stalled_s"], gpu["jobs"]) == ("counter-stalled", 60.0, 18000)


def test_partial_stall_is_reported_beside_the_value(feed):
    for step, (busy, jobs) in enumerate([(0, 0), (30, 5), (30, 9)]):
        feed.set("gpu0", busy, jobs)
        payload = feed.beat(LATE + 60 * step)
    gpu = payload["engines"]["gpu0"]
    assert (gpu["real_work_busy_pct"], gpu["stalled_s"]) == (25.0, 60.0)


def test_first_sample_of_an_old_boot_is_warming_up(feed):
    feed.set("ane0", 500, 5)
    ane = feed.beat(LATE)["engines"]["ane0"]
    assert (ane["real_work_busy_pct"], ane["status"]) == (None, "warming-up")


def test_young_boot_measures_from_boot(feed):
    feed.set("ane0", 300, 5)
    ane = feed.beat(1200.0)["engines"]["ane0"]
    assert (ane["real_work_busy_pct"], ane["window_s"]) == (25.0, 1200.0)


def test_another_boots_samples_are_dropped(feed):
    feed.set("ane0", 9000, 900)
    feed.beat(LATE, "boot-a")
    feed.set("ane0", 6, 1)
    ane = feed.beat(60.0, "boot-b")["engines"]["ane0"]
    assert (ane["real_work_busy_pct"], ane["window_s"]) == (10.0, 60.0)


def test_driver_reload_restarts_the_counter(feed):
    feed.set("ane0", 9000, 900)
    feed.beat(LATE)
    feed.set("ane0", 30, 3)
    assert feed.beat(LATE + 60)["engines"]["ane0"]["real_work_busy_pct"] == 50.0


def test_sampler_gap_does_not_stretch_the_window(feed):
    feed.set("ane0", 0, 0)
    feed.beat(LATE)
    feed.set("ane0", 3600, 10)
    ane = feed.beat(LATE + 3 * 3600)["engines"]["ane0"]
    assert (ane["real_work_busy_pct"], ane["status"]) == (None, "warming-up")


def test_device_without_a_counter_is_null(feed):
    feed.set("ane0")
    feed.set("gpu1")  # another vendor's GPU: a render node without agx_stats
    assert feed.beat(LATE)["engines"] == {
        "ane0": {"real_work_busy_pct": None, "status": "no-counter"}}


def test_corrupt_state_starts_over(feed):
    feed.state.parent.mkdir(parents=True)
    feed.state.write_text("{")
    feed.set("ane0", 1, 1)
    assert feed.beat(LATE)["engines"]["ane0"]["status"] == "warming-up"


def test_once_prints_one_json_line(feed, capsys):
    feed.set("ane0", 0, 0)
    assert hb.main(["--once", "--sysfs", str(feed.sysfs), "--state", str(feed.state)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "real_work_busy_pct" in json.loads(lines[0])["engines"]["ane0"]
