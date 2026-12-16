#!/usr/bin/env python3
"""Host checks for tools/qwen4/session_wide_block.py's dispatch-flag
parsing. No device, no libane, no real packs.

Pipelined double-buffered dispatch is the DEFAULT on the envelope arm;
--no-pipeline selects the serial ABBA arm; --matvec stays serial, but an
explicit --pipeline together with --matvec must error instead of
silently running serial.
"""

import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

with mock.patch("ctypes.CDLL"):
    import session_wide_block as swb  # noqa: E402

BASE = ["session_wide_block.py", "session.bin", "packs", "128", "20"]


def test_default_is_pipeline():
    matvec, pipeline = swb.parse_dispatch_flags(BASE)
    assert matvec is False
    assert pipeline is True


def test_no_pipeline_opt_out():
    matvec, pipeline = swb.parse_dispatch_flags(BASE + ["--no-pipeline"])
    assert matvec is False
    assert pipeline is False


def test_explicit_pipeline():
    _, pipeline = swb.parse_dispatch_flags(BASE + ["--pipeline"])
    assert pipeline is True


def test_matvec_stays_serial():
    matvec, pipeline = swb.parse_dispatch_flags(BASE + ["--matvec"])
    assert matvec is True
    assert pipeline is False


def test_pipeline_and_matvec_is_an_explicit_error():
    with pytest.raises(SystemExit, match="envelope arm only"):
        swb.parse_dispatch_flags(BASE + ["--pipeline", "--matvec"])


def test_no_pipeline_and_matvec_stays_serial_without_error():
    matvec, pipeline = swb.parse_dispatch_flags(
        BASE + ["--no-pipeline", "--matvec"])
    assert (matvec, pipeline) == (True, False)


def test_pipeline_and_no_pipeline_conflict_is_an_error():
    with pytest.raises(SystemExit, match="mutually exclusive"):
        swb.parse_dispatch_flags(BASE + ["--pipeline", "--no-pipeline"])
