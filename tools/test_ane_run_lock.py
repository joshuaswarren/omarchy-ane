#!/usr/bin/env python3
"""Self-test for tools/ane_run_lock.py — guard-held lock fd contract.

held_lock_fd trusts ANE_LOCK_HELD_FD only for an open fd on the same
regular file; malformed names, closed fds, pipes, and different files
are refused. flock_argv and dup_held_lock follow it. Host-run.
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ane_run_lock", REPO / "tools/ane_run_lock.py")
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)
sys.path.insert(0, str(REPO / "tools"))
from qwen_prog_run import ane_call  # noqa: E402

PORTS = {"x": {"direction": "input", "channel": 5, "shape": [1, 1, 1, 4],
               "strides": [8, 8, 8, 2], "tile_bytes": 8}}


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    with tempfile.NamedTemporaryFile() as lock, \
            tempfile.NamedTemporaryFile() as other:
        fd = os.open(lock.name, os.O_RDONLY)
        other_fd = os.open(other.name, os.O_RDONLY)
        r, w = os.pipe()
        try:
            env = rl.ENV_HELD_FD
            held = os.environ.get(env)
            os.environ[env] = str(fd)
            try:
                check("held fd accepted",
                      rl.held_lock_fd(lock.name) == fd)
                # flock_argv consults os.environ directly
                check("flock empty under guard",
                      rl.flock_argv(lock.name) == [])
                dup = rl.dup_held_lock(lock.name)
                check("dup held", dup is not None and dup != fd)
                if dup is not None:
                    os.close(dup)
            finally:
                if held is None:
                    os.environ.pop(env, None)
                else:
                    os.environ[env] = held

            # wrong file -> untrusted
            env_d = {env: str(other_fd)}
            check("other file refused",
                  rl.held_lock_fd(lock.name, env_d) is None)
            # closed fd -> untrusted
            closed = os.open(lock.name, os.O_RDONLY)
            os.close(closed)
            check("closed fd refused",
                  rl.held_lock_fd(lock.name, {env: str(closed)}) is None)
            # non-regular (pipe) -> untrusted
            check("pipe refused",
                  rl.held_lock_fd(lock.name, {env: str(r)}) is None)
            # malformed names -> untrusted
            for bad in ("", "abc", "-1", "1.5", "12x", "１２"):
                check(f"bad name {bad!r}",
                      rl.held_lock_fd(lock.name, {env: bad}) is None)
            # missing lock file -> untrusted
            check("missing lock",
                  rl.held_lock_fd(lock.name + ".gone",
                                  {env: str(fd)}) is None)
            # default environ path: absent env -> untrusted
            if env not in os.environ:
                check("absent env", rl.held_lock_fd(lock.name) is None)
        finally:
            os.close(fd)
            os.close(other_fd)
            os.close(r)
            os.close(w)

    # flock_argv without the guard -> flock prefix
    fd2, path2 = tempfile.mkstemp()
    try:
        if rl.ENV_HELD_FD in os.environ:
            del os.environ[rl.ENV_HELD_FD]
        check("flock outside guard",
              rl.flock_argv(path2) == ["flock", path2])
        check("dup outside guard", rl.dup_held_lock(path2) is None)
    finally:
        os.close(fd2)
        os.unlink(path2)

    # ane_call's flock-prefix contract (the AN-20 regression): a dry run packs
    # and returns the locked command; outside the guard it must carry
    # "flock /var/tmp/ane-run.lock", under the guard it must not re-flock.
    def dry_command():
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            status, command, _ = ane_call(
                work / "p.anec", work / "ports.json", PORTS,
                {"x": np.zeros(4, dtype=np.float16)}, work,
                "ane-run", 60, dry=True)
            return status, command

    held = os.environ.pop(rl.ENV_HELD_FD, None)
    try:
        status, command = dry_command()
        check("ane_call dry ok", status == 0)
        check("ane_call flocks outside guard",
              command.startswith(
                  "flock /var/tmp/ane-run.lock timeout 60 ane-run "))
        try:
            lock_fd = os.open(rl.DEFAULT_LOCK_PATH,
                              os.O_RDWR | os.O_CREAT)
        except OSError as error:
            print(f"skip ane_call under-guard check: {error}")
        else:
            try:
                os.environ[rl.ENV_HELD_FD] = str(lock_fd)
                status, command = dry_command()
            finally:
                os.close(lock_fd)
            check("ane_call dry ok under guard", status == 0)
            check("ane_call no flock under guard",
                  "flock" not in command.split())
            check("ane_call bare under guard",
                  command.startswith("timeout 60 ane-run "))
    finally:
        if held is not None:
            os.environ[rl.ENV_HELD_FD] = held
        else:
            os.environ.pop(rl.ENV_HELD_FD, None)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
