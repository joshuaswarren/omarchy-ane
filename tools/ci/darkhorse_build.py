"""Pull CI for trusted main, run on the Darkhorse host (never in a PR job).

Run `make ci-darkhorse` with Darkhorse installed and DARKHORSE_T3_PROJECT set
to this checkout's T3 project ID. The pool's default project may be unrelated.
The local T3 service shares the build directory, so the picked pool must be a
local coder (opencode): a cloud coder cannot see the build directory. No
inbound runner or GitHub write credential is needed for the build itself.
Exit nonzero on dispatch, build, test or receipt failure.
For a recurring job, set DARKHORSE_CI_STATE to a private file outside the
checkout. It records the last SHA that reached a worker, so a bad build cannot
loop, and a missing pool or a failed fetch is tried again on the next run. Run
without that variable for a manual retry.
Every run lands its receipt twice: a JSON copy under DARKHORSE_CI_RECEIPTS
when that directory is set, and a darkhorse-ci-receipt workflow dispatch that
pins the commit, the pool, the output hashes and the build log tail, and sets
the ci/darkhorse-t3 commit status. The recurring unit is
tools/systemd/omarchy-ane-darkhorse-ci.timer; see its comments for setup.
"""

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

REPO = "https://github.com/joshuaswarren/omarchy-ane.git"
REPO_SLUG = "joshuaswarren/omarchy-ane"
RECEIPT_WORKFLOW = "darkhorse-ci-receipt.yml"
LOG_TAIL_CHARS = 4000
GONE_LOOKS = 10
BUILD = Path(__file__).with_name("native-build.sh")
OUTPUTS = ("libane/libane.a", "tools/ane-run", "tools/ane-staged-ab", "tools/test_libane_v3")


def main_revision():
    line = subprocess.check_output(["git", "ls-remote", "--exit-code", REPO, "refs/heads/main"], text=True)
    sha, ref = line.split()
    if ref != "refs/heads/main" or not re.fullmatch("[0-9a-f]{40}", sha):
        raise RuntimeError("unexpected main ref")
    return sha


def select_pool(configured, picker):
    candidates = [p for p in configured
                  if p["runner"] == "t3" and p.get("endpoint") and not p["metered"]]
    # T3 Code is the runner. The independent workload tier for a fixed
    # build command is T1 (scoped work), not T3 (planning/hard reasoning).
    pool = picker(candidates).choose({"tier": "T1"}, route="worker")
    if not pool:
        raise SystemExit("No eligible unmetered Darkhorse T3 pool")
    return pool


def prepare(directory, sha):
    # Never switch the project's checkout or mix source files with CI receipts.
    source = directory / "src"
    source.mkdir()
    subprocess.run(["git", "fetch", "--no-write-fetch-head", "--no-tags", "--no-recurse-submodules", REPO, sha], check=True)
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", sha], stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["tar", "-xf", "-", "-C", source], stdin=archive, check=True)
    shutil.copyfile(BUILD, directory / "build.sh")
    command = f"cd {shlex.quote(str(source))} && bash ../build.sh >../build.log 2>&1 && echo {sha} >../passed"
    return f"Run exactly this CI command once, without edits, retries, or other actions. Report its exit code.\n{command}"


def verify(directory, sha):
    if (directory / "passed").read_text().strip() != sha:
        raise RuntimeError("missing or mismatched CI completion")
    hashes = {}
    for name in OUTPUTS:
        data = (directory / "src" / name).read_bytes()
        if not data:
            raise RuntimeError(f"empty build output: {name}")
        digest = hashlib.sha256(data).hexdigest()
        hashes[name] = digest
        print(digest, name)
    return hashes


def receipt(pool_id, worker_id, sha, outputs, failure, log_tail):
    return {
        "sha": sha,
        "runner": "t3",
        "pool": pool_id,
        "worker": worker_id,
        "finished": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        "outcome": "FAIL" if failure else "PASS",
        "error": failure or "",
        "outputs": outputs,
        "log_tail": (log_tail or "")[-LOG_TAIL_CHARS:],
    }


def save_receipt(receipt):
    directory = os.environ.get("DARKHORSE_CI_RECEIPTS", "")
    if not directory:
        return None
    path = Path(directory) / f"{receipt['finished']}-{receipt['sha'][:12]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt, indent=2) + "\n")
    return path


def land(receipt):
    """Dispatch the receipt workflow so the run lands on GitHub without a manual step.

    Only the commit, the outcome and the four output hashes leave the host (w71): the
    workflow log and its artifacts are public, and a log tail, worker or pool id says
    which machine and account built main. DARKHORSE_CI_RECEIPTS keeps the full receipt.
    """
    subprocess.run([
        "gh", "workflow", "run", RECEIPT_WORKFLOW, "--repo", REPO_SLUG, "--ref", "main",
        "-f", f"sha={receipt['sha']}",
        "-f", f"outcome={receipt['outcome']}",
        "-f", f"outputs={json.dumps(receipt['outputs'], sort_keys=True)}",
    ], check=True)


async def dispatch(pool, project, sha, message, adapter, done):
    worker = {
        "id": f"ane-ci-{sha[:12]}-{uuid.uuid4().hex[:12]}",
        "thread": f"t3 {pool['endpoint']} {project}",
    }
    print(f"commit={sha} runner=t3 pool={pool['id']} worker={worker['id']}", flush=True)
    try:
        # An omp/pi worker spends minutes on session boot before the one command,
        # and the t3 server never settles such a thread: send's long-poll has not
        # once returned (five runs), and probe kept reading working after the
        # worker was done. The worker's own last act is the completion signal:
        # it writes the marker into the shared build directory. So deliver the
        # message with a short bound, then poll for the marker. The deadline
        # covers the whole dance; the state file keeps a bad build from looping.
        try:
            limit = float(os.environ.get("DARKHORSE_CI_TIMEOUT", "") or 2400)
        except ValueError:
            limit = 2400
        try:
            poll = float(os.environ.get("DARKHORSE_CI_POLL", "") or 15)
        except ValueError:
            poll = 15
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit
        try:
            async with asyncio.timeout(min(limit, 120)):
                await adapter.send(worker, message, model_selection=f"{pool['provider']}/{pool['model']}",
                                   runtime_mode=pool.get("runtimeMode"), auto_approve=pool.get("autoApprove"))
        except TimeoutError:
            pass  # delivery done; the long-poll is the server's settle wait, which never fires here
        # A normal send return is not settlement either, and probe has its own limit on this pool:
        # across five dispatched runs the worker finished every time (exit 0, marker written) while
        # send never returned and probe kept reading working — the server does not settle omp/pi
        # threads. The worker's own last act is the completion signal: it writes the marker into the
        # shared build directory. Poll for that instead of the server's word.
        gone = 0
        while not done():
            # Only probe answers approval questions once send's slice is over. A failed look costs
            # nothing, and one failed request also reads as "gone", so only a run of them counts.
            state = None
            with contextlib.suppress(Exception):
                state = await adapter.probe(worker)
            gone = gone + 1 if state == "gone" else 0
            if gone == GONE_LOOKS:
                raise RuntimeError("the T3 worker thread is gone")
            remaining = deadline - loop.time()
            if remaining <= poll:
                raise RuntimeError("the worker deadline expired before the marker appeared")
            await asyncio.sleep(poll)
        await adapter.stop(worker)
    except BaseException:
        await adapter.stop(worker)
        raise
    return worker["id"]


def build(sha, started=lambda: None):
    from darkhorse.packs.crew import pool_picker, pools
    from darkhorse.packs.crew.adapters.t3 import T3WorkerAdapter

    project = os.environ.get("DARKHORSE_T3_PROJECT", "")
    if not re.fullmatch(r"[\w-]+", project):
        raise SystemExit("Set DARKHORSE_T3_PROJECT to the repository's T3 project ID")
    pool = select_pool(pools.load(pools.pools_path()), pool_picker.PoolPicker)
    failure = None       # the receipt's one-line cause
    failure_exc = None   # the original exception, re-raised after landing
    worker_id = ""
    outputs = {}
    log_text = ""
    with tempfile.TemporaryDirectory(prefix="ane-ci-") as tmp:
        directory = Path(tmp)
        message = prepare(directory, sha)
        started()  # no earlier: an outage above must leave the commit to the next run
        try:
            worker_id = asyncio.run(dispatch(pool, project, sha, message, T3WorkerAdapter(),
                                             lambda: (directory / "passed").is_file()))
            outputs = verify(directory, sha)
        except Exception as error:  # noqa: BLE001 — a failed run still lands its receipt
            failure = f"{type(error).__name__}: {error}"
            failure_exc = error
        finally:
            log = directory / "build.log"
            if log.is_file():
                log_text = log.read_text(errors="replace")
                print(log_text)
        record = receipt(pool["id"], worker_id, sha, outputs, failure, log_text)
        save_receipt(record)
        land(record)
        if not failure:
            print(f"PASS {sha}")
    if failure_exc is not None:
        raise failure_exc


def main():
    state = os.environ.get("DARKHORSE_CI_STATE")
    if not state:
        return build(main_revision())
    with open(state, "a+") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX)
        sha = main_revision()
        fp.seek(0)
        if fp.read().strip() == sha:
            return

        def started():
            fp.truncate(0)
            fp.write(sha + "\n")
            fp.flush()

        build(sha, started)


if __name__ == "__main__":
    main()
