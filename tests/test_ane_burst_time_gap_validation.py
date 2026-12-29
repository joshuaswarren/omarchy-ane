"""Refusal pins for ane_burst_time: a bare NaN/Infinity or negative gap_s
must refuse the receipt by name, not print a "gap nan s" verdict row."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_burst_time as bt  # noqa: E402


def _run(tmp_path, gap):
    u = tmp_path / "01-U.json"
    p = tmp_path / "02-P.json"
    burst = {"gap_s": gap, "offset_ns": [0, 0, 0, 0], "wall_ns": [100, 100, 100, 100]}
    u.write_text(json.dumps({"meta": {"calls_per_pass": 2}, "bursts": [burst]}))
    burst_p = dict(burst, wall_ns=[50, 50, 50, 50])
    p.write_text(json.dumps({"meta": {"calls_per_pass": 2}, "bursts": [burst_p]}))
    return [str(u), str(p)]


@pytest.mark.parametrize("gap", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_gap_s_refuses_by_name(tmp_path, capsys, gap):
    # json.loads admits the bare NaN/Infinity literals; the old code keyed the
    # per-gap tables on them and printed "gap  nan s ... saving +50.00 %" with exit 0.
    assert bt.main(["--passes", "2", *_run(tmp_path, gap)]) == 1
    assert "refused" in capsys.readouterr().err


def test_negative_gap_s_refuses(tmp_path, capsys):
    assert bt.main(["--passes", "2", *_run(tmp_path, -1.0)]) == 1
    assert "refused" in capsys.readouterr().err


def test_healthy_pair_still_renders(tmp_path, capsys):
    assert bt.main(["--passes", "2", *_run(tmp_path, 5.0)]) == 0
    out = capsys.readouterr().out
    assert "gap  5.00 s" in out and "saving +50.00 %" in out


def test_mixed_file_refuses_whole_receipt(tmp_path, capsys):
    # one honest burst and one inf gap: the receipt is refused, not a
    # half-rendered table
    u = tmp_path / "01-U.json"
    p = tmp_path / "02-P.json"
    meta = {"meta": {"calls_per_pass": 2}}
    good = {"gap_s": 5.0, "offset_ns": [0, 0, 0, 0], "wall_ns": [100] * 4}
    bad = {"gap_s": float("inf"), "offset_ns": [0, 0, 0, 0], "wall_ns": [100] * 4}
    u.write_text(json.dumps({**meta, "bursts": [good, bad]}))
    p.write_text(json.dumps({**meta, "bursts": [
        dict(good, wall_ns=[50] * 4), dict(bad, wall_ns=[40] * 4)]}))
    assert bt.main(["--passes", "2", str(u), str(p)]) == 1
    assert "refused" in capsys.readouterr().err
