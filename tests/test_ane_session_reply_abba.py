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


IN_TILE = OUT_TILE = 64

FAKE = r"""#!/usr/bin/env python3
import os, sys
bad = os.environ.get("FAKE_BAD", "")
out, inp = sys.stdout.buffer, sys.stdin.buffer
in_tile = int(os.environ["FAKE_IN_TILE"]); out_tile = int(os.environ["FAKE_OUT_TILE"])
while True:
    line = inp.readline()
    if not line:
        break
    w = line.split()
    if w[0] == b"LOADIDX":
        out.write(b"OK LOADIDX %s 1 1\n" % w[1]); out.flush()
    elif w[0] == b"STATE":
        inp.read(8)  # the run-count trailer follows the header line
        out.write(b"OK STATE %s\n" % w[1]); out.flush()
    elif w[0] == b"CALL":
        if w[1] == b"b":
            inp.read(in_tile)
        if bad == "callerr":
            out.write(b"ERR CALL nope\n"); out.flush(); continue
        out.write(b"OK CALL %s 100\n" % w[1]); out.flush()
        if w[1] == b"b":
            out.write(b"P" * out_tile); out.flush()
    elif w[0] == b"CHAIN":
        inp.read(in_tile)
        if bad == "chainerr":
            out.write(b"ERR CHAIN nope\n"); out.flush(); continue
        if bad == "chainlen":
            out.write(b"OK CHAIN 50 %d\n" % (out_tile * 8)); out.flush(); continue
        out.write(b"OK CHAIN 50 %d\n" % out_tile); out.flush()
        if bad == "short":
            out.write(b"Q" * (out_tile // 2)); out.flush(); break
        out.write(b"Q" * out_tile); out.flush()
    elif w[0] == b"QUIT":
        out.write(b"OK GONE\n" if bad == "quitbad" else b"OK QUIT\n"); out.flush()
        break
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    p = tmp_path / "fake-session"
    p.write_text(FAKE)
    p.chmod(0o755)
    monkeypatch.setenv("FAKE_IN_TILE", str(IN_TILE))
    monkeypatch.setenv("FAKE_OUT_TILE", str(OUT_TILE))
    monkeypatch.delenv("FAKE_BAD", raising=False)
    return p


def drive(fake, monkeypatch, tmp_path, bad):
    monkeypatch.setenv("FAKE_BAD", bad)
    return abba.run_once(fake, b"", ["call-state", "call-wire"],
                         IN_TILE, OUT_TILE, tmp_path / "lock")


def test_a_well_formed_session_returns_walls_and_the_full_stream(fake, monkeypatch, tmp_path):
    walls, stream = drive(fake, monkeypatch, tmp_path, "")
    assert len(walls["call-state"]) == 1 and len(walls["call-wire"]) == 1 and len(walls["chain"]) == 1
    assert stream.endswith(b"OK QUIT\n")


def test_an_err_call_reply_is_refused_not_timed(fake, monkeypatch, tmp_path):
    """ERR replies used to join the stream unchecked while the run kept timing them."""
    with pytest.raises(RuntimeError, match="CALL a: reply"):
        drive(fake, monkeypatch, tmp_path, "callerr")


@pytest.mark.parametrize("bad", ["chainerr", "chainlen"])
def test_a_chain_reply_that_lies_is_refused(fake, monkeypatch, tmp_path, bad):
    """A non-CHAIN header crashed m.group(2); a wrong out_bytes made read() block on
    bytes that never come."""
    with pytest.raises(RuntimeError, match="CHAIN a b"):
        drive(fake, monkeypatch, tmp_path, bad)


def test_a_short_chain_payload_is_refused(fake, monkeypatch, tmp_path):
    """A payload that closes early used to join the stream short, silently."""
    with pytest.raises(RuntimeError, match="payload closed"):
        drive(fake, monkeypatch, tmp_path, "short")


def test_the_quit_reply_is_checked_too(fake, monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="QUIT"):
        drive(fake, monkeypatch, tmp_path, "quitbad")
