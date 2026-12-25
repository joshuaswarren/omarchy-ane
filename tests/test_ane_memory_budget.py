"""ane_memory_budget: a hung probe is recorded, not a traceback that throws the receipt away."""
import importlib.util
import pathlib

TOOL = pathlib.Path(__file__).resolve().parents[1] / "tools" / "ane_memory_budget.py"
spec = importlib.util.spec_from_file_location("ane_memory_budget", TOOL)
mb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mb)


def make_probe(tmp_path, body, name="probe.sh"):
    script = tmp_path / name
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return script


def test_a_hung_probe_is_a_recorded_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("ANE_BO_PROBE_SYSFS_SENTINEL", "1")
    hang = make_probe(tmp_path, "sleep 30\n", "probe-hang.sh")
    entry = mb.bo_ladder(str(hang), "4096", None, timeout=1)
    # the command and sysfs stay on the record either way
    assert entry["command"] == ["probe-hang.sh", "--sizes", "4096"]
    assert entry["sysfs"] == "/sys/module/none/parameters"
    assert entry["timeout"] is True
    assert entry["timed_out_after_s"] == 1
    assert isinstance(entry["stdout"], list) and isinstance(entry["stderr"], list)
    # a returncode would be a lie: a timed-out probe has none
    assert "returncode" not in entry


def test_a_fast_probe_keeps_the_real_result(tmp_path):
    quick = make_probe(tmp_path, "echo probe ok\n", "probe-ok.sh")
    entry = mb.bo_ladder(str(quick), "4096", "ane_driver", timeout=10)
    assert "timeout" not in entry
    assert entry["returncode"] == 0
    assert entry["stdout"] == ["probe ok"]
    assert entry["stderr"] == []
    assert entry["sysfs"] == "/sys/module/ane_driver/parameters"


def test_selfcheck_hang_is_recorded_not_raised(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    tools = root / "tools"
    tools.mkdir(parents=True)
    make_probe(tools, "echo node ok\necho driver ok\nsleep 30\n", "ane-selfcheck")
    # selfcheck() finds the checkout relative to the module's __file__'s parent.parent
    monkeypatch.setattr(mb, "__file__", str(tools / "ane_memory_budget.py"))
    out = mb.selfcheck(timeout=1)
    assert out["tool"] == "tools/ane-selfcheck"
    assert out["timeout"] is True
    assert out["timed_out_after_s"] == 1
    # the tail keeps line breaks: a joined-without-newlines read says "node okdriver ok"
    assert "node ok\ndriver ok" in out["tail"]


def test_selfcheck_success_still_works(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    tools = root / "tools"
    tools.mkdir(parents=True)
    make_probe(tools, "echo self ok\n", "ane-selfcheck")
    monkeypatch.setattr(mb, "__file__", str(tools / "ane_memory_budget.py"))
    out = mb.selfcheck(timeout=10)
    assert "timeout" not in out
    assert out["returncode"] == 0
    assert "self ok" in out["tail"]


def test_lines_normalizes_bytes_and_none():
    assert mb._lines(b"a\nb") == ["a", "b"]
    assert mb._lines(None) == []
    assert mb._lines("") == []
