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

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ane_run_lock", REPO / "tools/ane_run_lock.py")
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)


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

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
