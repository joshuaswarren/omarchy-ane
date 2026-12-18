# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""call-overhead.py: first-call and later-call overhead and the host time of an arm, from hand-built arms with known values."""
import importlib.util
import pathlib

SCRIPT = (pathlib.Path(__file__).resolve().parent.parent
          / "receipts/2026-12-18-m6-dual-ane-first-call-stall-fresh-boot/scripts/call-overhead.py")
spec = importlib.util.spec_from_file_location("call_overhead", SCRIPT)
co = importlib.util.module_from_spec(spec)
spec.loader.exec_module(co)


def arm(kind, walls_us, replies_us, wall_total_us, busy_us):
    return {"arm": kind, "wall_ns": wall_total_us * 1000, "busy_ns": [b * 1000 for b in busy_us],
            "call_wall_ns": [[w * 1000 for w in ws] for ws in walls_us], "call_reply_ns": [[r * 1000 for r in rs] for rs in replies_us]}


RESULT = {"blocks": [[
    arm("D", [[1300, 310, 310], [310, 310, 310]], [[300, 300, 300], [300, 300, 300]], 1500, [900, 880]),   # engine 0's first call is 1000 us late
    arm("S", [[310, 310, 310], []], [[300, 300, 300], []], 1000, [900, 0]),
]]}


def test_the_first_call_of_a_thread_is_separated_from_its_later_calls():
    first, rest = co.overheads(RESULT)
    assert sorted(first["D"]) == [10.0, 1000.0]          # one thread per engine
    assert first["S"] == [10.0]
    assert rest["D"] == [10.0, 10.0, 10.0, 10.0] and rest["S"] == [10.0, 10.0]  # two threads, two later calls each


def test_the_host_time_of_an_arm_is_its_wall_minus_the_busiest_engines_busy_time():
    assert co.host_per_arm(RESULT) == {"S": [100.0], "D": [600.0]}


def test_an_arm_with_no_calls_on_an_engine_is_skipped_not_a_crash():
    first, _ = co.overheads({"blocks": [[arm("S", [[310], []], [[300], []], 400, [300, 0])]]})
    assert first["S"] == [10.0]
