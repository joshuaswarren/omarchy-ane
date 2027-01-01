import asyncio
import json
import re
import subprocess
import sys
import types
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


def test_dispatch_uses_repo_project_and_stops_the_worker_once_the_marker_is_down():
    adapter = AsyncMock()
    adapter.send.return_value = "delivered (working)"
    worker_id = asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter, lambda: True))
    worker, message = adapter.send.await_args.args
    assert worker["thread"] == "t3 local repo-project"
    assert adapter.send.await_args.kwargs["model_selection"] == "example/small"
    assert message == "build"
    assert worker_id == worker["id"]
    adapter.probe.assert_not_awaited()
    adapter.stop.assert_awaited_once_with(worker)


def test_a_send_that_outlives_its_long_poll_waits_for_the_marker(monkeypatch):
    monkeypatch.setenv("DARKHORSE_CI_POLL", "0")
    adapter = AsyncMock()
    adapter.send.side_effect = TimeoutError
    marks = iter([False, True])
    worker_id = asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter, lambda: next(marks)))
    assert worker_id.startswith("ane-ci-")
    adapter.stop.assert_awaited_once()


def test_a_question_after_sends_slice_is_still_answered(monkeypatch):
    # send answers approval questions only while it runs; after that, each probe does.
    monkeypatch.setenv("DARKHORSE_CI_POLL", "0")
    monkeypatch.setenv("DARKHORSE_CI_TIMEOUT", "1")
    adapter = AsyncMock()
    adapter.send.side_effect = TimeoutError
    answered = []

    async def probe(worker):
        answered.append(worker)
        if len(answered) == 1:
            raise OSError("one failed look must not fail the build")
        return "gone"
    adapter.probe.side_effect = probe
    worker_id = asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter, lambda: len(answered) == 2))
    assert [worker["id"] for worker in answered] == [worker_id] * 2


def test_only_a_thread_that_stays_gone_ends_the_wait(monkeypatch):
    monkeypatch.setenv("DARKHORSE_CI_POLL", "0")
    monkeypatch.setenv("DARKHORSE_CI_TIMEOUT", "1")
    adapter = AsyncMock()
    adapter.send.side_effect = TimeoutError
    # probe also says "gone" when one request fails, so the count starts again after any other answer
    adapter.probe.side_effect = ["gone"] * (ci.GONE_LOOKS - 1) + ["working"] + ["gone"] * ci.GONE_LOOKS
    with pytest.raises(RuntimeError, match="thread is gone"):
        asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter, lambda: False))
    assert adapter.probe.await_count == 2 * ci.GONE_LOOKS
    adapter.stop.assert_awaited_once()


def test_the_deadline_covers_the_whole_marker_wait(monkeypatch):
    monkeypatch.setenv("DARKHORSE_CI_TIMEOUT", "1")
    monkeypatch.setenv("DARKHORSE_CI_POLL", "2")
    adapter = AsyncMock()
    adapter.send.side_effect = TimeoutError
    with pytest.raises(RuntimeError, match="marker appeared"):
        asyncio.run(ci.dispatch(POOL, "repo-project", SHA, "build", adapter, lambda: False))
    adapter.stop.assert_awaited_once()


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
    built = []

    def build(sha, started):
        started()
        built.append(sha)
        if sha == SHA:
            raise RuntimeError("failed build")

    monkeypatch.setattr(ci, "build", build)
    with pytest.raises(RuntimeError, match="failed build"):
        ci.main()
    ci.main()
    ci.main()
    assert built == [SHA, "b" * 40]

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
    assert pairs["sha"] == SHA and pairs["outcome"] == "PASS"
    assert json.loads(pairs["outputs"]) == {name: "1" * 64 for name in ci.OUTPUTS}
    # w71: the workflow log and artifacts are public — only the commit, the outcome and
    # the four hashes may leave the host; no pool id, worker id or log tail.
    assert set(pairs) == {"sha", "outcome", "outputs"}


def fake_darkhorse(adapter):
    """Stand-ins for the darkhorse modules build() imports on the CI host only."""
    crew = types.SimpleNamespace(
        pools=types.SimpleNamespace(load=Mock(return_value=[dict(POOL)]),
                                    pools_path=Mock(return_value="pools.json")),
        pool_picker=types.SimpleNamespace(PoolPicker=lambda candidates: types.SimpleNamespace(
            choose=lambda *args, **kwargs: candidates[0] if candidates else None)))
    t3 = types.SimpleNamespace(T3WorkerAdapter=Mock(return_value=adapter))
    return {"darkhorse": types.ModuleType("darkhorse"),
            "darkhorse.packs": types.ModuleType("darkhorse.packs"),
            "darkhorse.packs.crew": crew,
            "darkhorse.packs.crew.adapters": types.ModuleType("darkhorse.packs.crew.adapters"),
            "darkhorse.packs.crew.adapters.t3": t3}


def test_a_failed_build_still_lands_its_fail_receipt(monkeypatch):
    monkeypatch.setenv("DARKHORSE_T3_PROJECT", "proj")
    monkeypatch.setattr(ci, "prepare", lambda directory, sha: "run the build")
    saved, landed, stopped = [], [], []
    monkeypatch.setattr(ci, "save_receipt", lambda record: saved.append(record))
    monkeypatch.setattr(ci, "land", lambda record: landed.append(record))
    adapter = AsyncMock()
    adapter.send.side_effect = RuntimeError("worker never finished")
    adapter.stop.side_effect = lambda worker: stopped.append(worker["id"])
    for name, module in fake_darkhorse(adapter).items():
        monkeypatch.setitem(sys.modules, name, module)
    with pytest.raises(RuntimeError, match="worker never finished"):
        ci.build(SHA)
    assert [record["outcome"] for record in saved] == ["FAIL"]
    assert saved[0]["error"] == "RuntimeError: worker never finished"
    # send never returned, so the receipt cannot name the worker; the worker was stopped
    assert saved[0]["worker"] == "" and stopped and stopped[0].startswith("ane-ci-")
    assert landed == saved
    adapter.stop.assert_awaited_once()


@pytest.mark.parametrize("outage", ["no pool", "fetch"])
def test_an_outage_before_the_worker_starts_is_tried_again(tmp_path, monkeypatch, outage):
    monkeypatch.setenv("DARKHORSE_T3_PROJECT", "proj")
    monkeypatch.setenv("DARKHORSE_CI_STATE", str(tmp_path / "last"))
    monkeypatch.setattr(ci, "main_revision", lambda: SHA)
    monkeypatch.setattr(ci, "verify", lambda directory, sha: {})
    landed = []
    monkeypatch.setattr(ci, "save_receipt", lambda record: None)
    monkeypatch.setattr(ci, "land", lambda record: landed.append(record["outcome"]))
    dispatched = []

    async def fake_dispatch(pool, project, sha, message, adapter, done):
        dispatched.append(sha)
        return "worker-1"
    monkeypatch.setattr(ci, "dispatch", fake_dispatch)
    adapter = AsyncMock()
    modules = fake_darkhorse(adapter)
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    run = Mock()
    monkeypatch.setattr(ci.subprocess, "run", run)
    if outage == "no pool":
        modules["darkhorse.packs.crew"].pools.load.side_effect = [[], [dict(POOL)]]
        error = SystemExit
    else:
        error = subprocess.CalledProcessError
        run.side_effect = error(128, ["git", "fetch"])

    with pytest.raises(error):
        ci.main()
    adapter.send.assert_not_awaited()
    assert landed == [] and dispatched == []

    run.side_effect = None
    ci.main()  # the next timer run builds the same commit
    ci.main()  # and the one after that has nothing to do
    assert dispatched == [SHA]
    assert landed == ["PASS"]
