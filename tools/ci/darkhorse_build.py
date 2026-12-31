"""Pull CI for trusted main, run on the Darkhorse host (never in a PR job).

Run `make ci-darkhorse` with Darkhorse installed and DARKHORSE_T3_PROJECT set
to this checkout's T3 project ID. The pool's default project may be unrelated.
The local T3 service shares the build directory. No inbound runner or GitHub
write credential is needed. Exit nonzero on dispatch, build or test failure.
For a recurring job, set DARKHORSE_CI_STATE to a private file outside the
checkout. It records the last attempted SHA so a bad build cannot loop. Run
without that variable for a manual retry.
"""

import asyncio
import fcntl
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

REPO = "https://github.com/joshuaswarren/omarchy-ane.git"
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
    for name in OUTPUTS:
        data = (directory / "src" / name).read_bytes()
        if not data:
            raise RuntimeError(f"empty build output: {name}")
        print(hashlib.sha256(data).hexdigest(), name)


async def dispatch(pool, project, sha, message, adapter):
    worker = {
        "id": f"ane-ci-{sha[:12]}-{uuid.uuid4().hex[:12]}",
        "thread": f"t3 {pool['endpoint']} {project}",
    }
    print(f"commit={sha} runner=t3 pool={pool['id']} worker={worker['id']}", flush=True)
    try:
        async with asyncio.timeout(600):
            await adapter.send(worker, message, model_selection=f"{pool['provider']}/{pool['model']}",
                               runtime_mode=pool.get("runtimeMode"), auto_approve=pool.get("autoApprove"))
            if await adapter.probe(worker) != "idle":
                raise RuntimeError("T3 worker did not finish")
    except BaseException:
        await adapter.stop(worker)
        raise


def build(sha):
    from darkhorse.packs.crew import pool_picker, pools
    from darkhorse.packs.crew.adapters.t3 import T3WorkerAdapter

    project = os.environ.get("DARKHORSE_T3_PROJECT", "")
    if not re.fullmatch(r"[\w-]+", project):
        raise SystemExit("Set DARKHORSE_T3_PROJECT to the repository's T3 project ID")
    pool = select_pool(pools.load(pools.pools_path()), pool_picker.PoolPicker)
    with tempfile.TemporaryDirectory(prefix="ane-ci-") as tmp:
        directory = Path(tmp)
        message = prepare(directory, sha)
        try:
            asyncio.run(dispatch(pool, project, sha, message, T3WorkerAdapter()))
            verify(directory, sha)
        finally:
            log = directory / "build.log"
            if log.is_file():
                print(log.read_text(errors="replace"))
    print(f"PASS {sha}")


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
        fp.truncate(0)
        fp.write(sha + "\n")
        fp.flush()
        build(sha)


if __name__ == "__main__":
    main()
