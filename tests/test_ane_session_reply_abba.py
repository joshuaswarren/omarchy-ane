#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_session_reply_abba.py must floor --calls at 1: 0 or negative
leaves the state/wire wall lists empty, so min([]) raises ValueError in
every ABBA run — after both arms already compiled.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_session_reply_abba as abba


@pytest.mark.parametrize("calls", ["0", "-1"])
def test_calls_below_one_refuses_at_parse(monkeypatch, calls):
    monkeypatch.setattr(
        sys, "argv", ["ane_session_reply_abba.py", "--calls", calls])
    with pytest.raises(SystemExit) as ei:
        abba.main()
    assert ei.value.code == 2
