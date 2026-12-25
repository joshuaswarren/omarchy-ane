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


def test_summarize_refuses_a_zero_base_measurement():
    """An unpinned run with a 0.00 ms wall measures nothing; dividing by its
    mean was a ZeroDivisionError instead of a refusal (w71's remark)."""
    broken = runs(0.0)
    broken[0] = ("U", 0.0, "abc")
    try:
        bp.summarize(broken)
    except bp.BlockError as e:
        assert "measure" in str(e) and "nothing to pair" in str(e)
    else:
        raise AssertionError("a zero base measurement must be refused")


def test_summarize_refuses_a_zero_pinned_measurement():
    """The pinned arm had the mirror hole (w71's remark): a 0.00 ms P run
    against live neighbours printed a ~+100% saving instead of refusing."""
    broken = runs(-0.10)
    for i, (a, v, d) in enumerate(broken):
        if a == "P":
            broken[i] = ("P", 0.0, d)
            break
    try:
        bp.summarize(broken)
    except bp.BlockError as e:
        assert "P run measures 0.0" in str(e) and "nothing to pair" in str(e)
    else:
        raise AssertionError("a zero pinned measurement must be refused")


def test_load_refuses_a_missing_runs_txt(tmp_path):
    """A directory without runs.txt died in a raw FileNotFoundError traceback."""
    try:
        bp.load(tmp_path)
    except bp.BlockError as e:
        assert "runs.txt" in str(e)
    else:
        raise AssertionError("a missing runs.txt must be refused")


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


def test_load_refuses_a_missing_per_run_file_by_name(tmp_path):
    host = _write_run_dir(tmp_path, [("U", 0), ("P", 0)])
    (host / "run2-P.txt").unlink()
    try:
        bp.load(host)
    except bp.BlockError as e:
        assert "missing per-run file" in str(e) and "run2-P.txt" in str(e)
    else:
        raise AssertionError("a missing per-run file must be refused")


def test_load_refuses_a_run_without_its_digest_line(tmp_path):
    host = _write_run_dir(tmp_path, [("U", 0), ("P", 0)])
    (host / "runs.txt").write_text(
        "rounds 4000\nrun 1 arm=U rc=0 busy_ns=1 jobs=1\nrun 1 y_sha256=abc\n"
        "run 2 arm=P rc=0 busy_ns=1 jobs=1\n")
    try:
        bp.load(host)
    except bp.BlockError as e:
        assert "no y_sha256" in str(e) and "run 2" in str(e)
    else:
        raise AssertionError("a run without its digest line must be refused")


def test_wall_division_refuses_zero_rounds():
    try:
        bp.wall_us_per_block("total wall 30.00 ms / 0 rounds")
    except bp.BlockError as e:
        assert "at least one" in str(e)
    else:
        raise AssertionError("a zero rounds count must be refused")


PREFILL = (
    "envelope fast path: rows 288 as 144+144 block(s)\n"
    "pass 0 layer 0: wall {a} ms device 1.0 ms (0.9 ms/token, 100 tok/s)\n"
    "pass 0 layer 1: wall {b} ms device 1.0 ms (0.9 ms/token, 100 tok/s)\n"
    "pass 1 layer 0: wall {c} ms device 1.0 ms (0.9 ms/token, 100 tok/s)\n"
    "pass 1 layer 1: wall {d} ms device 1.0 ms (0.9 ms/token, 100 tok/s)\n"
    "ANE-PREFILL-DONE\n"
)


def test_prefill_value_is_the_median_layer_wall_over_every_pass_after_the_first():
    # pass 0 is the cold pass (first touch of the surfaces) and is left out; passes 1 onward count
    text = PREFILL.format(a=99.0, b=99.0, c=10.0, d=14.0)
    assert bp.prefill_ms_per_layer(text) == 12.0


def test_prefill_refuses_output_without_pass_lines_or_with_only_the_cold_pass():
    for text in ("ANE-PREFILL-DONE\n", "pass 0 layer 0: wall 5.0 ms device 1.0 ms (0.9 ms/token, 100 tok/s)\nANE-PREFILL-DONE\n"):
        try:
            bp.prefill_ms_per_layer(text)
        except bp.BlockError as e:
            assert "pass" in str(e)
        else:
            raise AssertionError("no usable pass lines")


def test_prefill_refuses_a_run_that_did_not_finish():
    try:
        bp.prefill_ms_per_layer(PREFILL.format(a=1, b=1, c=1, d=1).replace("ANE-PREFILL-DONE\n", ""))
    except bp.BlockError as e:
        assert "DONE" in str(e)
    else:
        raise AssertionError("a run without ANE-PREFILL-DONE must be refused")


def test_load_can_read_prefill_runs(tmp_path):
    lines = ["rounds 4"]
    for i, (arm, w) in enumerate((("U", 20.0), ("P", 15.0)), 1):
        lines += [f"run {i} arm={arm} rc=0 busy_ns=1 jobs=1", f"run {i} y_sha256=abc"]
        (tmp_path / f"run{i}-{arm}.txt").write_text(PREFILL.format(a=1, b=1, c=w, d=w))
    (tmp_path / "runs.txt").write_text("\n".join(lines) + "\n")
    runs = bp.load(tmp_path, parse=bp.prefill_ms_per_layer)
    assert [(a, v) for a, v, _ in runs] == [("U", 20.0), ("P", 15.0)]
    assert abs(bp.summarize(runs)["saving_pct"] - 25.0) < 1e-9


def test_render_names_the_unit():
    s = bp.summarize([("U", 20.0, "a"), ("P", 15.0, "a"), ("P", 15.0, "a"), ("U", 20.0, "a")])
    assert "20.0 ms" in bp.render(s, unit="ms") and "20.0 us" in bp.render(s)


def test_prefill_value_is_a_median_not_a_mean():
    lines = [f"pass 1 layer {i}: wall {w} ms device 1.0 ms (0.9 ms/token, 100 tok/s)" for i, w in enumerate((10.0, 11.0, 100.0))]
    assert bp.prefill_ms_per_layer("\n".join(lines) + "\nANE-PREFILL-DONE\n") == 11.0


def three_arm(d_vs_c, drift=0.0):
    """U C D D C U U C D D C U: D is `d_vs_c` faster than C; U is slower than both and must never be a D neighbour."""
    out = []
    for i, arm in enumerate("UCDDCUUCDDCU"):
        base = 300.0 * (1 + drift * i)
        v = {"U": base * 1.2, "C": base, "D": base * (1 - d_vs_c)}[arm]
        out.append((arm, v, "abc"))
    return out


def test_two_named_arms_are_compared_and_the_third_is_ignored():
    s = bp.summarize(three_arm(0.07, drift=0.02), base="C", test="D")
    assert 6.0 < s["saving_pct"] < 8.0 and s["n_pairs"] == 4 and s["pinned_faster_in"] == 4
    assert set(s["median_us"]) == {"C", "D"}


def test_a_named_arm_that_never_ran_is_refused():
    try:
        bp.summarize(three_arm(0.07), base="C", test="X")
    except bp.BlockError as e:
        assert "C" in str(e) and "X" in str(e)
    else:
        raise AssertionError("missing arm")


def test_render_names_the_arms(tmp_path):
    s = bp.summarize(three_arm(0.07), base="C", test="D")
    out = bp.render(s, unit="us", base="C", test="D")
    assert "C " in out and "D " in out and "pin off" not in out


def test_digest_of_the_ignored_arm_is_still_checked():
    r = three_arm(0.07)
    r[-1] = ("U", r[-1][1], "different")      # the reference digest is run 1's; only an ignored-arm run differs
    try:
        bp.summarize(r, base="C", test="D")
    except bp.BlockError as e:
        assert "digest" in str(e)
    else:
        raise AssertionError("digest mismatch in the U run")


def test_cli_takes_base_and_test(tmp_path):
    import subprocess
    lines = ["kernel x", "boot b", "rounds 1"]
    for i, (arm, v, _) in enumerate(three_arm(0.07), 1):
        lines += [f"run {i} arm={arm} rc=0 busy_ns=1 jobs=1", f"run {i} y_sha256=abc"]
        (tmp_path / f"run{i}-{arm}.txt").write_text(LINE.format(w=v * 1000 / 1000.0, n=1))
    (tmp_path / "runs.txt").write_text("\n".join(lines) + "\n")
    tool = os.path.join(os.path.dirname(__file__), "..", "tools", "ane_block_pin_ab.py")
    r = subprocess.run([sys.executable, tool, str(tmp_path), "--base", "C", "--test", "D"], capture_output=True, text=True)
    assert r.returncode == 0 and "faster by +7" in r.stdout, r.stdout + r.stderr
