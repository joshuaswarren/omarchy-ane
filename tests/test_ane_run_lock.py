#!/usr/bin/env python3
"""Host checks for tools/ane_run_lock.py. No device.

The contract mirrors ane-session.c caller_holds_lock: ANE_LOCK_HELD_FD is
trusted only when it names an open fd on the very same regular file
(st_dev + st_ino) as the lock path. flock_argv must be empty under the
guard (an ancestor already holds the lock) and ["flock", path] outside it —
the AN-20 deadlock was a child flocking the lock its own tree held.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_run_lock  # noqa: E402


def open_lock(tmp: Path):
    """A real regular file + open fd, like the guard's inherited lock."""
    p = tmp / "ane-run.lock"
    p.write_text("")
    return p, os.open(p, os.O_RDONLY)


class TestHeldLockFd:
    def test_same_file_fd_trusted(self, tmp_path):
        lock, fd = open_lock(tmp_path)
        try:
            env = {ane_run_lock.ENV_HELD_FD: str(fd)}
            assert ane_run_lock.held_lock_fd(lock, env) == fd
        finally:
            os.close(fd)

    def test_unset_and_malformed_env(self, tmp_path):
        lock, fd = open_lock(tmp_path)
        os.close(fd)
        assert ane_run_lock.held_lock_fd(lock, {}) is None
        for bad in ("", "abc", "3.5", "-1", "12x"):
            assert ane_run_lock.held_lock_fd(lock, {ane_run_lock.ENV_HELD_FD: bad}) is None

    def test_closed_fd_untrusted(self, tmp_path):
        lock, fd = open_lock(tmp_path)
        os.close(fd)  # fd number no longer open -> fstat fails -> untrusted
        assert ane_run_lock.held_lock_fd(lock, {ane_run_lock.ENV_HELD_FD: str(fd)}) is None

    def test_different_file_fd_untrusted(self, tmp_path):
        lock, lock_fd = open_lock(tmp_path)
        other = tmp_path / "other.lock"
        other.write_text("")
        other_fd = os.open(other, os.O_RDONLY)
        try:
            env = {ane_run_lock.ENV_HELD_FD: str(other_fd)}
            assert ane_run_lock.held_lock_fd(lock, env) is None
        finally:
            os.close(lock_fd)
            os.close(other_fd)

    def test_nonregular_fd_untrusted(self, tmp_path):
        lock, _ = open_lock(tmp_path)
        dir_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            env = {ane_run_lock.ENV_HELD_FD: str(dir_fd)}
            assert ane_run_lock.held_lock_fd(lock, env) is None
        finally:
            os.close(dir_fd)

    def test_missing_lock_path_untrusted(self, tmp_path):
        # The lock stat fails, so no fd value is ever trusted.
        assert ane_run_lock.held_lock_fd(
            tmp_path / "gone.lock", {ane_run_lock.ENV_HELD_FD: "0"}) is None


class TestFlockArgv:
    def test_guarded_call_goes_straight_through(self, tmp_path):
        lock, fd = open_lock(tmp_path)
        try:
            os.environ[ane_run_lock.ENV_HELD_FD] = str(fd)
            assert ane_run_lock.flock_argv(str(lock)) == []
        finally:
            del os.environ[ane_run_lock.ENV_HELD_FD]
            os.close(fd)

    def test_unguarded_call_takes_the_lock(self, tmp_path):
        lock, _ = open_lock(tmp_path)
        os.environ.pop(ane_run_lock.ENV_HELD_FD, None)
        assert ane_run_lock.flock_argv(str(lock)) == ["flock", str(lock)]

    def test_default_path_used(self, tmp_path, monkeypatch):
        # No fd trust -> prefix points at the given path unchanged.
        monkeypatch.delenv(ane_run_lock.ENV_HELD_FD, raising=False)
        argv = ane_run_lock.flock_argv(str(tmp_path / "my.lock"))
        assert argv[0] == "flock" and argv[1].endswith("my.lock")
