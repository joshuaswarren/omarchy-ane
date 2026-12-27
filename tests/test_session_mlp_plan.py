#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/qwen4/session_mlp_plan.py argv hygiene: too few positionals, a
flag missing its value, a non-integer count, and counts below 1 all used
to crash raw (ValueError on the sys.argv[1:4] unpack, IndexError on a
trailing flag, ValueError inside int(), ZeroDivisionError on
stamps[-1][0] / blocks per pass). Now every bad shape is a named
SystemExit before a manifest loads or a session opens.

numpy is only used after argv parsing; where it is not installed a stub
stands in for the import alone and is removed from sys.modules
afterwards so no other test sees it.
"""
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

_np_stubbed = False
try:
    import numpy  # noqa: F401
except ModuleNotFoundError:
    sys.modules["numpy"] = types.ModuleType("numpy")
    _np_stubbed = True

import session_mlp_plan as plan

if _np_stubbed:
    del sys.modules["numpy"]

ARGS3 = ["session_bin", "base_dir", "x.npy"]


def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["session_mlp_plan.py", *args])


def test_too_few_positionals_prints_usage(monkeypatch):
    _argv(monkeypatch, "only_two", "args")
    with pytest.raises(SystemExit, match="usage"):
        plan.main()


@pytest.mark.parametrize("tail", [
    ["--rounds"], ["--rounds", "abc"], ["--rounds", "0"], ["--rounds", "-1"],
    ["--blocks"], ["--blocks", "xyz"], ["--blocks", "0"], ["--blocks", "-2"],
    ["--max-progs"], ["--max-progs", "zz"], ["--max-progs", "0"],
    ["--save-out"], ["--stamps"], ["--plan-dir"],
])
def test_bad_flag_and_missing_value_refuse(monkeypatch, tail):
    _argv(monkeypatch, *ARGS3, *tail)
    with pytest.raises(SystemExit) as ei:
        plan.main()
    assert ei.value.code != 0
