"""ane_batch_ab: ane-run serial (S) against batched (B) exec, run-paired, with output parity and device-busy per call."""
import importlib.util
import pathlib
import subprocess
import sys

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location("ane_batch_ab", TOOLS / "ane_batch_ab.py")
ba = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ba)


def ane_run_text(mean_ms, calls=4000, batched=False):
    return (f"exec ms over {calls} calls ({calls} samples): min 0.036 p10 0.037 p25 0.038 median 0.039 p75 0.040 "
            f"p90 0.041 p99 0.045 max 0.2 mean {mean_ms:.4f}" + (" (batched: per-call = batch wall/K)" if batched else "") + "\n")


def make_dir(tmp_path, spec_runs, calls=4000, k=8, sha="aa11", engaged=True):
    """spec_runs: [(arm, mean_ms, busy_us_per_call)]; writes runs.txt and run-N.txt like run-batch-ab.sh.
    A B run engages the batch ioctl (jobs = calls / k) unless engaged=False (it fell back: jobs = calls)."""
    lines = []
    for n, (arm, mean_ms, busy_us) in enumerate(spec_runs, 1):
        (tmp_path / f"run-{n}.txt").write_text(ane_run_text(mean_ms, calls, arm == "B"))
        batch = k if arm == "B" else 1
        jobs = calls // batch if (arm == "B" and engaged) else calls
        lines.append(f"run {n} arm={arm} rc=0 repeat={calls} batch={batch} jobs={jobs} busy_ns={int(busy_us * 1000 * calls)} y_sha256={sha}")
    (tmp_path / "runs.txt").write_text("\n".join(lines) + "\n")
    return tmp_path


ABBA = ["S", "B", "B", "S", "S", "B", "B", "S"]


def runs_of(s_ms=0.0394, b_ms=0.0315, s_busy=25.7, b_busy=25.7):
    return [(a, s_ms if a == "S" else b_ms, s_busy if a == "S" else b_busy) for a in ABBA]


def rewrite(d, old, new, count=1):
    (d / "runs.txt").write_text((d / "runs.txt").read_text().replace(old, new, count))


def test_mean_per_call_is_read_in_microseconds():
    assert ba.mean_us(ane_run_text(0.0394)) == pytest.approx(39.4)


def test_missing_timing_line_is_refused():
    with pytest.raises(ba.BatchError, match="timing"):
        ba.mean_us("loaded program\n")


def test_batched_saving_is_run_paired_and_positive_when_faster(tmp_path):
    s = ba.summarize_dir(make_dir(tmp_path, runs_of()))
    assert s["saving_pct"] == pytest.approx(100 * (1 - 31.5 / 39.4))
    assert s["n_pairs"] == 4 and s["pinned_faster_in"] == 4


def test_no_difference_reads_as_zero(tmp_path):
    assert ba.summarize_dir(make_dir(tmp_path, runs_of(b_ms=0.0394)))["saving_pct"] == pytest.approx(0.0)


def test_busy_is_per_call_not_per_job_for_both_arms(tmp_path):
    # a batch of 8 is one driver job; its busy time still has to be divided by the 4000 calls
    s = ba.summarize_dir(make_dir(tmp_path, runs_of(s_busy=25.7, b_busy=37.7)))
    assert s["busy_us"] == {"S": pytest.approx(25.7), "B": pytest.approx(37.7)}


def test_reports_host_share_for_each_arm(tmp_path):
    s = ba.summarize_dir(make_dir(tmp_path, runs_of(s_ms=0.0394, b_ms=0.0380, s_busy=25.7, b_busy=37.7)))
    assert s["host_share"]["S"] == pytest.approx((39.4 - 25.7) / 39.4)
    assert s["host_share"]["B"] == pytest.approx((38.0 - 37.7) / 38.0)


def test_a_batch_that_counts_one_job_per_k_calls_is_engaged(tmp_path):
    s = ba.summarize_dir(make_dir(tmp_path, runs_of(), engaged=True))
    assert s["batch"] == {"engaged": 4, "fell_back": 0}


def test_a_batched_run_with_one_job_per_call_is_a_fallback(tmp_path):
    # libane's v1 batch returns 0 after a loop of single submits when the driver refuses the batch ioctl
    s = ba.summarize_dir(make_dir(tmp_path, runs_of(), engaged=False))
    assert s["batch"] == {"engaged": 0, "fell_back": 4}


def test_refuses_a_batched_jobs_delta_that_is_neither(tmp_path):
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "jobs=500", "jobs=777")
    with pytest.raises(ba.BatchError, match="jobs"):
        ba.summarize_dir(d)


def test_refuses_a_serial_jobs_delta_that_differs_from_calls(tmp_path):
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "arm=S rc=0 repeat=4000 batch=1 jobs=4000", "arm=S rc=0 repeat=4000 batch=1 jobs=4100")
    with pytest.raises(ba.BatchError, match="jobs"):
        ba.summarize_dir(d)


def test_refuses_calls_not_divisible_by_the_batch(tmp_path):
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "batch=8", "batch=7")
    with pytest.raises(ba.BatchError, match="divisible"):
        ba.summarize_dir(d)


def test_refuses_a_digest_that_differs(tmp_path):
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "y_sha256=aa11", "y_sha256=bb22")
    with pytest.raises(Exception, match="digest"):
        ba.summarize_dir(d)


def test_refuses_a_directory_with_no_runs(tmp_path):
    (tmp_path / "runs.txt").write_text("")
    with pytest.raises(Exception, match="both arms"):
        ba.summarize_dir(tmp_path)


def test_refuses_a_nonzero_rc(tmp_path):
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "rc=0", "rc=1")
    with pytest.raises(ba.BatchError, match="rc"):
        ba.summarize_dir(d)


def test_refuses_a_zero_batch_field(tmp_path):
    # batch=0 reaches `rep % k` and `rep // k` unguarded -- ZeroDivisionError, not a refusal
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "batch=8", "batch=0")
    with pytest.raises(ba.BatchError, match="batch"):
        ba.summarize_dir(d)


def test_refuses_a_zero_repeat_field(tmp_path):
    # repeat=0 with jobs=0 passes the jobs delta check, then `busy / rep` divides by zero
    d = make_dir(tmp_path, runs_of())
    rewrite(d, "arm=B rc=0 repeat=4000 batch=8 jobs=500", "arm=B rc=0 repeat=0 batch=8 jobs=0")
    with pytest.raises(ba.BatchError, match="repeat"):
        ba.summarize_dir(d)


def test_refuses_a_run_with_a_zero_mean(tmp_path):
    # `mean 0.0000` is not evidence: the zero wall skews the run-paired saving mean,
    # and a zero arm median divides the host share by zero
    d = make_dir(tmp_path, runs_of())
    (d / "run-1.txt").write_text(ane_run_text(0.0))
    with pytest.raises(ba.BatchError, match="wall time"):
        ba.summarize_dir(d)


def test_cli_prints_the_saving_and_refuses_bad_input(tmp_path):
    gdir = tmp_path / "good"
    gdir.mkdir()
    good = make_dir(gdir, runs_of())
    r = subprocess.run([sys.executable, str(TOOLS / "ane_batch_ab.py"), str(good)], capture_output=True, text=True, check=False)
    assert r.returncode == 0 and "batched faster by" in r.stdout and "host share" in r.stdout and "engaged" in r.stdout
    r = subprocess.run([sys.executable, str(TOOLS / "ane_batch_ab.py"), str(tmp_path / "nope")], capture_output=True, text=True, check=False)
    assert r.returncode == 2
