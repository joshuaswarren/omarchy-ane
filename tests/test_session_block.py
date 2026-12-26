#!/usr/bin/env python3
"""Host checks for tools/qwen4/session_block.py argv handling. No device.

The arg loop must refuse before touching the pack dir: missing
positionals, a trailing flag, a non-integer --rounds, and --rounds < 1
(zero rounds leaves stamps empty and final_out None, which crashes the
--save-out/--verify tail with TypeError, not a named refusal).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

import session_block  # noqa: E402


def _main_rejects(argv_tail):
    argv = ["session_block.py"] + argv_tail
    old = sys.argv
    sys.argv = argv
    try:
        session_block.main()
    except SystemExit:
        return
    finally:
        sys.argv = old
    raise AssertionError(f"expected SystemExit for {argv_tail}")


def test_missing_positional_args_rejected():
    _main_rejects([])
    _main_rejects(["bin"])
    _main_rejects(["bin", "pack_dir"])


def test_rounds_zero_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--rounds", "0"])


def test_rounds_negative_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--rounds", "-2"])


def test_rounds_nonint_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--rounds", "abc"])


def test_trailing_rounds_flag_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--rounds"])


def test_trailing_save_out_flag_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--save-out"])


def test_trailing_stamps_flag_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--stamps"])


def test_bad_arg_still_rejected():
    _main_rejects(["bin", "pack_dir", "x.npy", "--bogus"])


if __name__ == "__main__":
    test_missing_positional_args_rejected()
    test_rounds_zero_rejected()
    test_rounds_negative_rejected()
    test_rounds_nonint_rejected()
    test_trailing_rounds_flag_rejected()
    test_trailing_save_out_flag_rejected()
    test_trailing_stamps_flag_rejected()
    test_bad_arg_still_rejected()
    print("session-block argv checks: all ok")
