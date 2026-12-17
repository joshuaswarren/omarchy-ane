"""Tests for tools/ane_tl.py: drive the real stats/main path with
synthetic rings, so the printed percentiles (and the biases the review
caught — padded gap tails, failed submissions counted, missing driver
share) are exercised end to end."""
import importlib.util
from pathlib import Path

import pytest

_TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("ane_tl", _TOOLS / "ane_tl.py")
ane_tl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ane_tl)

US = 1000  # ns -> us


# synthetic ring, values in ns (K = ns per us). 5 successful calls plus one
# failed submission; host gaps between OK calls are 200/300/600/1300us, so a
# padded tail (duplicating the 1300us max) would move p90 from 600 to 1300.
K = 1000
RING = [
    (0 * K,    100 * K,   200 * K, 1, 0),  # exec 100us, driver 100us
    (400 * K,  500 * K,   600 * K, 1, 0),  # gap 200us
    (900 * K,  1000 * K, 2500 * K, 2, 0),  # gap 300us, exec 1500us
    (3100 * K, 3200 * K, 3300 * K, 1, 0),  # gap 600us, exec 100us
    (3400 * K, 3500 * K, 3600 * K, 1, 1),  # FAILED: excluded everywhere
    (4600 * K, 4700 * K, 4800 * K, 1, 0),  # gap 1300us, exec 100us
]


@pytest.fixture()
def ring(monkeypatch):
    monkeypatch.setattr(ane_tl, "read_ring", lambda: list(RING))
    return RING


def test_failed_submissions_excluded(ring, capsys):
    """rc != 0 rows count nowhere: not in busy, driver, gaps or groups."""
    out = ane_tl.stats(list(RING))
    assert out["calls"] == 6 and out["ok"] == 5 and out["failed"] == 1
    # the failed row's 100us span is absent from execs
    assert out["execs"] == [100 * US, 100 * US, 100 * US, 100 * US,
                            1500 * US]
    assert out["gaps"] == [200 * US, 300 * US, 600 * US, 1300 * US]


def test_gap_percentiles_use_real_samples(ring):
    """w71/wFW bias finding: percentiles run on the N-1 real gaps — no
    duplicated-max padding, so p90/max cannot lean to the slowest gap."""
    out = ane_tl.stats(list(RING))
    assert len(out["gaps"]) == 4
    assert ane_tl.pct(out["gaps"], 90) == 600 * US
    assert out["gaps"][-1] == 1300 * US  # max stays the true max


def test_driver_share_reported(ring, capsys):
    """The submit->start span is surfaced as 'driver share', and the
    end->next-submit line is named 'host gap between calls'."""
    rows = list(RING)
    out = ane_tl.stats(rows)
    print(ane_tl.report(out))
    text = capsys.readouterr().out
    assert "driver share (submit->start)" in text
    assert "host gap between calls" in text
    # driver share: flat 100us on every successful call
    assert out["driver"] == [100 * US] * 5


def test_by_tasks_groups(ring, capsys):
    rows = list(RING)
    out = ane_tl.stats(rows)
    assert 2 in out["by_tasks"] and 1 in out["by_tasks"]
    assert out["by_tasks"][2] == [1500 * US]
    print(ane_tl.report(out, by_tasks=True))
    assert "busy @ tasks=2" in capsys.readouterr().out


def test_main_prints_report(ring, capsys):
    """main() runs end to end on the synthetic ring and prints the
    report (the old suite never exercised main's printed output)."""
    assert ane_tl.main([]) == 0
    text = capsys.readouterr().out
    assert "device busy" in text
    assert "failed 1 skipped" in text


def test_needs_root_message(monkeypatch):
    """A debugfs node that exists but is not readable says 'needs root',
    not 'missing driver' (drives the real read_ring)."""
    node = "/sys/kernel/debug/accel/accel0/ane_timeline"
    monkeypatch.setattr(ane_tl.glob, "glob", lambda _pat: [node])
    monkeypatch.setattr(ane_tl.os, "access", lambda *_a: False)
    with pytest.raises(SystemExit) as e:
        ane_tl.read_ring()
    assert "needs root" in str(e.value)


def test_missing_node_message(monkeypatch):
    monkeypatch.setattr(ane_tl.glob, "glob", lambda _pat: [])
    with pytest.raises(SystemExit) as e:
        ane_tl.read_ring()
    assert "no ane_timeline node" in str(e.value)
