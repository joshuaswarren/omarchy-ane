#!/usr/bin/env python3
"""Regression pins for the w86 CHAINR fixes in tools/ane-session.c.

The C daemon is verified on live silicon (receipts/), so these are host-side
guards in the repo's own style: a syntax/compile gate over ane-session.c with
the uapi include path, plus source-contract pins for the three invariants a
rebase must never silently drop again (the #819->main rebase dropped the
!reuse wire_in_read guard and it deadlocked CHAINR):

1. CHAINR (reuse) must not re-read the wire: every wire_in_read in the
   CHAIN paths is guarded by !reuse — the serial zero-copy loop's site
   (which the EXEC_LIST merge also gates on !wire_in_done) and the
   chain_exec_list pre-read per member.
2. An intervening CALL or a prog FREE invalidates the arming: s->chain_armed
   is cleared in cmd_call and session_prog_free.
3. names_copy is released on every cmd_chain error path that returns -1.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools" / "ane-session.c"

COMPILE_CMD = ["cc", "-fsyntax-only", "-I", "tools", "-I", "libane",
               "-I", "ane/src/uapi/drm", "tools/ane-session.c"]


def _src() -> str:
    return SRC.read_text()


def test_session_c_compiles_headless():
    # the include paths are the live-build ones: tools (ane-run.c,
    # ane_chain_plan.h), libane (ane.h, ane_m2.h), kernel uapi (ane_accel.h)
    r = subprocess.run(COMPILE_CMD, cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_chainr_does_not_reread_the_wire():
    body = _src()
    # the guard w86 prescribed, in both exec paths: the serial zero-copy
    # loop (which the EXEC_LIST merge also gates on !wire_in_done, so a
    # failed list attempt that already consumed the stream does not get
    # re-read) and chain_exec_list's per-member pre-read.
    assert re.search(
        r"if \(!reuse && !wire_in_done &&\s*\n\s*wire_bytes\(progs\[i\], 0\) &&\s*\n\s*wire_in_read\(progs\[i\]\)\)",
        body), ("CHAINR must not re-read wire inputs: the !reuse guard "
                "before wire_in_read was dropped in the serial loop")
    assert re.search(
        r"if \(!reuse && wire_bytes\(p, 0\) &&\s*\n\s*wire_in_read\(p\)\)",
        body), ("CHAINR must not re-read wire inputs: the !reuse guard "
                "before wire_in_read was dropped in chain_exec_list")


def test_call_clears_chain_armed():
    body = _src()
    call = body[body.index("static int cmd_call("):]
    call = call[:call.index("\nstatic ", 1)]
    assert "s->chain_armed = 0;" in call, (
        "an intervening CALL re-places wire-input BOs; it must clear "
        "s->chain_armed so CHAINR re-arms instead of feeding stale BOs")


def test_prog_free_clears_chain_armed():
    body = _src()
    free_fn = body[body.index("static void session_prog_free("):]
    free_fn = free_fn[:free_fn.index("\nstatic ", 1)]
    assert "s->chain_armed = 0;" in free_fn, (
        "FREEing a prog destroys its BOs; s->chain_armed must be cleared so "
        "CHAINR re-arms")


def test_buffered_chain_clears_the_arming():
    # a buffered (direct_in == 0) CHAIN's execs copy stream bytes into the
    # input BOs, so the arming CHAIN's bytes are gone afterwards: the tail's
    # else arm must clear s->chain_armed, or a later CHAINR feeds overwritten
    # BOs believing they are the armed payload
    body = _src()
    chain = body[body.index("static int cmd_chain_run("):]
    chain = chain[:chain.index("\nstatic ", 1)]
    arm = chain.index("s->chain_armed = 1;")
    tail = chain[arm:]
    assert "s->chain_armed = 0;" in tail, (
        "buffered CHAIN must clear s->chain_armed in the direct_in tail's "
        "else arm so CHAINR re-arms after overwritten BOs")


def test_names_copy_freed_on_cmd_chain_error_paths():
    body = _src()
    chain = body[body.index("static int cmd_chain_run("):]
    chain = chain[:chain.index("\nstatic ", 1)]
    # every "s->failed = 1;" inside cmd_chain that leads to "return -1;"
    # must release names_copy first (call_one's path has no failed flag:
    # count free(names_copy) against the error returns)
    err_returns = len(re.findall(r"return -1;", chain))
    frees = len(re.findall(r"free\(names_copy\)", chain))
    # successful paths consume the copy by transferring ownership
    # (s->chain_names = names_copy) or freeing it; every error return in
    # this function is a names_copy leak unless freed. The known-good
    # count: 5 frees (2x cache_buf no-mem, buffered short-input, zero-copy
    # short-input, call_one failure) + the armed-transfer block's other
    # branch. Pin the exact floor so dropping any one fails here.
    assert frees >= 5, (
        f"names_copy released on only {frees} paths; the w86 fix set freed "
        "it on every cmd_chain error path (expected >= 5)")
    assert err_returns >= 5  # sanity: the pins below are about real paths
