import asyncio
import json
import re
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest

from tools.ci import darkhorse_build as ci

SHA = "a" * 40
POOL = {"id": "native", "runner": "t3", "endpoint": "local", "project": "other", "metered": False,
        "provider": "example", "model": "small"}


def test_only_unmetered_t3_workers_are_eligible():
    picker = Mock()
    picker.return_value.choose.return_value = None
    with pytest.raises(SystemExit, match="No eligible"):
        ci.select_pool([POOL, dict(POOL, runner="pane"), dict(POOL, metered=True), dict(POOL, endpoint="")], picker)
    picker.assert_called_once_with([POOL])
    picker.return_value.choose.assert_called_once_with({"tier": "T1"}, route="worker")


def test_dispatch_uses_repo_project_and_stops_unfinished_worker():
    adapter = AsyncMock()
    adapter.send.return_value = "delivered (working)"
    adapter.probe.return_value = "working"
    with pytest.raises(RuntimeError, match="did not finish"):
        asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter))
    worker, message = adapter.send.await_args.args
    assert worker["thread"] == "t3 local repo-project"
    assert adapter.send.await_args.kwargs["model_selection"] == "example/small"
    assert message == "build"
    adapter.stop.assert_awaited_once_with(worker)


def test_only_successful_build_of_requested_revision_passes(tmp_path, monkeypatch):
    # Stand in for the network and archive, but actually run the worker command.
    script = tmp_path / "native.sh"
    script.write_text("exit 1\n")
    monkeypatch.setattr(ci, "BUILD", script)
    with monkeypatch.context() as patch:
        patch.setattr(ci.subprocess, "run", Mock())
        command = ci.prepare(tmp_path, SHA).splitlines()[-1]
    assert subprocess.run(["bash", "-c", command], check=False).returncode != 0
    assert not (tmp_path / "passed").exists()
    (tmp_path / "build.sh").write_text("exit 0\n")
    subprocess.run(["bash", "-c", command], check=True)
    with pytest.raises(RuntimeError, match="mismatched"):
        ci.verify(tmp_path, "b" * 40)
    with pytest.raises(FileNotFoundError):
        ci.verify(tmp_path, SHA)
    for output in ci.OUTPUTS:
        path = tmp_path / "src" / output
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"compiled")
    ci.verify(tmp_path, SHA)


def test_recurring_job_dispatches_once_even_after_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("DARKHORSE_CI_STATE", str(tmp_path / "last"))
    monkeypatch.setattr(ci, "main_revision", Mock(side_effect=[SHA, SHA, "b" * 40]))
    build = Mock(side_effect=[RuntimeError("failed build"), None])
    monkeypatch.setattr(ci, "build", build)
    with pytest.raises(RuntimeError, match="failed build"):
        ci.main()
    ci.main()
    ci.main()
    assert [call.args[0] for call in build.call_args_list] == [SHA, "b" * 40]

def test_verify_returns_the_output_hashes(tmp_path):
    for output in ci.OUTPUTS:
        path = tmp_path / "src" / output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"compiled")
    (tmp_path / "passed").write_text(SHA + "\n")
    hashes = ci.verify(tmp_path, SHA)
    assert set(hashes) == set(ci.OUTPUTS)
    for digest in hashes.values():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)


def test_a_pass_receipt_and_a_fail_receipt_carry_the_run_facts():
    passing = ci.receipt("t3-opencode", "ane-ci-1", SHA, {name: "0" * 64 for name in ci.OUTPUTS}, None, "ok\n")
    assert passing["outcome"] == "PASS" and passing["error"] == "" and passing["pool"] == "t3-opencode"
    assert passing["worker"] == "ane-ci-1" and passing["runner"] == "t3"
    failing = ci.receipt("t3-opencode", "ane-ci-2", SHA, {}, "RuntimeError: missing or mismatched CI completion", "log")
    assert failing["outcome"] == "FAIL"
    assert failing["error"] == "RuntimeError: missing or mismatched CI completion"
    assert re.fullmatch(r"[0-9a-f]{40}", failing["sha"]) and failing["log_tail"] == "log"


def test_receipt_is_kept_on_the_host_only_when_a_directory_is_set(tmp_path, monkeypatch):
    receipt = {"sha": SHA, "finished": "20261231T120000Z"}
    monkeypatch.delenv("DARKHORSE_CI_RECEIPTS", raising=False)
    assert ci.save_receipt(receipt) is None
    monkeypatch.setenv("DARKHORSE_CI_RECEIPTS", str(tmp_path / "receipts"))
    path = ci.save_receipt(receipt)
    assert path == tmp_path / "receipts" / "20261231T120000Z-aaaaaaaaaaaa.json"
    assert json.loads(path.read_text()) == receipt


def test_landing_dispatches_the_receipt_workflow(monkeypatch):
    calls = []
    monkeypatch.setattr(ci.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    record = ci.receipt("t3-opencode", "ane-ci-1", SHA, {name: "1" * 64 for name in ci.OUTPUTS}, None, "tail")
    ci.land(record)
    argv = calls[0]
    assert argv[:4] == ["gh", "workflow", "run", ci.RECEIPT_WORKFLOW]
    assert "--repo" in argv and ci.REPO_SLUG in argv and "--ref" in argv and "main" in argv
    pairs = dict(part.split("=", 1) for part in argv[argv.index("-f") + 1 :: 2])
    assert pairs["sha"] == SHA and pairs["outcome"] == "PASS" and pairs["pool"] == "t3-opencode"
    assert json.loads(pairs["outputs"]) == {name: "1" * 64 for name in ci.OUTPUTS}
    assert pairs["log"] == "tail"


def test_a_failed_run_still_lands_its_receipt(monkeypatch, tmp_path):
    monkeypatch.setenv("DARKHORSE_CI_RECEIPTS", str(tmp_path / "receipts"))
    saved, landed = [], []
    monkeypatch.setattr(ci, "save_receipt", lambda record: saved.append(record))
    monkeypatch.setattr(ci, "land", lambda record: landed.append(record))
    adapter = AsyncMock()
    adapter.send.side_effect = RuntimeError("T3 worker refused")
    with pytest.raises(RuntimeError, match="T3 worker refused"):
        asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter))
    assert adapter.stop.await_count == 1
    record = ci.receipt(POOL["id"], "ane-ci-x", SHA, {}, "RuntimeError: T3 worker refused", "")
    ci.save_receipt(record)
    ci.land(record)
    assert [r["outcome"] for r in saved] == ["FAIL"] and landed and landed[0]["outcome"] == "FAIL"
