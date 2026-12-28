#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/qwen4/session_chain.py argv hygiene: missing positionals
IndexError'd (no usage at all), a trailing flag or a non-integer
--rounds crashed inside int()/the index, and --rounds 0 opened a
session for an empty stamp list. Every bad shape is now a named
SystemExit before a session spawns.

numpy is only used after argv parsing; where it is not installed a stub
stands in for the import alone and is removed from sys.modules
afterwards so no other test sees it.
"""
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_np_stubbed = False
try:
    import numpy  # noqa: F401
except ModuleNotFoundError:
    sys.modules["numpy"] = types.ModuleType("numpy")
    _np_stubbed = True

sys.path.insert(0, str(ROOT / "tools" / "qwen4"))
import session_chain

if _np_stubbed:
    del sys.modules["numpy"]


def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["session_chain.py", *args])


def test_too_few_positionals_prints_usage(monkeypatch):
    _argv(monkeypatch)
    with pytest.raises(SystemExit, match="usage"):
        session_chain.main()


@pytest.mark.parametrize("tail", [
    ["--rounds"], ["--rounds", "abc"], ["--rounds", "0"], ["--rounds", "-1"],
    ["--save-out"], ["--stamps"], ["--save-out", "--stamps"],
])
def test_bad_flag_and_missing_value_refuse(monkeypatch, tail):
    _argv(monkeypatch, "session_bin", "base", *tail)
    with pytest.raises(SystemExit) as ei:
        session_chain.main()
    assert ei.value.code != 0
