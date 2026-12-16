#!/usr/bin/env python3
"""Host checks for the session drivers' transport-flag parsing
(tools/qwen4/session_mlp.py, tools/qwen4/session_block.py). No device,
no libane, no real packs.

CHAIN (one pipe round-trip per pass, all intermediates device-carried
via LINK) is the DEFAULT when no transport flag is given -- measured
faster on jw16, where the per-CALL pipe round-trip is the last host tax
on a multi-block pass. Any explicit transport flag pins both settings
so the historical A/B arms are unchanged: --no-chain/--link select
LINKed per-CALL, --no-link puts every port on the wire, --chain forces
LINK+CHAIN.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

import session_block  # noqa: E402
import session_mlp  # noqa: E402


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_default_is_link_and_chain(mod):
    assert mod.transport_flags([]) == (True, True)
    # unrelated flags don't change the default
    assert mod.transport_flags(["--rounds", "5", "--blocks", "8"]) == (True, True)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_no_chain_is_per_call_abba_arm(mod):
    assert mod.transport_flags(["--no-chain"]) == (True, False)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_link_alone_stays_per_call(mod):
    assert mod.transport_flags(["--link"]) == (True, False)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_no_link_forces_wire_and_no_chain(mod):
    assert mod.transport_flags(["--no-link"]) == (False, False)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_chain_explicit(mod):
    assert mod.transport_flags(["--chain"]) == (True, True)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_last_transport_flag_wins(mod):
    assert mod.transport_flags(["--chain", "--no-chain"]) == (True, False)
    assert mod.transport_flags(["--no-chain", "--chain"]) == (True, True)
    assert mod.transport_flags(["--no-link", "--chain"]) == (True, True)


def test_link_skip_forces_per_call():
    # --link-skip leaves the skipped edge on the wire; CHAIN requires
    # every intermediate LINKed, so a non-empty skip set must resolve
    # chain off even under the LINK+CHAIN default.
    assert session_mlp.transport_flags(
        [], link_skip={("s", 0)}) == (True, False)
    assert session_mlp.transport_flags(
        ["--chain"], link_skip={("s", 0)}) == (True, False)
    assert session_mlp.transport_flags(
        ["--link-skip", "s:0"], link_skip={("s", 0)}) == (True, False)
    # An empty skip set keeps the resolved transport untouched.
    assert session_mlp.transport_flags([], link_skip=set()) == (True, True)


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_reuse_default_on_with_chain(mod):
    # CHAINed passes reuse the armed CHAIN's input BOs (CHAINR) after
    # the first round by default; per-CALL never reuses.
    assert mod.reuse_input([], True) is True
    assert mod.reuse_input(["--rounds", "5"], True) is True
    assert mod.reuse_input([], False) is False
    assert mod.reuse_input(["--no-chain"], False) is False


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_no_reuse_pins_send_payload_arm(mod):
    assert mod.reuse_input(["--no-reuse"], True) is False
    assert mod.reuse_input(["--no-reuse", "--rounds", "5"], True) is False
    # --no-reuse without chain is irrelevant but stays False
    assert mod.reuse_input(["--no-reuse"], False) is False


@pytest.mark.parametrize("mod", [session_mlp, session_block])
def test_reuse_follows_explicit_chain_resolution(mod):
    # reuse only rides on a resolved chain: --no-chain (per-CALL arm)
    # never reuses even without --no-reuse.
    assert mod.reuse_input(["--no-chain"], False) is False
    assert mod.reuse_input(["--chain"], True) is True
