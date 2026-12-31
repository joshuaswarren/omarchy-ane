import asyncio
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
