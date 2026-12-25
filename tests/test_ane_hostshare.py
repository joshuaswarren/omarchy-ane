"""ane_hostshare: the host share of a repeated one-program ANE loop, and the ceiling it puts on a list submit."""
import importlib.util
import pathlib
import subprocess
import sys

import pytest

TOOL = pathlib.Path(__file__).resolve().parents[1] / "tools" / "ane_hostshare.py"
spec = importlib.util.spec_from_file_location("ane_hostshare", TOOL)
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)


def run_line(fixture="matvec", hops=64, jobs=None, wall=45.0, busy=36.0, med=44.0, lo=40.0):
    jobs = hops if jobs is None else jobs
    return (f"RUN fixture={fixture} hops={hops} jobs={jobs} wall_us={wall} busy_us={busy} "
            f"call_med_us={med} call_min_us={lo}")


def lines(n=5, **kw):
    return [run_line(**kw) for _ in range(n)]


def test_host_share_is_wall_minus_busy_over_wall():
    s = hs.summarize(lines(wall=45.0, busy=36.0))["matvec"]
    assert s["host_us"] == pytest.approx(9.0)
    assert s["host_share"] == pytest.approx(0.2)
    assert s["runs"] == 5


def test_ceiling_removes_all_but_one_round_trip():
    # a list of n calls pays one host cost instead of n: saves (n-1)/n of the host share
    s = hs.summarize(lines(wall=45.0, busy=36.0))["matvec"]
    assert s["ceiling"][8] == pytest.approx(7 / 8 * 0.2)
    assert s["ceiling"][2] == pytest.approx(1 / 2 * 0.2)
    assert sorted(s["ceiling"]) == [2, 4, 8, 16]


def test_median_over_runs_not_mean():
    runs = [run_line(wall=45.0, busy=36.0)] * 4 + [run_line(wall=200.0, busy=36.0)]
    assert hs.summarize(runs)["matvec"]["host_share"] == pytest.approx(0.2)


def test_host_microseconds_is_a_median_too():
    runs = [run_line(wall=45.0, busy=36.0)] * 4 + [run_line(wall=200.0, busy=36.0)]
    assert hs.summarize(runs)["matvec"]["host_us"] == pytest.approx(9.0)


def test_range_reports_the_spread_of_per_run_shares():
    runs = [run_line(wall=w, busy=36.0) for w in (40.0, 45.0, 45.0, 50.0, 60.0)]
    s = hs.summarize(runs)["matvec"]
    assert s["share_min"] == pytest.approx((40 - 36) / 40)
    assert s["share_max"] == pytest.approx((60 - 36) / 60)


def test_fixtures_are_not_mixed():
    runs = lines(fixture="add", wall=40.0, busy=36.0) + lines(fixture="matvec", wall=50.0, busy=36.0)
    out = hs.summarize(runs)
    assert out["add"]["host_us"] == pytest.approx(4.0)
    assert out["matvec"]["host_us"] == pytest.approx(14.0)


def test_refuses_when_jobs_do_not_match_calls():
    # busy time is only attributable to the loop when the job counter moved by exactly the call count
    with pytest.raises(hs.HostShareError, match="jobs"):
        hs.summarize(lines(hops=64, jobs=70))


def test_refuses_busy_above_wall():
    with pytest.raises(hs.HostShareError, match="busy"):
        hs.summarize(lines(wall=30.0, busy=36.0))


def test_refuses_fewer_than_three_runs():
    with pytest.raises(hs.HostShareError, match="at least 3"):
        hs.summarize(lines(n=2))


def test_refuses_a_zero_wall():
    # a 0 us/job wall passes busy <= wall but the share division needs it positive
    with pytest.raises(hs.HostShareError, match="wall"):
        hs.summarize(lines(wall=0.0, busy=0.0))


def test_refuses_a_field_float_cannot_take():
    # the pattern's [\d.]+ admits 1.2.3; a matched RUN line is a measurement, not noise to drop
    with pytest.raises(hs.HostShareError, match="unparseable"):
        hs.summarize(["RUN fixture=matvec hops=64 jobs=64 wall_us=1.2.3 busy_us=36.0 "
                      "call_med_us=44.0 call_min_us=40.0"] + lines())


@pytest.mark.parametrize("invalid_run", [
    "RUN",
    "RUN fixture=matvec hops=64 jobs=64",
    run_line(wall="nan"),
    run_line(busy="inf"),
    run_line(lo=-1.0),
    run_line() + " unexpected=1",
])
def test_refuses_malformed_run_even_among_valid_rows(invalid_run):
    with pytest.raises(hs.HostShareError, match="unparseable RUN line"):
        hs.summarize(lines() + [invalid_run])


@pytest.mark.parametrize(("arg", "field"), [
    ("wall", "wall_us"),
    ("busy", "busy_us"),
    ("med", "call_med_us"),
    ("lo", "call_min_us"),
])
def test_refuses_a_decimal_timing_that_overflows_to_infinity(arg, field):
    with pytest.raises(hs.HostShareError, match=rf"matvec: RUN {field} is not finite"):
        hs.summarize(lines() + [run_line(**{arg: "9" * 400})])


def test_abi_lines_are_kept_with_errno_names():
    out = hs.parse(["ABI batch2 ret=-1 errno=38", "ABI sync_out_fence ret=-1 errno=22"] + lines())
    assert out["abi"]["batch2"] == (-1, "ENOSYS")
    assert out["abi"]["sync_out_fence"] == (-1, "EINVAL")


def test_unknown_lines_are_ignored():
    assert hs.summarize(["noise", "RUNNER ready", "", "log: RUN ready"] + lines())["matvec"]["runs"] == 5


def test_cli_refuses_a_partial_summary_when_one_run_is_bad(tmp_path):
    source = tmp_path / "runs.txt"
    source.write_text("\n".join(lines() + [run_line(wall="nan")]) + "\n")
    result = subprocess.run([sys.executable, str(TOOL), "--summarize", str(source)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "refused: unparseable RUN line" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_summarizes_files_and_refuses_bad_input(tmp_path):
    good = tmp_path / "a.txt"
    good.write_text("\n".join(lines()) + "\n")
    r = subprocess.run([sys.executable, str(TOOL), "--summarize", str(good)], capture_output=True, text=True, check=False)
    assert r.returncode == 0 and "host share" in r.stdout and "matvec" in r.stdout
    bad = tmp_path / "b.txt"
    bad.write_text("\n".join(lines(n=1)) + "\n")
    r = subprocess.run([sys.executable, str(TOOL), "--summarize", str(bad)], capture_output=True, text=True, check=False)
    assert r.returncode == 2
    ugly = tmp_path / "c.txt"
    ugly.write_text("\n".join(lines(wall=0.0, busy=0.0)) + "\n")
    r = subprocess.run([sys.executable, str(TOOL), "--summarize", str(ugly)], capture_output=True, text=True, check=False)
    assert r.returncode == 2 and "refused:" in r.stderr and "Traceback" not in r.stderr
