"""tools/klog_delta.py: the dmesg clock-reset hole, as collectible pytest cases.

delta() dropped every post-reset kernel line: the monotonic stamp moves
backward after suspend/resume (or ring slot reuse), t < ts0 was read as
"older than the mark", and the fail-open drop hid exactly the lines the
runner is scanning for (panics, timeouts, recovery failures). Host-run,
no hardware.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "klog_delta", REPO / "tools/klog_delta.py")
kd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kd)

RESET_LOG = (
    "[    10.500000] pre one\n"
    "[    10.900000] pre two\n"
    "[     3.000000] post-reset oops\n"
    "[     4.000000] post-reset BUG: something\n"
)
FWD_LOG = ("[    10.500000] a\n[    10.900000] b\n"
           "[    10.900000] c\n[    11.200000] d\n")


def test_post_reset_lines_survive_the_backward_stamp():
    lines = kd.delta(lambda cmd: RESET_LOG, "d:10.500000:0", False)
    assert len(lines) == 4
    joined = "\n".join(lines)
    for needle in ("post-reset oops", "post-reset BUG"):
        assert needle in joined
    assert kd.bad_lines(lines) == lines[2:4]


def test_forward_flow_is_unchanged():
    got = kd.delta(lambda cmd: FWD_LOG, "d:10.500000:1", False)
    assert got == ["[    10.900000] b", "[    10.900000] c", "[    11.200000] d"]


def test_pre_run_ring_content_does_not_leak():
    got = kd.delta(lambda cmd: FWD_LOG, "d:10.900000:2", False)
    assert got == ["[    11.200000] d"]
