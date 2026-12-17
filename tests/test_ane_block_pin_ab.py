"""ane_block_pin_ab: S=128 block runs with the thread pin on against off, run-paired."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_block_pin_ab as bp  # noqa: E402

LINE = "S=128 [lean rung 144, 16 pad rows]: total wall {w} ms / {n} rounds = 0.31 ms mean (2.4 us/token, 1 tok/s); median block 0.29 ms; device-sum 0.751 ms/block"


def test_parse_wall_us_per_block():
    assert abs(bp.wall_us_per_block(LINE.format(w=123.47, n=400)) - 308.675) < 1e-6


def test_parse_refuses_output_without_the_wall_line():
    try:
        bp.wall_us_per_block("block vs fp64 oracle maxdiff: 0.007935 PARITY-OK")
    except bp.BlockError as e:
        assert "wall" in str(e)
    else:
        raise AssertionError("missing wall line")


def runs(saving, drift=0.0):
    out = []
    for i, arm in enumerate("UPPUUPPU"):
        base = 300.0 * (1 + drift * i)
        out.append((arm, base * (1 - saving if arm == "P" else 1.0), "abc"))
    return out


def test_paired_saving_through_drift():
    s = bp.summarize(runs(0.05, drift=0.03))
    assert 4.0 < s["saving_pct"] < 6.0 and s["pinned_faster_in"] == s["n_pairs"] == 4


def test_no_effect_reads_as_zero_through_drift():
    assert abs(bp.summarize(runs(0.0, drift=0.04))["saving_pct"]) < 2.0


def test_a_slowdown_reads_negative():
    s = bp.summarize(runs(-0.08))
    assert s["saving_pct"] < -7.0 and s["pinned_faster_in"] == 0


def test_digest_mismatch_is_refused():
    r = runs(0.0)
    r[3] = (r[3][0], r[3][1], "different")
    try:
        bp.summarize(r)
    except bp.BlockError as e:
        assert "digest" in str(e)
    else:
        raise AssertionError("output differs between runs")


def test_both_arms_needed():
    try:
        bp.summarize([("U", 300.0, "a"), ("U", 301.0, "a")])
    except bp.BlockError as e:
        assert "both" in str(e)
    else:
        raise AssertionError("one arm only")


def test_every_paired_value_is_returned_not_only_the_median():
    r = [("U", 300.0, "a"), ("P", 294.0, "a"), ("P", 285.0, "a"), ("U", 330.0, "a")]
    s = bp.summarize(r)
    assert [round(x, 2) for x in s["pairs_pct"]] == [6.67, 9.52]     # each P against the mean of U(300) and U(330) = 315


def _write_run_dir(tmp_path, rcs):
    lines = ["rounds 4000"]
    for i, (arm, rc) in enumerate(rcs, 1):
        lines += [f"run {i} arm={arm} rc={rc} busy_ns=1 jobs=1", f"run {i} y_sha256=abc"]
        (tmp_path / f"run{i}-{arm}.txt").write_text(LINE.format(w=100.0 + i, n=4000))
    (tmp_path / "runs.txt").write_text("\n".join(lines) + "\n")
    return tmp_path


def test_load_reads_runs_in_order_with_their_digests(tmp_path):
    runs = bp.load(_write_run_dir(tmp_path, [("U", 0), ("P", 0)]))
    assert [(a, d) for a, _, d in runs] == [("U", "abc"), ("P", "abc")]
    assert abs(runs[1][1] - 102.0 * 1000 / 4000) < 1e-9


def test_load_refuses_a_run_that_failed(tmp_path):
    try:
        bp.load(_write_run_dir(tmp_path, [("U", 0), ("P", 3)]))
    except bp.BlockError as e:
        assert "rc=3" in str(e)
    else:
        raise AssertionError("a nonzero rc must be refused")
