"""hostshare-probe against a stub libane: the device lock, and that its output is what ane_hostshare reads."""
import fcntl
import importlib.util
import os
import pathlib
import shutil
import subprocess
import threading

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROBE_C = ROOT / "receipts" / "2026-12-18-m1-dispatch-ceiling" / "scripts" / "hostshare-probe.c"
STUB_C = ROOT / "tests" / "stubs" / "hostshare_stub_libane.c"
FIXTURE = ROOT / "fixtures" / "h13-anec" / "matvec" / "program-0.anec"

spec = importlib.util.spec_from_file_location("ane_hostshare", ROOT / "tools" / "ane_hostshare.py")
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    out = tmp_path_factory.mktemp("probe") / "probe"
    cmd = ["gcc", "-I", str(ROOT / "libane"), "-I", "/usr/include/libdrm", "-O2", "-std=gnu99", "-o", str(out),
           str(PROBE_C), str(STUB_C)]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if r.returncode:
        if "fatal error" in r.stderr and "No such file or directory" in r.stderr:
            pytest.skip("a system header is missing here: " + r.stderr[:200])
        pytest.fail("the probe does not compile:\n" + r.stderr[:800])
    return out


def run(probe, tmp_path, *, lock=None, env_fd=None, pass_fds=(), wait="1", hops="20", runs="3", abi=False):
    stats = tmp_path / "stats"
    stats.write_text("busy_ns 0\njobs 0\n")
    env = {"PATH": os.environ["PATH"], "STUB_STATS": str(stats), "HOSTSHARE_LOCK_PATH": str(lock or tmp_path / "lock"),
           "HOSTSHARE_LOCK_WAIT_S": wait}
    if env_fd is not None:
        env["ANE_LOCK_HELD_FD"] = str(env_fd)
    args = [str(probe), "matvec", str(FIXTURE), str(stats), hops, runs] + (["abi"] if abi else [])
    return subprocess.run(args, capture_output=True, text=True, env=env, pass_fds=pass_fds, timeout=60, check=False)


def test_takes_the_lock_itself_when_no_fd_is_inherited(probe, tmp_path):
    # the guard does not always export ANE_LOCK_HELD_FD; ane-run and ane-session then lock for themselves
    r = run(probe, tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("RUN fixture=matvec") == 3


def test_waits_then_gives_up_when_another_process_holds_the_lock(probe, tmp_path):
    lock = tmp_path / "lock"
    with open(lock, "w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        r = run(probe, tmp_path, lock=lock, wait="1")
    assert r.returncode == 3
    assert "lock" in r.stderr and "RUN" not in r.stdout


def test_trusts_an_inherited_fd_on_the_lock_file(probe, tmp_path):
    lock = tmp_path / "lock"
    with open(lock, "w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)  # the guard holds it; the probe must not wait on it
        r = run(probe, tmp_path, lock=lock, env_fd=holder.fileno(), pass_fds=(holder.fileno(),))
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("RUN") == 3


def test_does_not_trust_an_inherited_fd_on_another_file(probe, tmp_path):
    lock = tmp_path / "lock"
    other = tmp_path / "other"
    with open(lock, "w") as holder, open(other, "w") as decoy:
        fcntl.flock(holder, fcntl.LOCK_EX)
        r = run(probe, tmp_path, lock=lock, env_fd=decoy.fileno(), pass_fds=(decoy.fileno(),), wait="1")
    assert r.returncode == 3 and "RUN" not in r.stdout


def test_a_malformed_fd_name_is_not_trusted(probe, tmp_path):
    # the digits alone would name the right fd; the trailing text must make the whole name untrusted
    lock = tmp_path / "lock"
    with open(lock, "w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        r = run(probe, tmp_path, lock=lock, env_fd=f"{holder.fileno()}x", pass_fds=(holder.fileno(),), wait="1")
    assert r.returncode == 3


def test_waits_for_a_lock_that_is_released_in_time(probe, tmp_path):
    lock = tmp_path / "lock"
    holder = open(lock, "w")
    fcntl.flock(holder, fcntl.LOCK_EX)
    timer = threading.Timer(0.6, lambda: (fcntl.flock(holder, fcntl.LOCK_UN), holder.close()))
    timer.start()
    r = run(probe, tmp_path, lock=lock, wait="10")
    timer.join()
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("RUN") == 3


def test_output_is_what_ane_hostshare_reads(probe, tmp_path):
    r = run(probe, tmp_path, hops="30", runs="3", abi=True)
    assert r.returncode == 0, r.stderr
    res = hs.summarize(r.stdout.splitlines())["matvec"]
    assert res["runs"] == 3
    assert res["busy_us"] == pytest.approx(36.0)
    assert hs.parse(r.stdout.splitlines())["abi"] == {"batch2": (-38, "ENOSYS"), "sync_out_fence": (-1, "EINVAL")}


def test_refuses_a_missing_program(probe, tmp_path):
    stats = tmp_path / "stats"
    stats.write_text("busy_ns 0\njobs 0\n")
    env = {"PATH": os.environ["PATH"], "STUB_STATS": str(stats), "HOSTSHARE_LOCK_PATH": str(tmp_path / "lock")}
    r = subprocess.run([str(probe), "x", str(tmp_path / "nope.anec"), str(stats), "5", "3"], capture_output=True,
                       text=True, env=env, timeout=30, check=False)
    assert r.returncode == 3
